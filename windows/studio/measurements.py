"""Lookup of invariant control dimensions from tools/emit_mac_metrics.py."""
from functools import lru_cache
from pathlib import Path
import json,re
from .theme import ink,tr


@lru_cache(maxsize=1)
def data():
    return json.loads(Path(__file__).with_name("mac_metrics.json").read_bytes())


def ui():
    return data()["en" if ink.language=="en" else "zh-Hans"]


def token(category,key):
    return data()["tokens"][category][key]


def measured(key,w=None,h=None,*,role=None):
    if role:pair=ui()["names"].get(role+"|"+tr(key))
    else:pair=ui()["ids"].get(key)
    if not pair:return w,h
    return pair[0] or w,pair[1] or h


def field(title,text,w,h=26):
    fmt=re.sub(r'\d','#',text.replace('−','-').replace(' ','').replace('秒','s'))
    values=ui()
    pair=values["numbers"].get(tr("编辑")+tr(title)+"|"+fmt) or values["patterns"].get(fmt)
    if pair:return pair[0] or w,pair[1] or h
    return w,h


def identify(widget,key):
    widget.setProperty("accessibilityIdentifier",key)
    return widget


def fit(widget,key,w,h):
    identify(widget,key)
    widget.setFixedSize(*measured(key,w,h))
    return widget
