import copy, io, plistlib, sys, unittest, zipfile
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"scripts"))
from generate import *
from manage import parse_issue,apply
def synthetic_ipa(version="1.2.3",build="7"):
    buf=io.BytesIO()
    with zipfile.ZipFile(buf,"w") as z:
        z.writestr("Payload/Test.app/Info.plist",plistlib.dumps({"CFBundleIdentifier":"com.example.app",
             "CFBundleShortVersionString":version,"CFBundleVersion":build,
             "CFBundleDisplayName":"Example","MinimumOSVersion":"16.0",
             "CFBundleSupportedPlatforms":["iPhoneOS"]}))
        z.writestr("Payload/Test.app/PlugIns/Other.appex/Info.plist",b"not primary")
    buf.seek(0)
    return buf
def asset(id,name="App.ipa",size=123,updated="2026-12-30T12:00:00Z"):
    return {"id":id,"name":name,"state":"uploaded","size":size,"updated_at":updated,"browser_download_url":"https://github.com/test/app/releases/download/v1/"+name}
def release(id,*assets,pre=False):
    return {"id":id,"published_at":f"2026-12-{id:02}T10:00:00Z","draft":False,"prerelease":pre,"tag_name":f"v{id}","assets":list(assets)}
def download(repo,a):
    return ipa_info(synthetic_ipa("1.0."+str(a["id"])))|{"iconStatus":"missing","size":a["size"],"sha256":"a"*64,"downloadURL":a["browser_download_url"]}
CFG={"repo":"test/app","asset_filter":"","prerelease":False}
class Tests(unittest.TestCase):
    def test_plist(self):
        self.assertEqual(ipa_info(synthetic_ipa())["buildVersion"],"7")
    def test_semver(self):
        self.assertGreater(version_key("7.10.0"),version_key("7.9.0"))
        self.assertGreater(version_key("2.0.0"),version_key("2.0.0-rc.3"))
    def test_repo_validation(self):
        self.assertEqual(repo_name("https://github.com/test/app"),"test/app")
        for x in ("https://bad.test/test/app","test/../foo","https://github.com/test/app?x=1","test/.."):
            with self.assertRaises(ValueError): repo_name(x)
    def test_url_validation(self):
        self.assertEqual(validate_asset_url("test/app",asset(1)["browser_download_url"]),asset(1)["browser_download_url"])
        with self.assertRaises(ValueError):validate_asset_url("test/app","https://evil.test/test/app/releases/download/v1/a.ipa")
    def test_prerelease_excluded(self):
        releases=[release(4,asset(4),pre=True),release(3,asset(3))]
        s=refresh_repo(CFG,{},lambda _:releases,download)
        self.assertEqual(s["versions"][0]["version"],"1.0.3")
    def test_ambiguous(self):
        s=refresh_repo(CFG,{},lambda _:[release(3,asset(3),asset(4,"X.ipa"))],download)
        self.assertFalse(s["versions"])
        self.assertIn("多个",s["status"])
        s=refresh_repo(CFG|{"asset_filter":"App"}, {},lambda _:[release(3,asset(3),asset(4,"X.ipa"))],download)
        self.assertEqual(s["versions"][0]["version"],"1.0.3")
    def test_cached_asset_not_downloaded(self):
        f=lambda _:[release(3,asset(3))]
        old=refresh_repo(CFG,{},f,download)
        def unexpected(*args):raise AssertionError("must not download unchanged asset")
        s=refresh_repo(CFG,old,f,unexpected)
        self.assertEqual(s["versions"],old["versions"])
        self.assertIn("正常",s["status"])
    def test_preserve_on_failure(self):
        old=refresh_repo(CFG,{},lambda _:[release(3,asset(3))],download)
        def bad(*a):raise OSError("unavailable")
        self.assertEqual(refresh_repo(CFG,old,lambda _:[release(4,asset(4))],bad)["versions"],old["versions"])
    def test_rolling_tag_changed(self):
        a=asset(3)
        old=refresh_repo(CFG,{},lambda _:[release(3,a)],download)
        a=asset(3,updated="2026-12-31T12:00:00Z")
        called=[]
        def newer(repo,a):
            called.append(a); return download(repo,a)|{"buildVersion":"8"}
        new=refresh_repo(CFG,old,lambda _:[release(3,a)],newer)
        self.assertEqual(len(called),1)
        self.assertEqual(new["versions"][0]["buildVersion"],"8")
    def test_bundle_id_change_blocks(self):
        old=refresh_repo(CFG,{},lambda _:[release(3,asset(3))],download)
        state=refresh_repo(CFG,old,lambda _:[release(4,asset(4))],lambda r,a:download(r,a)|{"bundleIdentifier":"com.changed.app"})
        self.assertEqual(state["versions"],old["versions"])
        self.assertIn("Bundle ID",state["status"])
    def test_source_and_removed_repo(self):
        old=refresh_repo(CFG,{},lambda _:[release(3,asset(3))],download)
        s=build_source({"repositories":[CFG]},{"test/app":old},"owner/IPA-Source")
        self.assertEqual(s["apps"][0]["bundleIdentifier"],"com.example.app")
        self.assertEqual(s["sourceURL"],"https://raw.githubusercontent.com/owner/IPA-Source/main/apps.json")
        self.assertEqual(build_source({"repositories":[]},{"test/app":old})["apps"],[])
    def test_issue_form(self):
        a=parse_issue("[IPA] test","### 操作\n\n添加 / 修改\n\n### GitHub 仓库\n\nhttps://github.com/test/app\n\n### IPA 资产关键词\n\nTwitter_\n\n### 包含预发行版\n\n是")
        self.assertEqual(a,("add","test/app","Twitter_",True))
        self.assertEqual(parse_issue("[IPA] add test/app",""),("add","test/app","",False))
        c={"repositories":[]}
        apply(c,*a); self.assertEqual(c["repositories"][0]["asset_filter"],"Twitter_")
        apply(c,"remove","test/app","",False); self.assertEqual(c["repositories"],[])
if __name__=="__main__":unittest.main()
