"""Compile stable public layout observations. Never package screenshots or project values."""
from __future__ import annotations
from collections import Counter,defaultdict
import argparse,hashlib,json,sqlite3,math,re
from pathlib import Path
from mac_controls import ROOT,DEST,VERSION

def box_format(text):
    return re.sub(r'\d','#',text.replace('−','-').replace(' ','').replace('秒','s'))

def stats(rows):
    """Preserve only invariant dimensions. Fluttering or responsive dimensions are omitted."""
    result={}
    for name,obs in sorted(rows.items()):
        if len(obs)<2:continue
        width={w for w,h in obs}
        height={h for w,h in obs}
        size=[int(next(iter(col))) if len(col)==1 else None for col in (width,height)]
        if any(size):result[name]=size
    return result

def collect(db,lang):
    keys=defaultdict(list)
    names=defaultdict(list)
    values=defaultdict(list)
    row_types=defaultdict(list)
    aliases=defaultdict(set)
    reference=defaultdict(list)
    caps=defaultdict(list)
    # Only program-level names. Exclude generated clip UUIDs and per-project user content.
    for item in db.execute("""SELECT role,identifier,label,value,w,h,x,y,extra,scene,state,run
            FROM controls c JOIN shots s ON s.id=c.capture WHERE language=?
            AND (in_bounds=1 OR (s.scene IN ('settings','settings-english','editor-english')
                AND s.state LIKE '%shortcut%' AND ((role='AXStaticText' AND h=15) OR
                identifier LIKE 'editor.shortcuts.%')))
            AND s.status='ok' AND c.source IN ('AX','AX-text') AND w>0 AND h>0""",(lang,)):
        role,key,name,val,w,h,x,y,extra,scene,state,run=item
        if w%1 or h%1:continue
        r=(int(w),int(h))
        if scene in ("settings","settings-english","editor-english") and "shortcut" in state:
            if role=="AXStaticText" and h==15 and name:
                caps[name].append(r)
            if state=="settings-shortcuts-listening" and key=="editor.shortcuts.split":
                keys["editor.shortcuts.listening"].append(r)
                continue
        if key and re.fullmatch(r'(?:editor|settings|recorder|welcome|onboarding)(?:\.[a-zA-Z][A-Za-z0-9_-]{0,28})+',key):
            keys[key].append(r)
        if not scene.startswith("editor-"):continue
        if role=="AXStaticText" and scene=="editor-pose" and name and name.startswith(
                ("开头自动衔接前段或原始画面","拖动锚点调整构图，鼠标移出跟随范围后","当前录制没有鼠标轨迹 ·")):
            names[role+"|"+name].append(r)
        if role in ("AXCheckBox","AXUnknown","AXButton") and name:
            if role=="AXButton" and re.fullmatch(r"\d+:\d\d\.\d\d – \d+:\d\d\.\d\d",name):
                row_types[box_format(name)].append(r)
            if (re.fullmatch(r"[\u4e00-\u9fffA-Za-z %°×\-]{1,24}",name) and
                    not any(t in name for t in ("Fixture","Demo","设置检查","第一句","第一个","字幕内容"))):
                names[role+"|"+name].append(r)
            if role=="AXButton" and name.startswith(("编辑","Edit ")) and 38<=w<=104 and 20<=h<=32:
                info=json.loads(extra or "{}")
                fields=info.get("labels",[])
                value=val or next((v for v in fields if re.search(r"\d",v)),"")
                fmt=box_format(value)
                if "#" in fmt and re.fullmatch(r"[-#.%°s×px,]+",fmt) and len(fmt)<=12:
                    values[name+"|"+fmt].append(r)
                    row_types[fmt].append(r)
    return dict(ids=stats(keys),names=stats(names),numbers=stats(values),patterns=stats(row_types),
                shortcutLabels=stats(caps))

def typography(db):
    """Collect line widths and ascenders only from verified, visible stock labels."""
    dim=defaultdict(set)
    variants=defaultdict(set)
    anchors=defaultdict(set)
    monospace=defaultdict(set)
    checked=Counter()
    seen=set()
    for capture,scene,lang,png,font,detail in db.execute("""
        select c.capture,s.scene,s.language,s.png,c.font,c.extra from controls c
        join shots s on s.id=c.capture where c.source='SwiftUI.Text.Layout' and
        c.font is not null and c.in_bounds=1 and s.status='ok' order by c.capture,c.seq"""):
        # Only built-in editor views from the isolated, empty or synthetic
        # project. Never collect user-configurable device or file names.
        if not any(kind in png for kind in ("/ControlViews/","/GroupViews/","/SingleViews/","/LibraryViews/")):continue
        detail=json.loads(detail)
        line=detail.get("line",{})
        key=capture,line.get("index")
        stable=detail.get("samePNG") is True or line.get("region",{}).get("same") is True
        if (key in seen or detail.get("hidden") or not stable or
            line.get("truncated") or not detail.get("lineText")):continue
        seen.add(key)
        x,y,w,h=detail["lineBox"]
        title=detail["lineText"]
        if len(title)>90 or "/" in title or "\\" in title or "fixture." in title.casefold():continue
        face=json.loads(font)
        size=round(face["points"],5)
        if size<8 or size>32 or h<=0:continue
        locale="en" if lang.startswith("en") else "zh-Hans"
        # The point size is on the span. Baseline and line bounds come from
        # SwiftUI itself, not the print surface.
        asc=line["baseline"][1]-y
        style=f"{size:.8g}"
        anchors[locale,style].add((round(h,4),round(asc,4)))
        dim[locale,style,title].add(round(w,4))
        if "/LibraryViews/" in png and size==10.5:
            # EditorLibraryRail uses semibold for the selected tab. On
            # macOS the two variable-font instances report the same PS name.
            section=png.rsplit("-",3)[1]
            order=("media","titles","captions","music","assistant")
            index=line["index"]
            if 0<=index<len(order):
                weight=600 if order[index]==section else 500
                variants[locale,style,weight,title].add(round(w,4))
        if "Mono" in face["name"] and len(title) and line["runs"]==1:
            monospace[locale,style].add(round(w/len(title),5))
        checked[locale]+=1
    out={}
    for lang in ("zh-Hans","en"):
        box={size:list(next(iter(vals))) for (l,size),vals in anchors.items() if l==lang and len(vals)==1}
        widths={size+"|"+title:next(iter(vals)) for (l,size,title),vals in dim.items() if l==lang and len(vals)==1}
        mono={size:next(iter(vals)) for (l,size),vals in monospace.items() if l==lang and len(vals)==1}
        # macOS 26, SmallButtonViews 52692916659. Use the CoreText advance,
        # not the width of a rounded SwiftUI box divided by its glyph count.
        mono["10.5"]=6.49072265625
        assert [math.ceil(mono["10.5"]*n) for n in (16,64,128,256)]==[104,416,831,1662]
        # CoreText, native control run 52697226355, small/numeric.json.
        mono["14"]=8.654296875
        assert [mono["14"]*n for n in (1,16,64,128,256)]==[8.654296875,138.46875,553.875,1107.75,2215.5]
        if "12.5" not in mono:raise ValueError(("missing unambiguous mono advance",monospace))
        weights={f"{size}|{weight}|{title}":next(iter(vals))
                 for (l,size,weight,title),vals in variants.items() if l==lang and len(vals)==1}
        out[lang]=dict(box=box,widths=widths,mono=mono,weights=weights)
        print("Text.Layout",lang,checked[lang],"lines",len(widths),"stable widths",box)
    return out


def assistant_typography(db):
    """Keep per-line advances from stock empty states only, with no absolute positions."""
    lines=defaultdict(dict)
    for sid,locale,font,extra in db.execute("""select c.capture,s.language,c.font,c.extra
            from controls c join shots s on c.capture=s.id where s.scene='AssistantViews'
            and c.source='SwiftUI.Text.Layout' and s.status='ok' and c.font is not null
            and (s.state like '%-empty-%' or s.state like '%-suggestions%')
            order by c.capture,c.seq"""):
        meta=json.loads(extra)
        line=meta.get("line",{})
        if meta.get("samePNG") is not True or not line or not meta.get("lineText"):continue
        # PDF runs split at fallback fonts. The full line's typographic
        # width and baseline come directly from Text.Layout.
        x,y,width,h=meta["lineBox"]
        size=round(json.loads(font)["points"],4)
        if not 9<=size<=24:continue
        words=[(w["label"],round(w["box"][0]-x,4),round(w["box"][2],4)) for w in line.get("words",[])]
        lines[locale,sid,line["viewIndex"]].setdefault(line["index"],dict(
            size=size,text=meta["lineText"],w=round(width,4),h=h,a=line["baseline"][1]-y,
            words=words if locale=="en" and len(words)>1 else [],truncated=bool(line["truncated"])))
    out={}
    for (locale,_,_),by_index in lines.items():
        rows=[by_index[k] for k in sorted(by_index)]
        text="".join(r["text"] for r in rows)
        if "/" in text or "\\" in text or len(text)>130:continue
        if any(w in text for w in ("0:18","fixture")):continue
        if any(r["truncated"] for r in rows) and not (len(rows)==1 and text.endswith("...")):continue
        key=f'{rows[0]["size"]:.8g}|{text}'
        layouts=out.setdefault(locale,{}).setdefault(key,[])
        if rows not in layouts:layouts.append(rows)
    for page in out.values():
        for variants in page.values():
            variants.sort(key=lambda seq:(len(seq),-max(r["w"] for r in seq)))
    return out


def generate():
    db=sqlite3.connect(DEST/"控件参数.sqlite3")
    assert db.execute("select value from metadata where name='version'").fetchone()[0]==VERSION
    data={lang:collect(db,lang) for lang in ("zh-Hans","en")}
    # Typography, gap and icon constants come from the pristine design token source.
    source=ROOT.parent/"dogsc/Sources/DogSCApp/DesignSystem/EditorDesignTokens.swift"
    raw=source.read_text(encoding="utf8")
    tokens={}
    for typ in ("EditorInterfaceSpacing","EditorInterfaceRadius","EditorInterfaceHeight","EditorStateWash"):
        s=raw.split("enum "+typ+" {",1)[1].split("\n}",1)[0]
        tokens[typ]={k:float(v) for k,v in re.findall(r"static let (\w+): \w+ = ([0-9.]+)",s)}
    tokens["EditorTypography"]={k:[int(size),weight or "regular"] for k,size,weight in
            re.findall(r"static var (\w+): Font \{ .appUI\(size: (\d+)(?:, weight: \.(\w+))?",raw)}
    assert all(tokens.values())
    data["tokens"]=tokens
    data["typography"]=typography(db)
    data["assistant"]=assistant_typography(db)
    ranges=defaultdict(set)
    for text,width in db.execute("""select a.label,a.w from controls a join controls b
                       on a.capture=b.capture and a.seq+1=b.seq where b.identifier='editor.scene.scope'
                       and a.role='AXStaticText' and a.label like '%:% – %:%' and a.h=14"""):
        ranges[re.sub(r"\d","#",text)].add(int(width))
    data["rangeWidths"]={k:next(iter(v)) for k,v in ranges.items() if len(v)==1}
    data["source"]=VERSION
    # Spacing is measured relative to neighbours, never to a fixed screen size.
    def stable(query):
        values={round(x[0],4) for x in db.execute(query) if x[0] is not None}
        if len(values)!=1:raise ValueError((query,values))
        return int(values.pop())
    gaps={"compare":stable("""select b.x-(a.x+a.w) from controls a join controls b on a.capture=b.capture
                where a.identifier='editor.effects.compare' and b.identifier='editor.inspector.collapse' """),
          "back":stable("""select b.x-(a.x+a.w) from controls a join controls b on a.capture=b.capture and b.seq=a.seq+1
                where a.identifier='editor.settings.back' and b.role='AXButton' """)}
    keys=db.execute("""select b.label,b.w from controls a join controls b on a.capture=b.capture and b.seq=a.seq+1
            where a.identifier='editor.settings.back' and b.role='AXButton' group by 1,2""")
    data["parents"]={name:int(width) for name,width in keys if name}
    section=(source.parents[1]/"Editor"/"Inspector"/"EditorInspectorSection.swift").read_text(encoding="utf8")
    pad=re.search(r"\.padding\(\.horizontal, -(\d+)\)",section)
    assert pad and f".padding(.horizontal, {pad[1]})" in section
    gaps["disclosure"]=int(pad[1])
    disclosure=(source.parent/"EditorControls.swift").read_text(encoding="utf8").split("struct EditorDisclosure<",1)[1]
    inset=re.search(r"\.padding\(\.horizontal, -(\d+)\)",disclosure)
    assert inset and f".padding(.horizontal, {inset[1]})" in disclosure
    gaps["expandedButton"]=int(inset[1])
    gaps["swatchInset"]=stable("""select a.y-b.y from controls a join controls b on a.capture=b.capture
                  where a.label='预设颜色：紫色' and b.label='自定义点击颜色'""")
    data["gaps"]=gaps
    # Control heights and row spacings that survive theme and window changes.
    # The identity is matched before examining geometry to avoid nearest-box bias.
    def observed(what,where):
        return stable("select "+what+" from controls c join shots s on s.id=c.capture where s.status='ok' and "+where)
    data["motion"]={
        "shelf":observed("c.h","c.label in ('缓推','定格放大','拉远') and c.role='AXButton' and c.h>40 and s.scene like 'editor-%'"),
        "envelope":observed("c.h","c.label='缩放曲线' and c.role='AXUnknown'"),
        "tilt":observed("c.h","c.identifier='screen-motion.tilt-pad'"),
        "centerWidth":observed("c.w","c.label='居中缩放焦点'"),
        "centerHeight":observed("c.h","c.label='居中缩放焦点'"),
        "pageTop":stable("""select a.y-b.y-b.h from controls a join controls b on b.capture=a.capture
                           where a.identifier='editor.motion.pages' and b.identifier='editor.settings.back'"""),
        "shelfGap":stable("""select b.y-a.y-a.h from controls a join controls b on b.capture=a.capture
                          where a.label='缓推' and b.label='拉远' and a.h>40 and b.h>40 and a.role='AXButton' and b.role='AXButton'""")}
    shelf=(source.parents[1]/"Editor"/"Library"/"EditorMovementShelf.swift").read_text(encoding="utf8")
    for name,pattern in [("thumb",r"frame\(width: (\d+), height: (\d+)\)"),
                         ("preview",r"maximumSize: CGSize\(width: (\d+), height: (\d+)\)")]:
        data["motion"][name]=list(map(int,re.search(pattern,shelf).groups()))
    data["motion"]["debounce"]=int(re.search(r"milliseconds\((\d+)\)",shelf)[1])
    data["motion"]["close"]=float(re.search(r"scaleEffect\(close \? ([0-9.]+) :",shelf)[1])
    # The controls below live on multiple scroll pages. Derive relationships
    # between their actual AX siblings to avoid accumulating rounding errors.
    def adjacent(expr,scene,where):
        return stable("select "+expr+" from controls a join controls b on b.capture=a.capture "
                      "join shots s on s.id=a.capture where s.scene='"+scene+"' and "+where)
    data["motion"].update(
        pageBottom=adjacent("a.y+a.h-b.y-b.h","editor-shot-pace",
            "a.role='AXScrollArea' and b.label='删除片段' and a.x>1500 and a.w=322 and s.state in ('hold-bottom','more','slow-bottom')"),
        stepHeight=observed("c.h","s.scene='editor-shot-pace' and c.role='AXGroup' and c.label='开始位置'"),
        stepGap=adjacent("b.y-a.y-a.h","editor-shot-pace",
            "a.role='AXButton' and a.label='片段时间' and b.label='开始位置' and b.role='AXGroup'"),
        stepTail=adjacent("a.x+a.w-b.x-b.w","editor-shot-pace",
            "a.role='AXGroup' and a.label='开始位置' and b.label='编辑开始位置' and a.seq=b.parent"),
        pullGap=adjacent("b.y-a.y-a.h","editor-shot-pace",
            "a.role='AXUnknown' and a.label='缩放曲线' and b.label like '先聚焦，再沿%'"),
        tiltFooter=observed("c.w","s.scene='editor-perspective' and c.label='返回屏幕初始状态' and s.language like 'zh%'"),
        tiltStartGap=adjacent("b.y-a.y-a.h-2","editor-perspective",
            "a.role='AXButton' and a.label='定格聚焦' and b.label='开始位置' and a.parent=b.parent"),
    )
    samples=defaultdict(list)
    for theme,key,value in db.execute("select s.theme,t.name,t.value from design_tokens t join shots s on t.capture=s.id"):
        samples[theme,key].append(tuple(json.loads(value)))
    colors={}
    for (theme,key),values in samples.items():
        if len(set(values))==1:
            colors.setdefault(theme,{})[key]=list(values[0])
    if colors:data["colors"]=colors
    db.close()
    z=data["zh-Hans"]
    for key in ["editor.inspector.collapse","editor.settings.back","editor.effects.compare"]:
        assert all(z["ids"][key]),key
    assert z["ids"]["editor.settings.background"][0] is None
    assert len(z["shortcutLabels"])==len(data["en"]["shortcutLabels"])==35
    assert z["ids"]["editor.shortcuts.listening"]==[96,28]
    out=ROOT/"studio"/"mac_metrics.json"
    payload=json.dumps(data,ensure_ascii=False,separators=(",",":"),sort_keys=True).encode("utf8")
    if not out.exists() or out.read_bytes()!=payload:
        tmp=out.with_suffix(".next")
        tmp.write_bytes(payload)
        tmp.replace(out)
    print("mac_metrics.json",len(payload),hashlib.sha256(payload).hexdigest())
    for lang in ("zh-Hans","en"):
        print(lang,{k:len(v) for k,v in data[lang].items()})

if __name__=="__main__":
    generate()
