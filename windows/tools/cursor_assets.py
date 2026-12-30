"""Validate the original DogSC cursor outputs and compare Swift evaluations on both platforms."""
from pathlib import Path
from zipfile import ZipFile,ZIP_DEFLATED,ZipInfo
import hashlib,json,io,re,sys
from PIL import Image
import numpy as np

root=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(root))
from engine.native_core import NativePointer, MODES
output=root/"engine"/"cursor_assets.zip"

def pack(source):
    assert (source/"source.txt").read_text().strip()=="f57b46968b81fbf4bed287fe6e5ee68eb65639bc"
    assert (source/"verified.txt").read_text().strip()=="Upstream untouched"
    folder=next(source.glob("CursorViews*"))
    meta=json.loads((folder/"shapes.json").read_bytes())
    assert len(meta)>=18 and len({p["id"] for p in meta})==len(meta)
    def store(z,k,data):
        entry=ZipInfo(k,date_time=(2026,1,1,0,0,0))
        entry.compress_type=ZIP_DEFLATED
        z.writestr(entry,data)
    seen=set()
    temp=output.with_suffix(".partial")
    with ZipFile(temp,"w") as archive:
        for item in meta:
            assert item["id"].startswith(("system.","dogsc."))
            assert 0<=item["rgb"]<2**24 and item["reference"]>0
            assert all(0<=x<=1 for x in item["hotspot"])
            assert min(item["size"])>0 and len(item["art"])==5
            assets=[]
            for name in item["art"]:
                assert re.fullmatch(r'shape-\d+-(?:36|88|220|544|1088)\.png',name)
                data=(folder/name).read_bytes()
                im=Image.open(io.BytesIO(data))
                assert im.format=="PNG" and max(im.size)<=2400 and im.getbbox()
                key=hashlib.sha256(data).hexdigest()
                if key not in seen:store(archive,key,data)
                seen.add(key)
                assets.append((im.height,key))
            item["art"]=assets
        index=dict(run=source.parent.name,shapes={v["id"]:v for v in meta})
        store(archive,"index.json",json.dumps(index,ensure_ascii=False,sort_keys=True).encode())
    temp.replace(output)
    print(len(meta),"roles,",len(seen),"distinct renders,",output.stat().st_size,"bytes")
    test(folder)

def test(folder):
    points=json.loads((folder/"points.json").read_bytes())
    expected=json.loads((folder/"states.json").read_bytes())
    rows=[[p["time"],p["location"]["x"],p["location"]["y"],int(p["kind"]=="leftClick"),0,0] for p in points]
    model=NativePointer(rows,[""])
    errors={}
    modes=dict(zip(("平滑","灵动","适中","快速","无"),MODES))
    for item in expected:
        motion=item["mode"]
        values=model.evaluate(item["time"],modes[motion])
        diff=np.abs(np.subtract(values[:7],item["values"]))
        errors.setdefault(motion,[]).append(diff.tolist())
    assert set(errors)==set(modes)
    report={k:dict(samples=len(v),maximum=np.max(v,axis=0).tolist(),mean=np.mean(v,axis=0).tolist())
            for k,v in errors.items()}
    target=root/".build/audit/cursor-math.json"
    target.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding="utf8")
    print({k:(v["samples"],max(v["maximum"])) for k,v in report.items()})
    assert max(max(v["maximum"]) for v in report.values()) < 1e-9

def verify():
    with ZipFile(output) as z:
        idx=json.loads(z.read("index.json"))
        for k in z.namelist():
            assert k=="index.json" or hashlib.sha256(z.read(k)).hexdigest()==k
        print("verified",len(idx["shapes"]),idx["run"])
if __name__=="__main__":
    if len(sys.argv)>1:pack(Path(sys.argv[1]))
    verify()
