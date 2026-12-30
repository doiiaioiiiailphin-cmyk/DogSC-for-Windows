"""Offline, per-control viewer beside the original PNGs. Render QA only."""
import sqlite3, json, hashlib, argparse, itertools, os, collections
from pathlib import Path
from mac_controls import DEST,BASE,ROOT,AUDIT,js

def dump(path,body):
    content=body.encode("utf8")
    if not path.exists() or path.read_bytes()!=content:
        t=path.with_suffix(".new")
        t.write_bytes(content)
        t.replace(path)

def load_json(obj):
    return json.loads(obj) if obj else None

def verified(item):
    ext=item.get("extra",{})
    line=ext.get("line",{})
    return (item["source"]=="SwiftUI.Text.Layout" and "font" in item and
            item.get("in_bounds")==1 and not ext.get("hidden") and not line.get("truncated") and
            (ext.get("samePNG") is True or line.get("region",{}).get("same") is True))

def template():
    raw=(ROOT/"tools"/"mac_controls.html").read_text(encoding="utf-8")
    if not (DEST/"差异.js").is_file():
        raw=raw.replace('<script src="差异.js"></script>','')
    dump(DEST/"index.html",raw)

def build():
    db=sqlite3.connect(DEST/"控件参数.sqlite3")
    db.row_factory=sqlite3.Row
    index=[]
    words=collections.defaultdict(set)
    types=collections.defaultdict(set)
    lines=collections.defaultdict(set)
    assets=DEST/"数据"
    assets.mkdir(exist_ok=True,parents=True)
    total=0
    for row in db.execute("select * from shots order by id"):
        sid=row["id"]
        entry={k:row[k] for k in ("id","run","scene","state","theme","language","width","height","png",
                                          "grid","status","method","nodes","name","scale","source","sha256")}
        if row["status"]=="ok" and row["nodes"]>0:
            controls=[]
            for n in db.execute("select * from controls where capture=? order by seq",(sid,)):
                item=dict(n)
                for key in ("layer","actions","font","extra"):item[key]=load_json(n[key])
                item.pop("capture")
                item={k:v for k,v in item.items() if v is not None and v!=""}
                controls.append(item)
                for word in (item.get("identifier"),item.get("label"),item.get("extra",{}).get("lineText")):
                    if not word or item.get("extra",{}).get("hidden"):continue
                    words[word].add(sid)
                    if "font" in item:types[word].add(sid)
                    if verified(item):lines[word].add(sid)
            tokens={k:load_json(v) for k,v in db.execute("select name,value from design_tokens where capture=?",(sid,))}
            packed=js({"items":controls,"palette":tokens})
            entry["fonts"]=sum("font" in n for n in controls)
            entry["layout"]=sum(verified(n) for n in controls)
            file=hashlib.sha256(packed.encode("utf8")).hexdigest()[:24]
            entry["key"]=file
            dump(assets/(file+".js"),"put('"+file+"',"+packed+");")
            total+=len(controls)
        index.append(entry)
    counts=json.loads((DEST/"统计.json").read_bytes())
    assert counts["shots"]==len(index) and counts["controls"]==total
    for i in index:
        assert (BASE/i["png"]).is_file() and (BASE/i["grid"]).is_file()
    data={"index":index,"counts":counts}
    for name,group in (("terms",words),("types",types),("verified",lines)):
        data[name]=[[k,sorted(v)] for k,v in group.items()]
    dump(DEST/"索引.js","window.DB="+js(data)+";")
    template()
    print(len(index),"captures",total,"observations",len(words),"terms")
    db.close()

if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--template",action="store_true")
    if parser.parse_args().template:template()
    else:build()
