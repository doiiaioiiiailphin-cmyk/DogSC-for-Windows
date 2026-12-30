"""Rebuild assistant tag metrics exclusively from stock measurements and strings.

Usage: python tools/agent_metrics.py <AgentTimelineViews run number>
The numeric suffix and pulse probes are independent system control tests.
"""
from __future__ import annotations

from pathlib import Path
import argparse
import hashlib
import json
import re

ROOT = Path(__file__).resolve().parents[1]
SWIFT = ROOT.parent / "dogsc" / "Sources" / "DogSCApp"
RUNS = ROOT / ".build" / "audit" / "runs"
NUMERIC = 52697226355
PULSE = 52698388338
TARGET = ROOT / "studio" / "agent_metrics.json"


def load(path):
    return json.loads(path.read_bytes())


def references(run):
    return RUNS / str(run) / "dogsc-native" / "AgentTimelineViews" / "ink"


def decompose(text, numeric):
    digit, edge, progress, clock, colon = numeric
    amount = 0.
    if text.startswith("‹ "):
        amount += edge
        text = text[2:]
    if text.endswith(" ›"):
        amount += edge
        text = text[:-2]
    if "  " in text:
        text, suffix = text.rsplit("  ", 1)
        amount += sum(c.isdigit() for c in suffix)*digit
        amount += progress if "/" in suffix else clock + (suffix.count(":")-1)*colon
    key = re.sub("[0-9]", "", text)
    amount += (len(text)-len(key))*digit
    return "@"+key, amount


def compile_metrics(run):
    root = references(run)
    files = [root/"labels.json", RUNS/str(NUMERIC)/"dogsc-native/small/numeric.json",
             RUNS/str(PULSE)/"dogsc-native/small/survey-pulse.json"]
    records, probe, pulse = map(load, files)
    assert len(pulse)==601 and pulse[0]==0 and pulse[-1]==1 and all(a<=b for a,b in zip(pulse,pulse[1:]))
    d = {k:v[0] for k,v in probe["digits10.5"].items()}
    numeric = [d["0"], d["‹ A"]-d["A"], d["A  0/0"]-d["A"]-2*d["0"],
               d["A  00:00"]-d["A"]-4*d["0"], d["A  00:00:00"]-d["A  00:00"]-2*d["0"]]
    assert abs(numeric[1]-d["A ›"]+d["A"])<1e-5
    assert abs(numeric[0]*10-d["0123456789"]) < 1e-5
    assert len({r["group"] for r in records}) == 8 and len(records) >= 344
    sizes = {"@numeric": numeric}
    # CATextLayer is a single attributed string. Check if the tag changes
    # with theme/scale before sharing any metric between those presentations.
    for row in records:
        text, box = row["text"], row["size"]
        assert row["pointSize"]==10.5 and len(box)==2 and min(box)>0
        assert sizes.setdefault(text,box)==box, (text,sizes[text],box)
        base, addition = decompose(text, numeric)
        size = [box[0]-addition,box[1]]
        previous = sizes.setdefault(base, size)
        if abs(previous[0]-size[0])>0.0001 or previous[1]!=size[1]:
            raise ValueError((text,base,previous,size))
    sources = [(SWIFT/f).read_text("utf-8") for f in
               ("Editor/Timeline/AgentTimelineInk.swift", "Agent/AgentTimelineWork.swift")]
    keys = list(dict.fromkeys(re.findall(r'appLocalized\("([^"]+)"\)', "\n".join(sources))))
    assert len(keys)==23
    catalog = (SWIFT.parent/"DogSCAgentProtocol/AgentToolCatalog.swift").read_text("utf-8")
    methods = dict(re.findall(r'name: "(\w+)",\s*method: "([\w.]+)"',catalog))
    assert set(methods)=={item["name"] for item in load(ROOT/"studio/catalog.json")}
    chat = (SWIFT/"Agent/AgentChat.swift").read_text("utf-8").splitlines()
    titles = {}
    for names, title in re.findall(r'case (.+?): return appLocalized\("([^"]+)"\)',"\n".join(chat[1352:1386])):
        for name in re.findall(r'"([\w.]+)"',names):
            titles[name]=title
    tools = {name:[method,titles.get(name)] for name,method in methods.items()}
    assert len(tools)==39
    report = (SWIFT/"Agent/AgentBridgeServer.swift").read_text("utf-8").splitlines()
    unsuccessful = "\n".join(report[2055:2066])
    failures = {}
    for names,title in re.findall(r'case (.+?): appLocalized\("([^"]+)"\)',unsuccessful):
        for method in re.findall(r'"([\w.]+)"',names):
            failures[method] = title
    failures["*"] = re.search(r'default: appLocalized\("([^"]+)"\)',unsuccessful)[1]
    assert len(failures)==13 and set(failures)-{"*"} <= set(methods.values())
    keys += re.findall(r'appLocalized\("([^"]+)"\)', "\n".join(report[682:730]))
    data = dict(version=1, runs=[run, NUMERIC, PULSE], keys=keys, sizes=sizes, hz=480, pulse=pulse, tools=tools, failures=failures,
                sha256={f.name:hashlib.sha256(f.read_bytes()).hexdigest() for f in files})
    TARGET.write_text(json.dumps(data,ensure_ascii=False,sort_keys=True,separators=(",",":"))+"\n",
                      encoding="utf-8",newline="\n")
    print(len(records),"presentations",len(sizes)-1,"text metrics",len(pulse),"samples",TARGET.stat().st_size)


if __name__ == "__main__":
    cli=argparse.ArgumentParser()
    cli.add_argument("run",type=int)
    compile_metrics(cli.parse_args().run)
