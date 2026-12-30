"""Session-only protections from TimelineTrackLocks.swift, applied to actual edits."""

from .document import AUXILIARY, lock_key, track

_TITLES = {
    "screen":"主轨道", "zoom":"缩放", "tilt":"3D 运镜", "camera":"摄像运动",
    "subtitle":"字幕", "screen_effects":"画面效果", "blur":"柔化与突出",
    "layer":"画面叠加", "sticker":"画面叠加", "motion":"画面叠加",
    "titles":"标题", "text":"标题"
}


def explanation(key):
    from .theme import tr
    title=tr(_TITLES.get(key.partition(":")[0],"音频"))
    return tr("“%@”已锁定。点轨道名称旁的锁，或在轨道菜单中全部解锁。").replace("%@",title)


def _primary_changed(before, after):
    # The source sequence includes per-occurrence style, crop, rate, source
    # clock and audio overrides. Renaming a recording or adding it to the bin
    # is not an edit of the primary track.
    a,b=before["clips"],after["clips"]
    if a!=b:
        if len(a)!=len(b):
            return True
        for old,new in zip(a,b):
            if old==new:
                continue
            if any(old.get(k)!=new.get(k) for k in old.keys() | new.keys()
                   if k not in ("name","source_name","recording_name","capture_fps","source_duration")):
                return True
    if before.get("crop")!=after.get("crop"):
        return True
    if before.get("recordings")!=after.get("recordings"):
        current={e.get("id"):e.get("crop") for e in after.get("recordings",())}
        if any(e.get("id") in current and current[e.get("id")]!=e.get("crop")
               for e in before.get("recordings",())):
            return True
    return False


def first_conflict(before,after):
    """Check moved-from and moved-to lanes, including ripple and cross-track edits."""
    for key in before.get("locks",()):
        if key=="screen":
            if _primary_changed(before,after):
                return key
            continue
        if key=="subtitle" and before.get("caption_style",{})!=after.get("caption_style",{}):
            return key
        if key=="marker":  # Read older Windows sessions without introducing a new row.
            if before.get("markers")!=after.get("markers"):
                return key
            continue
        for field in ("effects",*AUXILIARY):
            a,b=before.get(field,()),after.get(field,())
            if a==b:
                continue
            def entries(items):
                return [item for item in items if key in (track(item),lock_key(item))]
            if entries(a)!=entries(b):
                return key
    return None

