"""Validate and pack the exact, upstream-rendered, unlabelled inspector assets."""
from pathlib import Path
from zipfile import ZipFile,ZIP_DEFLATED,ZipInfo
import hashlib,io,json,re,sys
from PIL import Image

root=Path(__file__).resolve().parents[1]
target=root/"studio"/"inspector_assets.zip"
code="f57b46968b81fbf4bed287fe6e5ee68eb65639bc"
def verify(data,name):
    if name=="cursor.json":
        records=json.loads(data)
        if len(records)!=11 or records[0]["id"]!="system.automatic":
            raise ValueError(name)
        return
    if not re.fullmatch(r'(?:frame|grid|dynamic|click|cursor)-[a-zA-Z0-9-]+-[12]x\.png',name):raise ValueError(name)
    img=Image.open(io.BytesIO(data))
    assert img.format=="PNG" and max(img.size)<=300 and min(img.size)>5 and img.getbbox()
    img.load()
def digest(data):return hashlib.sha256(data).hexdigest()
def write(archive,name,data):
    member=ZipInfo(name,date_time=(2026,1,1,0,0,0))
    member.compress_type=ZIP_DEFLATED
    archive.writestr(member,data)
def pack(base):
    assert (base/"source.txt").read_text().strip()==code
    assert (base/"verified.txt").read_text().strip()=="Upstream untouched"
    directory=next(base.glob("EditorViews*/controls"))
    rows={}; written=set()
    with ZipFile(target.with_suffix(".tmp"),'w',compression=ZIP_DEFLATED,compresslevel=9) as z:
        for p in sorted(directory.iterdir()):
            assert p.is_file() and not p.is_symlink()
            raw=p.read_bytes()
            verify(raw,p.name)
            key=digest(raw)
            if key not in written:
                write(z,key,raw)
                written.add(key)
            rows[p.name]=key
        assert len(rows)==1045
        index=dict(run=base.parent.name,source=code,files=rows)
        write(z,'index.json',json.dumps(index,sort_keys=True).encode())
    target.with_suffix(".tmp").replace(target)
def check():
    with ZipFile(target) as z:
        index=json.loads(z.read('index.json'))
        assert index['source']==code and len(index['files'])==1045
        for k,h in index['files'].items():
            data=z.read(h)
            assert digest(data)==h
            verify(data,k)
        print("Verified",len(index["files"]),"files,",len(z.namelist())-1,"unique,",target.stat().st_size,"bytes")
if __name__=="__main__":
    if len(sys.argv)>1 and sys.argv[1]!='--check':pack(Path(sys.argv[1]))
    check()
