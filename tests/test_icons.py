import io, pathlib, plistlib, struct, sys, tempfile, unittest, zipfile,zlib
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]/"scripts"))
from icons import PNG,chunk,normalize_png,extract_icon,default_icon
def cgbi():
    # two pixels: opaque red and half-alpha green, encoded BGRA premultiplied.
    raw=bytes([0,0,0,255,255,0,128,0,128])
    obj=zlib.compressobj(wbits=-15)
    packed=obj.compress(raw)+obj.flush()
    return PNG+chunk(b"CgBI",b"\0"*4)+chunk(b"IHDR",struct.pack(">IIBBBBB",2,1,8,6,0,0,0))+chunk(b"IDAT",packed)+chunk(b"IEND",b"")
class IconTests(unittest.TestCase):
    def test_apple_cgbi(self):
        norm,w,h=normalize_png(cgbi())
        self.assertEqual((w,h),(2,1))
        self.assertNotIn(b"CgBI",norm)
        i=norm.index(b"IDAT")
        ln=struct.unpack(">I",norm[i-4:i])[0]
        self.assertEqual(zlib.decompress(norm[i+4:i+4+ln]),bytes([0,255,0,0,255,0,255,0,128]))
    def test_standard_png(self):
        with tempfile.TemporaryDirectory() as d:
            p=pathlib.Path(d);default_icon(p)
            b=(p/"default.png").read_bytes()
            self.assertEqual(normalize_png(b),(b,96,96))
    def test_app_only_and_content_hash(self):
        p={"CFBundleIcons":{"CFBundlePrimaryIcon":{"CFBundleIconFiles":["AppIcon60x60"]}}}
        f=io.BytesIO()
        with zipfile.ZipFile(f,"w") as z:
            z.writestr("Payload/Test.app/AppIcon60x60@2x.png",cgbi())
            z.writestr("Payload/Test.app/PlugIns/Other.appex/AppIcon60x60@2x.png",cgbi())
        f.seek(0)
        with tempfile.TemporaryDirectory() as d,zipfile.ZipFile(f) as z:
            out=extract_icon(z,"Payload/Test.app/Info.plist",p,"com.example.test",pathlib.Path(d))
            self.assertEqual(out["iconStatus"],"verified")
            path=pathlib.Path(d)/pathlib.Path(out["iconPath"]).name
            self.assertTrue(path.is_file())
            self.assertEqual(normalize_png(path.read_bytes())[1:],(2,1))
    def test_missing_icon(self):
        f=io.BytesIO()
        with zipfile.ZipFile(f,"w") as z:z.writestr("Payload/Test.app/random.png",cgbi())
        f.seek(0)
        with tempfile.TemporaryDirectory() as d,zipfile.ZipFile(f) as z:
            self.assertEqual(extract_icon(z,"Payload/Test.app/Info.plist",{},"com.example.test",pathlib.Path(d)),{"iconStatus":"missing"})
    def test_bad_crc(self):
        b=bytearray(cgbi());b[20]^=1
        with self.assertRaises(ValueError):normalize_png(bytes(b))
if __name__=="__main__":unittest.main()
