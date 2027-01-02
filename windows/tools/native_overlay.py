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

    tracks = original("OverlayTracks", "32f2d000be14501a3751c4f07ef568f66f4f71a0286fc7fdc99a803ce57227a7")
    interaction = original("Interaction", "58b45e8b522b37d6152e071144dcccf569011459de1c313729faedfd00b3b695")
    body = (ROOT/"native-core"/"OverlayTiming.swift.in").read_text("utf8")
    for key,source in {
        "ADJUST":tracks(4,45),
        "CONSTRAINTS":tracks(2030,2156),
        "KIND":interaction(780,787)+"\n}",
        "BOUNDS":interaction(876,899),
        "REVEAL":interaction(1024,1083),
    }.items():
        body = body.replace("@"+key+"@",source)
    output = obj/"OverlayTiming.swift"
    output.write_text(body,encoding="utf8",newline="\n")
    return output

