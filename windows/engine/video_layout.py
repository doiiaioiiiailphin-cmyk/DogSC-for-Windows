"""RecorderCore.VideoClip layout, mask framing and legacy inset coverage."""
from __future__ import annotations

from math import isfinite


def _number(value,default):
    return float(value) if isinstance(value,(int,float)) and -1e12<value<1e12 and isfinite(value) else default


def original_aspect(item,canvas_ratio):
    """Source height / width; the circular mask is square but the source is not."""
    width=max(.001,_number(item.get("w"),.32))
    inferred=_number(item.get("h"),.22)/(width*canvas_ratio)
    return max(.001,min(100.,_number(item.get("video_aspect"),inferred)))


def aspect(item,canvas_ratio):
    source=original_aspect(item,canvas_ratio)
    turn=(item.get("media_rotation") or {}).get("quarterTurns",0)
    return 1./source if turn % 2 else source


def corner(item,canvas_ratio):
    unit=min(1.,1/canvas_ratio)/1080.
    extent=max(.001,_number(item.get("w"),.32)*min(1.,aspect(item,canvas_ratio)))
    legacy=_number(item.get("radius"),0.)*unit/extent
    return min(.5,max(0.,_number(item.get("mask_radius"),legacy or .12)))


def geometry(item,canvas_ratio,*,width=None,shape=None,radius=None):
    shape=shape or item.get("shape","rectangle")
    w=item.get("w",1.) if width is None else width
    source=aspect(item,canvas_ratio)
    mask=1. if shape=="circle" else source
    amount=corner(item,canvas_ratio) if radius is None else min(.5,max(0.,radius))
    points=w*min(1.,source)*1080*max(1.,canvas_ratio)
    return dict(w=w,h=w*mask*canvas_ratio,shape=shape,video_aspect=original_aspect(item,canvas_ratio),
                mask_radius=amount,radius=amount*points if shape=="rounded" else 0.,
                preserve_aspect=True,fit="cover")


def framing_axes(item,canvas_ratio):
    source=aspect(item,canvas_ratio)
    mask=1. if item.get("shape")=="circle" else source
    scale=max(mask/source,1.)*max(1.,item.get("content_scale",1.))
    return (1/scale < 1-.000001, mask/scale < source*(1-.000001))


def legacy_threshold(item,canvas_ratio):
    """Freeze automatic coverage when decoding, before a user changes the layout."""
    w=_number(item.get("w"),0.)
    if (item.get("shape","rectangle")!="rectangle" or item.get("opacity",1.)<.999 or
            w<=0 or w+.002<1+2*abs(item.get("x",.5)-.5)):
        return None
    return (1+2*abs(item.get("y",.5)-.5)-.002)/(w*aspect(item,canvas_ratio))


def mode(item,camera_only_full=False,canvas_ratio=16/9):
    value=item.get("camera_mode","original")
    if value!="automatic":
        return value
    minimum=item.get("legacy_minimum_aspect")
    if "legacy_minimum_aspect" not in item:
        minimum=legacy_threshold(item,canvas_ratio)
    return "inset" if camera_only_full and minimum is not None and canvas_ratio>=minimum else "original"

