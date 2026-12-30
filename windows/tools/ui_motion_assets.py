"""Package original SwiftUI sample tables and control rasterizations."""
from __future__ import annotations
import hashlib
import json
import math
from pathlib import Path
from zipfile import ZipFile, ZIP_DEFLATED
import sys

VERSION="f57b46968b81fbf4bed287fe6e5ee68eb65639bc"
FINGERPRINT="0e37ba9faa39244909795426a25b2c7dbc1dae2f643040ee370786bd8bb715cb"
SUPPLEMENTS=((52584015896,"popover/popover.json","3b0a16158bed99d22672b27e5d9c704dd557455d02035563c08b5978c11d5f43"),
             (52583863742,"MotionViews/motion.json","cf249487e398015977547de06e7f336f9cc2c5aed09d005902fcbb2f93842af5"),
             (52590319335,"MotionViews/motion.json","c5fbb836d104b65d18d8f892e0f32069206581f449030621bc84f30a29010f28"),
             (52658888423,"MotionViews/motion.json","673858adb983ac77ba3b4b1c92228dc6ca3c1841dfa93e13474067fdcf79e152"),
             (52661678789,"MotionViews/motion.json","5d900b5356e252cc511b9fd7ef1fcb583095a483761623f956a7b9c1a5744aff"))
ROOT=Path(__file__).resolve().parents[1]


def pack(root):
    if (root/"source.txt").read_text().strip()!=VERSION or (root/"verified.txt").read_text().strip()!="Upstream untouched":
        raise ValueError("Original code verification is missing")
    out=ROOT/"ui_motion.zip"
    folder=root/"MotionViews"
    samples=(folder/"motion.json").read_bytes()
    if hashlib.sha256(samples).hexdigest()!=FINGERPRINT:
        raise ValueError("Unexpected SwiftUI response data")
    table=json.loads(samples)
    assert table["hz"]==480 and table["reduced"] is False and len(table["values"])==15
    for key,seq in table["values"].items():
        assert seq[0]==0 and seq[-1]==1 and all(math.isfinite(t) for t in seq),key
    files=sorted(folder.glob("*.png"))
    assert len(files)==996
    timing=root.parent.parent/"52594967504"/"dogsc-native"
    if ((timing/"source.txt").read_text().strip()!=VERSION or
            (timing/"verified.txt").read_text().strip()!="Upstream untouched"):
        raise ValueError("Changed opening timing test")
    captions=sorted((timing/"MotionViews").glob("timing-*.png"))
    assert len(captions)==360
    if hashlib.sha256(b"".join(x.read_bytes() for x in captions)).hexdigest()!="ff76247bdbfaad9aca25d5017ff279f818a6259f9037b0366c91d30f7ece2282":
        raise ValueError("Unexpected opening timing images")
    files+=captions
    inventory={"commit":VERSION,"run":52579720379,"files":{}}
    with ZipFile(out.with_suffix(".tmp"),"w",compression=ZIP_DEFLATED,compresslevel=6) as bundle:
        bundle.writestr("upstream/motion.json",samples)
        corners=root.parent.parent/"52661723620"/"dogsc-native"
        paths=(corners/"corners.json").read_bytes()
        if ((corners/"source.txt").read_text().strip()!=VERSION or
                (corners/"verified.txt").read_text().strip()!="Upstream untouched" or
                hashlib.sha256(paths).hexdigest()!="42cb1e570fafe360dce16de1e02cc38c2a3df3df7bcd1209dcdead71a62e3af3"):
            raise ValueError("Unexpected SwiftUI contour measurements")
        # Check each reference size independently. A texture tile never
        # compresses the curved parts of the original control.
        contours=json.loads(paths)
        assert len(contours)==3255
        for radius in (8,9):
            for half in range(5):
                source=contours[f"{radius}-{half}-160-96"]
                for w,h in [(86,52),(91,55),(113,72)]:
                    ref=contours[f"{radius}-{half}-{w}-{h}"]
                    assert len(source)==len(ref)
                    for a,b in zip(source,ref):
                        assert a[0]==b[0] and len(a)==len(b)
                        for i,(x,y) in enumerate(zip(a[1:],b[1:])):
                            old,new=((160,w),(96,h))[i%2]
                            v=x if x<old/2 else new/2 if x==old/2 else new-(old-x)
                            assert abs(v-y)<1e-6,(radius,half,w,h,a,b)
        bundle.writestr("upstream/corners.json",paths)
        inventory["files"]["upstream/corners.json"]=hashlib.sha256(paths).hexdigest()
        for run,key,sha in SUPPLEMENTS:
            directory=root.parent.parent/str(run)/"dogsc-native"
            packet=(directory/key).read_bytes()
            if ((directory/"source.txt").read_text().strip()!=VERSION or hashlib.sha256(packet).hexdigest()!=sha
                    or (directory/"verified.txt").read_text().strip()!="Upstream untouched"):
                raise ValueError(key)
            supplement=json.loads(packet)
            assert supplement["hz"]==table["hz"]
            for name,curve in supplement["values"].items():
                if name in table["values"]:
                    assert curve==table["values"][name],name
                assert curve[0]==0 and curve[-1]==1 and len(curve)>10 and all(math.isfinite(x) for x in curve)
                table["values"][name]=curve
            bundle.writestr("upstream/"+str(run)+".json",packet)
            if run==52590319335:
                choices=sorted((directory/"MotionViews").glob("choice-*.png"))
                assert len(choices)==1008
                files+=choices
            if run in (52583863742,52590319335):
                for appearance in ("light","dark"):
                    prefix=("switch-" if run==52583863742 else "switch2-")+appearance
                    track=directory/"MotionViews"/prefix
                    times=json.loads((track/"times.json").read_bytes())
                    assert times[0]==0 and times[-1]>=.29 and sorted(times)==times
                    for frame in ["times.json"]+[f"{i}.png" for i in range(len(times))]:
                        raw=(track/frame).read_bytes()
                        inventory["files"][prefix+"/"+frame]=hashlib.sha256(raw).hexdigest()
                        bundle.writestr(prefix+"/"+frame,raw)
        bundle.writestr("motion.json",json.dumps(table,sort_keys=True,ensure_ascii=False,separators=(",",":")))
        for path in files:
            raw=path.read_bytes()
            if not raw.startswith(b"\x89PNG\r\n\x1a\n"):raise ValueError(path)
            inventory["files"][path.name]=hashlib.sha256(raw).hexdigest()
            bundle.writestr(path.name,raw)
        bundle.writestr("index.json",json.dumps(inventory,sort_keys=True))
    with ZipFile(out.with_suffix(".tmp")) as bundle:
        assert not bundle.testzip()
        for name,digest in inventory["files"].items():
            assert hashlib.sha256(bundle.read(name)).hexdigest()==digest
    import time
    for attempt in range(60):
        try:
            out.with_suffix(".tmp").replace(out)
            break
        except PermissionError:
            if attempt>=59:raise
            time.sleep(.5)
    print(len(files),len(table["values"]),out.stat().st_size)


if __name__=="__main__":
    pack(Path(sys.argv[1]))
