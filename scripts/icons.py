"""Extract only the main application's declared PNG icon; normalize Apple CgBI PNG."""
from __future__ import annotations
import hashlib
import os
import re
import struct
import tempfile
import zlib
from pathlib import Path

PNG = b"\x89PNG\r\n\x1a\n"
MAX_ICON = 8 * 1024 * 1024
MAX_DIM = 1024

def chunk(kind,data):
    return struct.pack(">I",len(data))+kind+data+struct.pack(">I",zlib.crc32(kind+data)&0xffffffff)

def png_chunks(data):
    if not data.startswith(PNG) or len(data)>MAX_ICON:
        raise ValueError("invalid PNG")
    i=8
    result=[]
    while i+12 <= len(data):
        n,kind=struct.unpack_from(">I4s",data,i)
        if n>MAX_ICON or i+12+n>len(data): raise ValueError("truncated PNG")
        body=data[i+8:i+8+n]
        crc=struct.unpack_from(">I",data,i+8+n)[0]
        if zlib.crc32(kind+body)&0xffffffff != crc: raise ValueError("PNG CRC mismatch")
        result.append((kind,body))
        i+=12+n
        if kind==b"IEND":
            if n!=0 or i!=len(data): raise ValueError("invalid PNG end")
            break
    if not result or result[-1][0]!=b"IEND": raise ValueError("missing IEND")
    hdr=[d for k,d in result if k==b"IHDR"]
    if len(hdr)!=1 or len(hdr[0])!=13: raise ValueError("invalid IHDR")
    w,h,depth,color,comp,filt,interlace=struct.unpack(">IIBBBBB",hdr[0])
    if not (0<w<=MAX_DIM and 0<h<=MAX_DIM):raise ValueError("icon dimensions too large")
    return result,(w,h,depth,color,comp,filt,interlace)

def paeth(a,b,c):
    p=a+b-c
    aa,bb,cc=abs(p-a),abs(p-b),abs(p-c)
    return a if aa<=bb and aa<=cc else b if bb<=cc else c

def normalize_png(data):
    chunks,header=png_chunks(data)
    w,h,depth,color,comp,filt,interlace=header
    if not any(k==b"CgBI" for k,d in chunks):
        # Normal PNG kept byte-for-byte; no executable data is loaded.
        return data,w,h
    if depth!=8 or color not in (2,6) or comp or filt or interlace:
        raise ValueError("unsupported CgBI format")
    bpp=4 if color==6 else 3
    width=w*bpp
    expected=(width+1)*h
    dec=zlib.decompressobj(-15)
    pixels=dec.decompress(b"".join(d for k,d in chunks if k==b"IDAT"),expected+1)
    if len(pixels)!=expected or not dec.eof or dec.unused_data or dec.unconsumed_tail:
        raise ValueError("invalid CgBI deflate stream")
    # Unfilter Apple BGR(A) rows, then restore RGB(A) channel order.
    prev=bytearray(width)
    out=bytearray()
    for y in range(h):
        start=y*(width+1)
        mode=pixels[start]; row=bytearray(pixels[start+1:start+1+width])
        if mode>4:raise ValueError("unsupported PNG filter")
        for x in range(width):
            left=row[x-bpp] if x>=bpp else 0
            up=prev[x]
            ul=prev[x-bpp] if x>=bpp else 0
            f=(0,left,up,(left+up)//2,paeth(left,up,ul))[mode]
            row[x]=(row[x]+f)&255
        prev=row
        out.append(0)
        for x in range(0,width,bpp):
            b,g,r=row[x:x+3]
            if bpp==4:
                a=row[x+3]
                if a:
                    r,g,b=(min(255,(v*255+a//2)//a) for v in (r,g,b))
                else:r=g=b=0
                out.extend((r,g,b,a))
            else:out.extend((r,g,b))
    hdr=next(d for k,d in chunks if k==b"IHDR")
    # Do not preserve Apple-only chunks or exif metadata.
    return PNG+chunk(b"IHDR",hdr)+chunk(b"IDAT",zlib.compress(bytes(out),9))+chunk(b"IEND",b""),w,h

def icon_candidates(z,plist_name,plist):
    prefix=plist_name[:-len("Info.plist")]
    names=[]
    for key in ("CFBundleIcons","CFBundleIcons~ipad"):
        pri=plist.get(key,{})
        if isinstance(pri,dict):pri=pri.get("CFBundlePrimaryIcon",{})
        if isinstance(pri,dict):
            files=pri.get("CFBundleIconFiles",[])
            if isinstance(files,list):names.extend(x for x in files if isinstance(x,str))
            if isinstance(pri.get("CFBundleIconName"),str):names.append(pri["CFBundleIconName"])
    legacy=plist.get("CFBundleIconFiles",[])
    if isinstance(legacy,list):names.extend(x for x in legacy if isinstance(x,str))
    if isinstance(plist.get("CFBundleIconFile"),str):names.append(plist["CFBundleIconFile"])
    names={Path(x).name.removesuffix(".png").lower() for x in names if x}
    # Apple's generated AppIcon PNGs may have only a catalog identifier in plist.
    if not names:names={"appicon"}
    for item in z.infolist():
        if not item.filename.startswith(prefix):continue
        name=item.filename[len(prefix):]
        if "/" in name or not name.lower().endswith(".png") or item.file_size>MAX_ICON or item.flag_bits&1:continue
        stem=name[:-4].lower()
        if any(stem==x or re.fullmatch(re.escape(x)+r"(?:\d+x\d+)?(?:@\dx)?(?:~ipad|~iphone)?",stem) for x in names):
            yield item

def atomic_bytes(path,data):
    path.parent.mkdir(parents=True,exist_ok=True)
    if path.exists() and path.read_bytes()==data:return
    fd,tmp=tempfile.mkstemp(dir=path.parent,suffix=".tmp")
    try:
        with os.fdopen(fd,"wb") as f:f.write(data)
        os.replace(tmp,path)
    finally:
        if os.path.exists(tmp):os.unlink(tmp)

def extract_icon(z,plist_name,plist,bundle,icon_dir):
    best=None
    for item in icon_candidates(z,plist_name,plist):
        try:
            with z.open(item) as f:data=f.read(MAX_ICON+1)
            norm,w,h=normalize_png(data)
            # Prefer a genuine iPhone icon, then the greatest pixel area.
            name=item.filename.lower()
            rank=("~ipad" not in name,w*h)
            if best is None or rank>best[0]:best=(rank,norm)
        except (ValueError,OSError,zlib.error,struct.error,RuntimeError):
            continue
    if not best:return {"iconStatus":"missing"}
    data=best[1]
    # Prevent a malicious Info.plist from controlling a filesystem path.
    safe=re.sub(r"[^a-zA-Z0-9.-]","-",bundle)[:100]
    digest=hashlib.sha256(data).hexdigest()[:16]
    filename=safe+"-"+digest+".png"
    atomic_bytes(icon_dir/filename,data)
    return {"iconStatus":"verified","iconPath":"icons/"+filename}

def default_icon(icon_dir):
    # Neutral fallback, never impersonates the repository owner's avatar.
    w=h=96
    rows=bytearray()
    for y in range(h):
        rows.append(0)
        for x in range(w):
            box=26<=x<70 and 22<=y<74
            square=32<=x<64 and 29<=y<67
            rows.extend((238,241,247) if square else (140,153,174) if box else (68,82,105))
    data=PNG+chunk(b"IHDR",struct.pack(">IIBBBBB",w,h,8,2,0,0,0))+chunk(b"IDAT",zlib.compress(bytes(rows),9))+chunk(b"IEND",b"")
    atomic_bytes(icon_dir/"default.png",data)
