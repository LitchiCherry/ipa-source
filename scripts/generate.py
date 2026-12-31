#!/usr/bin/env python3
"""Generate a LiveContainer/AltStore-style source, inspecting IPA metadata only."""
import argparse
import datetime as dt
import hashlib
import json
import os
import plistlib
import re
import tempfile
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path
from icons import extract_icon, default_icon

ROOT = Path(__file__).resolve().parent.parent
API = "https://api.github.com"
TOKEN = os.environ.get("GITHUB_TOKEN", "")
MAX_IPA = int(os.environ.get("MAX_IPA_MIB", "512")) * 1024 * 1024
HISTORY = 5
SCAN_RELEASES = 3
TIMEOUT = 60
USER_AGENT = "IPA-Source-Manager/1.0"
REPO_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9_.-]{1,100}$")
BUNDLE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.-]{0,254}$")
VERSION_RE = re.compile(r"^[0-9][0-9A-Za-z.+_-]{0,79}$")
PLIST_RE = re.compile(r"^Payload/[^/]+\.app/Info\.plist$")
MAX_PLIST = 4 * 1024 * 1024

def now():
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")

def repo_name(value):
    value = str(value).strip().rstrip("/")
    if value.startswith("https://github.com/"):
        value = value[len("https://github.com/"):]
    if value.endswith(".git"):
        value = value[:-4]
    if not REPO_RE.fullmatch(value) or value.split("/")[1] in (".", ".."):
        raise ValueError("必须是公开 GitHub 仓库 owner/repo 或 https://github.com/owner/repo")
    return value

def json_load(path, default=None):
    if not path.exists():
        return default
    return json.loads(path.read_text("utf-8"))

def json_write(path, data):
    body = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    if path.exists() and path.read_text("utf-8") == body:
        return
    fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(body)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)

class DownloadRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        u = urllib.parse.urlsplit(newurl)
        if u.scheme != "https" or u.hostname not in {
            "github.com", "release-assets.githubusercontent.com",
            "objects.githubusercontent.com", "github-releases.githubusercontent.com"
        } or u.username or u.password or u.port not in (None,443):
            raise ValueError("拒绝非 GitHub HTTPS 下载跳转")
        return super().redirect_request(req, fp, code, msg, headers, newurl)

def gh_json(path):
    if not path.startswith("/") or path.startswith("//"):
        raise ValueError("invalid API path")
    headers = {"User-Agent": USER_AGENT, "Accept":"application/vnd.github+json",
               "X-GitHub-Api-Version":"2022-11-28"}
    if TOKEN:
        headers["Authorization"] = "Bearer " + TOKEN
    try:
        with urllib.request.urlopen(urllib.request.Request(API+path, headers=headers), timeout=TIMEOUT) as r:
            return json.loads(r.read(16*1024*1024))
    except urllib.error.HTTPError as e:
        if TOKEN and e.code in (403,404) and not e.headers.get("X-RateLimit-Remaining") == "0":
            headers.pop("Authorization",None)
            with urllib.request.urlopen(urllib.request.Request(API+path, headers=headers),timeout=TIMEOUT) as r:
                return json.loads(r.read(16*1024*1024))
        raise

def validate_asset_url(repo, url):
    p = urllib.parse.urlsplit(url)
    expected = "/" + repo.lower() + "/releases/download/"
    if (p.scheme != "https" or p.hostname != "github.com" or p.username or p.password
        or p.port not in (None,443) or not p.path.lower().startswith(expected)
        or p.query or p.fragment or not p.path.lower().endswith(".ipa")):
        raise ValueError("不可信或非官方 Release IPA 下载地址")
    return url

def ipa_info(file, icon_dir=None):
    with zipfile.ZipFile(file) as z:
        matches = [i for i in z.infolist() if PLIST_RE.fullmatch(i.filename)]
        if len(matches) != 1:
            raise ValueError("IPA 主应用 Info.plist 缺失或不唯一")
        info = matches[0]
        if info.file_size > MAX_PLIST or info.flag_bits & 1:
            raise ValueError("Info.plist 过大或加密")
        with z.open(info) as f:
            p = plistlib.loads(f.read(MAX_PLIST+1))
    if not isinstance(p, dict):
        raise ValueError("无效 Info.plist")
    bundle = p.get("CFBundleIdentifier", "")
    version = p.get("CFBundleShortVersionString", "")
    build = p.get("CFBundleVersion", "")
    if not isinstance(bundle,str) or not BUNDLE_RE.fullmatch(bundle):
        raise ValueError("无效 Bundle ID")
    if not isinstance(version,str) or not VERSION_RE.fullmatch(version):
        raise ValueError("没有有效 CFBundleShortVersionString")
    if not isinstance(build,str) or not VERSION_RE.fullmatch(build):
        raise ValueError("没有有效 CFBundleVersion")
    name = p.get("CFBundleDisplayName") or p.get("CFBundleName") or bundle
    minos = p.get("MinimumOSVersion", "")
    platforms = p.get("CFBundleSupportedPlatforms")
    if isinstance(platforms,list) and "iPhoneOS" not in platforms:
        raise ValueError("不是 iOS IPA")
    result={"bundleIdentifier":bundle,"name":str(name)[:120],"version":version,
            "buildVersion":build,"minOSVersion":str(minos) if re.fullmatch(r"[0-9]+(?:\.[0-9]+){0,3}",str(minos)) else ""}
    if icon_dir is not None:
        file.seek(0)
        with zipfile.ZipFile(file) as z:
            result.update(extract_icon(z,info.filename,p,bundle,icon_dir))
    return result

def get_asset(repo, asset, icon_dir=None):
    url = validate_asset_url(repo, asset["browser_download_url"])
    expected = int(asset["size"])
    if expected <= 0 or expected > MAX_IPA:
        raise ValueError(f"IPA 超过下载限制（{MAX_IPA//1024//1024} MiB）")
    sha = hashlib.sha256()
    size = 0
    opener = urllib.request.build_opener(DownloadRedirect())
    with tempfile.TemporaryFile() as tmp:
        with opener.open(urllib.request.Request(url,headers={"User-Agent":USER_AGENT}),timeout=TIMEOUT) as r:
            # No GitHub token is sent to the binary hosting endpoint.
            while True:
                chunk = r.read(1024*1024)
                if not chunk: break
                size += len(chunk)
                if size > MAX_IPA or size > expected:
                    raise ValueError("IPA 实际大小超过声明")
                sha.update(chunk)
                tmp.write(chunk)
        if size != expected:
            raise ValueError(f"IPA 实际大小不符 ({size} != {expected})")
        digest = sha.hexdigest()
        if str(asset.get("digest") or "").startswith("sha256:") and asset["digest"].lower() != "sha256:"+digest:
            raise ValueError("GitHub SHA-256 校验失败")
        tmp.seek(0)
        result = ipa_info(tmp, icon_dir if icon_dir is not None else ROOT/"icons")
    return result | {"sha256":digest,"size":size,"downloadURL":url}

def version_key(v):
    # Apple marketing versions usually contain numbers and dots. Treat a suffix
    # as pre-release and compare numeric components, not lexicographic strings.
    m = re.match(r"^(\d+(?:\.\d+)*)(.*)$",str(v))
    if not m: return ((),0,())
    nums = tuple(int(p) for p in m.group(1).split("."))
    nums = (nums+(0,)*8)[:8]
    suffix = m.group(2).lower()
    parts = tuple((1,int(x)) if x.isdigit() else (0,x) for x in re.findall(r"\d+|[^\d]+",suffix))
    return (nums,1 if not suffix else 0,parts)

def rec_key(v):
    return version_key(v["version"]),version_key(v["buildVersion"]),v.get("date",""),v.get("assetUpdated","")

def candidates(release, asset_filter):
    return [a for a in release.get("assets",[]) if a.get("state","uploaded")=="uploaded"
            and str(a.get("name","")).lower().endswith(".ipa")
            and asset_filter.lower() in str(a.get("name","")).lower()]

def refresh_repo(cfg, old, github=gh_json, downloader=get_asset):
    repo = repo_name(cfg["repo"])
    filt = str(cfg.get("asset_filter","")).strip()
    prerelease = cfg.get("prerelease",False) is True
    if len(filt) > 120: raise ValueError("资产筛选关键词过长")
    identity = {"repo":repo.lower(),"asset_filter":filt,"prerelease":prerelease}
    if old.get("config") != identity:
        old = {}
    old_versions = old.get("versions",[])
    cache = {v["assetKey"]:v for v in old_versions if "assetKey" in v}
    state = {"config":identity,"versions":old_versions,"status":"unknown","checked":now()}
    try:
        releases = github("/repos/"+repo+"/releases?per_page=40")
        if not isinstance(releases,list): raise ValueError("GitHub Release 返回异常")
        releases = [r for r in releases if not r.get("draft") and (prerelease or not r.get("prerelease"))]
        releases.sort(key=lambda r:(r.get("published_at") or r.get("created_at") or "",r.get("id",0)),reverse=True)
        state["latestRelease"] = releases[0].get("tag_name","") if releases else ""
        if not releases:
            state["status"]="暂无符合条件的 Release"
            return state
        # Latest matching asset is authoritative; retain up to HISTORY verified
        # releases. An ambiguous newest release never picks a variant silently.
        selected = []
        for release in releases:
            assets = candidates(release,filt)
            if not assets: continue
            if len(assets)>1:
                if not selected:
                    state["status"]="存在多个 IPA，请设置资产名称关键词"
                    state["assets"]=[a["name"] for a in assets[:30]]
                    return state
                continue
            selected.append((release,assets[0]))
            if len(selected)>=SCAN_RELEASES: break
        if not selected:
            state["status"]="未发现符合条件的 IPA（仅监控 Release）"
            return state
        newest_bundle = old_versions[0]["bundleIdentifier"] if old_versions else None
        for i,(release,asset) in enumerate(selected):
            # Asset ID + updated_at + size detects replacement under a rolling tag.
            key = f'{asset["id"]}:{asset.get("updated_at","")}:{asset["size"]}'
            try:
                if key in cache and "iconStatus" in cache[key]:
                    meta=dict(cache[key])
                else:
                    meta=downloader(repo,asset)
                if newest_bundle and newest_bundle != meta["bundleIdentifier"]:
                    if i==0: raise ValueError("检测到 Bundle ID 变化；请先核对新版本，不自动替换旧 App")
                    continue
                newest_bundle=meta["bundleIdentifier"]
                meta.update({"assetKey":key,"assetUpdated":asset.get("updated_at",""),
                    "assetName":asset["name"],"tag":release.get("tag_name",""),
                    "date":release.get("published_at") or release.get("created_at") or now(),
                    "localizedDescription":str(release.get("body") or "")[:12000]})
                cache[key]=meta
            except Exception as e:
                if i==0:
                    state["status"]="最新 IPA 验证失败："+str(e)[:250]
                    # Do not advance or discard previously verified source.
                    return state
        found={}
        for v in sorted(cache.values(),key=rec_key,reverse=True):
            if v["bundleIdentifier"]==newest_bundle:
                found.setdefault((v["version"],v["buildVersion"]),v)
        state["versions"]=list(found.values())[:HISTORY]
        state["status"]="正常；最新符合条件的 IPA 已校验"
        return state
    except Exception as e:
        state["status"]="检查失败："+str(e)[:250]
        return state

def build_source(config,state,source_repo="",branch="main"):
    apps={}
    for cfg in config["repositories"]:
        repo=repo_name(cfg["repo"])
        records=state.get(repo.lower(),{}).get("versions",[])
        if not records: continue
        v=records[0]
        version_data=[]
        for rec in records:
            item={k:rec[k] for k in ("version","buildVersion","date","localizedDescription","downloadURL","size","sha256")}
            if rec["minOSVersion"]: item["minOSVersion"]=rec["minOSVersion"]
            version_data.append(item)
        owner=repo.split("/")[0]
        icon=next((rec["iconPath"] for rec in records if rec.get("iconStatus")=="verified" and rec.get("iconPath")),"icons/default.png")
        icon_url=f"https://raw.githubusercontent.com/{source_repo}/{branch}/{icon}" if source_repo else icon
        app={"name":v["name"],"bundleIdentifier":v["bundleIdentifier"],"developerName":owner,
             "localizedDescription":"GitHub Releases · "+repo,
             "iconURL":icon_url,"versions":version_data,
             "version":v["version"],"versionDate":v["date"],"versionDescription":v["localizedDescription"],
             "downloadURL":v["downloadURL"],"size":v["size"]}
        # If duplicate bundle IDs appear, choose highest verified version/build;
        # never emit duplicate app records.
        key=v["bundleIdentifier"].lower()
        if key not in apps or rec_key(v)>apps[key][0]:
            apps[key]=(rec_key(v),app)
    name=config.get("name","IPA Source")
    result={"name":name,"identifier":"com.github."+source_repo.replace("/",".").lower() if source_repo else "com.ipa.source",
            "apps":[p[1] for p in sorted(apps.values(),key=lambda x:x[1]["name"].casefold())],"news":[]}
    if source_repo:
        result["sourceURL"]=f"https://raw.githubusercontent.com/{source_repo}/{branch}/apps.json"
    return result

def main():
    ap=argparse.ArgumentParser()
    ap.add_argument("--root",type=Path,default=ROOT)
    args=ap.parse_args()
    p=args.root
    config=json_load(p/"repositories.json",{})
    state=json_load(p/"state.json",{})
    default_icon(p/"icons")
    out={}
    seen=set()
    for cfg in config.get("repositories",[]):
        repo=repo_name(cfg["repo"])
        key=repo.lower()
        if key in seen: raise ValueError("重复仓库："+repo)
        seen.add(key)
        out[key]=refresh_repo(cfg,state.get(key,{}),downloader=lambda r,a:get_asset(r,a,p/"icons"))
        print(repo, out[key]["status"],flush=True)
        # Checkpoint after each repo so a future run can reuse verified assets.
        json_write(p/"state.json",state | out)
    json_write(p/"state.json",out)
    src=build_source(config,out,os.environ.get("GITHUB_REPOSITORY",""),os.environ.get("GITHUB_REF_NAME","main"))
    json_write(p/"apps.json",src)
    print("Verified apps:",len(src["apps"]),flush=True)

if __name__=="__main__": main()
