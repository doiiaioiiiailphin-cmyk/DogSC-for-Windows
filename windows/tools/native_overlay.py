"""Pin DogSC v0.4.3 drag constraints and selection reveal to the actual editor source."""
from hashlib import sha256

from native_motion import ROOT, read


def render_overlay(obj):
    def original(name, pin):
        src = read("Timeline/EditorTimeline"+name)
        if sha256(src.encode()).hexdigest() != pin:
            raise ValueError("Review upstream timeline changes before rebuilding "+name)
        lines = src.splitlines()
        return lambda first,last:"\n".join(lines[first-1:last])

    tracks = original("OverlayTracks", "2ccd1448631a0a56d906d65bffe18e51f3315772ceac10bc702b60d3e0c8c543")
    interaction = original("Interaction", "a594649480146af359ca5b965d8a4b1e267d20b84721764c50c78b98d12b5931")
    body = (ROOT/"native-core"/"OverlayTiming.swift.in").read_text("utf8")
    for key,source in {
        "ADJUST":tracks(4,45),
        "CONSTRAINTS":tracks(2021,2147),
        "KIND":interaction(777,784)+"\n}",
        "BOUNDS":interaction(871,883),
        "REVEAL":interaction(1008,1067),
    }.items():
        body = body.replace("@"+key+"@",source)
    output = obj/"OverlayTiming.swift"
    output.write_text(body,encoding="utf8",newline="\n")
    return output

