"""Compile the original Core Image kernel bodies for Direct3D 11.

Only the kernel dialect, sampler adapters and render targets are supplied here.
The implementation of each texture, shutter and lens composite comes from the
pinned original source at build time.
"""
from __future__ import annotations
import ctypes as c
from hashlib import sha256
from pathlib import Path
import re
import subprocess
import sys
import textwrap

ROOT=Path(__file__).resolve().parents[1]
SOURCE=ROOT.parent/"dogsc"/"Sources"/"DogSCApp"/"MediaEngine"
OUT=ROOT/".build"/"optics"
CXX=ROOT/"native-optics"
TARGET=ROOT/"engine"/"DogSCOptics.dll"
HASHES={
    "ScreenOpticsRenderer.swift":"e105e69c6dccd1353c9ddf6aabd23ce2757e9674ece60335cbdf2617ffa39d04",
    "SharedFrameRenderer.swift":"000afde64b75d30781321d3e522733957233ce564845a852850c01d47215c583",
}


def original(file):
    data=(SOURCE/file).read_bytes().replace(b"\r\n",b"\n")
    if sha256(data).hexdigest()!=HASHES[file]:raise ValueError(file)
    return data.decode("utf8")


def block(source,prefix):
    begin=source.index('"""',source.index(prefix))+3
    return textwrap.dedent(source[begin:source.index('"""',begin)]).strip()


def adapt(text):
    text=re.sub(r"\bkernel\s+","",text)
    text=re.sub(r"\bsampler\b","Texture2D<float4>",text)
    text=text.replace("__sample","float4")
    text=re.sub(r"\bvec3\(","rgb3(",text)
    text=re.sub(r"\bvec([234])\b",r"float\1",text)
    for a,b in (("fract","frac"),("mix","lerp"),("mod","fmod"),("sample","ciSample")):
        text=re.sub(r"\b"+a+r"\(",b+"(",text)
    return text


def shaders():
    src=original("ScreenOpticsRenderer.swift")
    shared=original("SharedFrameRenderer.swift")
    pre=(CXX/"CoreImage.hlsl").read_text(encoding="utf8")
    yield "fullscreen",(CXX/"Fullscreen.hlsl").read_text(encoding="utf8")
    yield "identity",pre+"\nfloat4 main(float4 pos:SV_POSITION):SV_Target { return t0.Load(int3(pos.xy,0)); }"
    template=block(src,"private static func kernel(")
    curvature=re.search(r"let curvature = ([\d.]+)",src).group(1)
    tube=block(src,"let tubeAddress").replace(r"\(curvature)",curvature)
    for key in ("crt","vhs","fish","film","macro","prism"):
        contents=block(src,"let "+key+" = kernel(")
        kernel=template.replace(r"\(body)",contents).replace(r"\(coordinates)",tube if key=="crt" else "destCoord()")
        yield key,pre+adapt(kernel)+"""
float4 main(float4 pos:SV_POSITION):SV_Target {
    setPos(pos.xy);
    return screenLook(t0,b0.xy,b0.zw,b1.x,b1.y,b1.z,b2.xy,b2.zw,b1.w);
}
"""
    yield "shutter",pre+adapt(block(src,"let shutter"))+"""
float4 main(float4 pos:SV_POSITION):SV_Target {
    setPos(pos.xy);
    return screenShutter(t0,0.5*b0.xy,b3.xy,b3.zw,b4.xy,b4.zw,b5.xy,b5.zw,b6.x);
}
"""
    yield "composite",pre+adapt(block(shared,"let lensComposite"))+"""
float4 main(float4 pos:SV_POSITION):SV_Target {
    setPos(pos.xy);
    int3 index=int3(pos.xy,0);
    return finish(lensComposite(t0.Load(index),t1.Load(index),b0.zw,1.0/b0.xy,b6.y));
}
"""
    for shader in ("Filters","Depth"):
        yield shader.lower(),pre+(CXX/(shader+".hlsl")).read_text(encoding="utf8")


def blob(ptr):
    # ID3DBlob inherits IUnknown.
    if not ptr:return b""
    table=c.cast(ptr,c.POINTER(c.POINTER(c.c_void_p))).contents
    try:
        data=c.WINFUNCTYPE(c.c_void_p,c.c_void_p)(table[3])(ptr)
        size=c.WINFUNCTYPE(c.c_size_t,c.c_void_p)(table[4])(ptr)
        return c.string_at(data,size)
    finally:c.WINFUNCTYPE(c.c_uint32,c.c_void_p)(table[2])(ptr)


def compile_hlsl(name,text):
    ptr=c.c_void_p
    txt=c.c_char_p
    ref=c.POINTER(ptr)
    uint=c.c_uint32
    compiler=c.WinDLL("d3dcompiler_47.dll").D3DCompile
    compiler.argtypes=[txt,c.c_size_t,txt,ptr,ptr,txt,txt,uint,uint,ref,ref]
    compiler.restype=c.c_long
    mode=b"vs_5_0" if name=="fullscreen" else b"ps_5_0"
    out=ptr()
    log=ptr()
    data=text.encode("utf8")
    (OUT/(name+".hlsl")).write_bytes(data)
    result=compiler(data,len(data),name.encode("ascii"),None,None,b"main",mode,(1<<11)|(1<<15),0,c.byref(out),c.byref(log))
    msg=blob(log)
    if msg:print(msg.decode(errors="replace").rstrip("\0"))
    if result<0:raise RuntimeError(name+" "+hex(result&0xffffffff))
    return blob(out)


def zoom_kernel():
    """100 equal-weight CIZoomBlur taps measured on the original CIContext.

    Reference: macOS calibration run 52595301646, edge.json. Each isolated
    step gives the position sampled at one offset from the optical centre.
    """
    import gzip,json
    source=gzip.decompress((CXX/"ZoomSamples.json.gz").read_bytes())
    if sha256(source).hexdigest()!="540965e32a2b2321d1868357ec42ba1349c1508683aa4e85351c562c699fa31c":
        raise ValueError("Changed Core Image measurements")
    rows=[]
    for i,(strength,distance,*samples) in enumerate(json.loads(source)):
        assert strength==(i+3)/20 and distance==200000/strength
        groups=[]
        last=-10
        previous=0.
        for x,t in zip(samples[::2],samples[1::2],strict=True):
            if x>last+2:groups.append([])
            groups[-1].append((x,t-previous))
            last=x
            previous=t
        assert len(groups)==100
        offsets=[]
        for taps in groups:
            total=sum(w for x,w in taps)
            assert .0099<total<.0101
            delta=sum(w*x for x,w in taps)/total
            offsets.append(delta/(distance+delta))
        assert offsets==sorted(offsets) and offsets[0]==0 and offsets[-1]<.3
        rows.append("{"+",".join("%.11ff"%s for s in offsets)+"}")
    assert len(rows)==248
    return "static constexpr float zoomTable[248][100]={\n"+",\n".join(rows)+"\n};"


def build():
    from native_chrome import corner_kernel
    OUT.mkdir(parents=True,exist_ok=True)
    corner_kernel(OUT)
    arrays=[]
    names=[]
    for name,source in shaders():
        code=compile_hlsl(name,source)
        assert code[:4]==b"DXBC"
        print(name,len(code))
        names.append(name)
        arrays.append(f"static const unsigned char shader_{name}[]={{"+",".join(map(str,code))+"};")
    arrays.append("static const EffectCode programs[]={"+",".join(
        "{shader_"+key+",sizeof(shader_"+key+")}" for key in names)+"};")
    arrays.append(zoom_kernel())
    (OUT/"Compiled.h").write_text("\n".join(arrays),encoding="ascii")
    if "--shaders" in sys.argv:return
    subtree=[str(n) for n in (CXX/"Optics.cpp",CXX/"Chrome.cpp")]
    subprocess.run(["cl.exe","/std:c++17","/O2","/MD","/EHsc","/LD","/nologo","/W4",
                    "/I"+str(OUT),*subtree,"/link","/OUT:"+str(OUT/TARGET.name),
                    "/guard:cf","/DYNAMICBASE","/NXCOMPAT","d3d11.lib","dxgi.lib"],cwd=OUT,check=True)
    (OUT/TARGET.name).replace(TARGET)
    print(TARGET,sha256(TARGET.read_bytes()).hexdigest())


if __name__=="__main__":build()
