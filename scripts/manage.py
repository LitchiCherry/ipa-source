#!/usr/bin/env python3
"""Manage repository list from owner-authored GitHub issues; never execute issue text."""
import argparse
import json
import os
import re
import urllib.request
from pathlib import Path
from generate import repo_name, json_load, json_write, ROOT

TITLE_PREFIX = "[IPA]"
def fields(body):
    result={}
    key=None
    for line in str(body or "").splitlines():
        heading=re.fullmatch(r"###\s+(.+)",line)
        if heading:
            key=heading.group(1).strip()
            result[key]=""
        elif key:
            result[key]+="\n"+line
    return {k:v.strip() for k,v in result.items()}

def parse_issue(title,body):
    if not title.startswith(TITLE_PREFIX): return None
    data=fields(body)
    if data:
        action=data.get("操作","").strip()
        vals={"添加 / 修改":"add","删除":"remove"}
        if action not in vals: raise ValueError("操作必须为 添加 / 修改 或 删除")
        repo=repo_name(data.get("GitHub 仓库",""))
        filt=data.get("IPA 资产关键词","").strip()
        if filt=="_No response_": filt=""
        if len(filt)>120 or "\n" in filt: raise ValueError("资产关键词必须是一行，不超过120字符")
        pre=data.get("包含预发行版","否")=="是"
        return vals[action],repo,filt,pre
    # GitHub mobile clients may not render Issue Forms; plain title/body supported.
    text=title[len(TITLE_PREFIX):].strip()+"\n"+str(body or "").strip()
    m=re.fullmatch(r"(add|remove)\s+(\S+)\s*",text,re.I)
    if not m: raise ValueError("使用 [IPA] add owner/repo 或 [IPA] remove owner/repo，或使用 Issue 表单")
    return m[1].lower(),repo_name(m[2]),"",False

def apply(config, action,repo,filt,pre):
    listing=config.setdefault("repositories",[])
    old=[i for i,c in enumerate(listing) if repo_name(c["repo"]).lower()==repo.lower()]
    if action=="remove":
        for i in reversed(old): listing.pop(i)
        return "已删除订阅" if old else "仓库原本未订阅"
    entry={"repo":repo,"asset_filter":filt,"prerelease":pre}
    if old: listing[old[0]]=entry
    else: listing.append(entry)
    return "已更新订阅配置" if old else "已添加订阅配置"

def api(method,path,payload=None):
    req=urllib.request.Request("https://api.github.com"+path,
        data=json.dumps(payload).encode() if payload is not None else None,
        headers={"Authorization":"Bearer "+os.environ["GITHUB_TOKEN"],
            "Accept":"application/vnd.github+json","Content-Type":"application/json",
            "X-GitHub-Api-Version":"2022-11-28","User-Agent":"IPA-Source-Manager"},
        method=method)
    with urllib.request.urlopen(req,timeout=30) as r:
        return json.loads(r.read()) if r.status!=204 else None

def run(root,results_file):
    repository=repo_name(os.environ["GITHUB_REPOSITORY"])
    owner=repository.split("/")[0].lower()
    config=json_load(root/"repositories.json")
    all_issues=api("GET",f"/repos/{repository}/issues?state=open&per_page=100&sort=created&direction=asc")
    results=[]
    for issue in all_issues:
        if ("pull_request" in issue or issue["user"]["login"].lower()!=owner
            or not issue.get("title","").startswith(TITLE_PREFIX)): continue
        try:
            command=parse_issue(issue["title"],issue.get("body"))
            action,repo,filt,pre=command
            msg=apply(config,action,repo,filt,pre)
            results.append({"number":issue["number"],"ok":True,"message":msg+"："+repo})
        except Exception as e:
            results.append({"number":issue["number"],"ok":False,"message":str(e)[:200]})
    json_write(root/"repositories.json",config)
    json_write(results_file,results)

def finish(root,results_file):
    repository=repo_name(os.environ["GITHUB_REPOSITORY"])
    state=json_load(root/"state.json",{})
    for item in json_load(results_file,[]):
        if not item["ok"]:
            # Close malformed requests so scheduled runs don't spam repeated comments.
            msg="配置未修改："+item["message"]+"。请新建 Issue 重试。"
        else:
            msg=item["message"]+"。已完成本次生成；查看 Actions 日志和 state.json 确认 IPA 检查结果。"
        n=int(item["number"])
        api("POST",f"/repos/{repository}/issues/{n}/comments",{"body":msg})
        api("PATCH",f"/repos/{repository}/issues/{n}",{"state":"closed"})

if __name__=="__main__":
    ap=argparse.ArgumentParser()
    ap.add_argument("--finish",action="store_true")
    ap.add_argument("--root",type=Path,default=ROOT)
    ap.add_argument("--results",type=Path,default=Path(os.environ.get("RUNNER_TEMP","/tmp"))/"ipa-requests.json")
    a=ap.parse_args()
    (finish if a.finish else run)(a.root,a.results)
