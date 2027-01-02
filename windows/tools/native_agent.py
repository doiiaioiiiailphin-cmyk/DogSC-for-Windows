"""Compile the original timeline feedback, projection and layer choreography."""
from pathlib import Path
from hashlib import sha256
from native_motion import ROOT

PINS = {
    "Agent/AgentTimelineWork": "f1759d8421d6dab90776c9d0890df5a339969abd75a384934667ede8fcc89760",
    "Agent/AgentBridgeServer": "fce0f59a894608be657084833498b9aa258f7b923fc1e00e1b6e5e15e9a575a5",
    "Editor/Timeline/EditorTimelineAgentFeedback": "c4d381e1f84330c44cecafb2c707aab0ddcf9b10f7670def319110aff57cc316",
    "Editor/Timeline/EditorTimelineOverlayTracks": "32f2d000be14501a3751c4f07ef568f66f4f71a0286fc7fdc99a803ce57227a7",
    "Editor/Timeline/EditorTimelineView": "d4ec012684d7202ca4f32844c80b79f3a3589b4ae3c03372893c4aa0f1751457",
    "Editor/Timeline/AgentTimelineInk": "58fe1d11b07e11de64be21dbee0ad0c3970177ae353d940318615c018ba02857",
    "Editor/Timeline/EditorTimelineOverview": "7501ce67b0bbe28a21c236ca25510b43b9621622f58f4a4345d9c7a941a4197a",
    "Editor/Timeline/EditorTimelineClipGeometry": "7b232194819ee333606264a141a49e78989717765c5c59a7ad91c888d4816999",
    "MediaEngine/CursorAssetLibrary": "a3f2b8e0fadceeaa693d3425d06d1c9d27717f460628d9c0e85d6aacd844d269",
    "DesignSystem/EditorDesignTokens": "51f3245c854396c692784d8576759f7417b82451866a29a2c1697503c26b2d73"
}


def render_agent(obj):
    def original(name):
        src=(ROOT.parent/"dogsc"/"Sources"/"DogSCApp"/(name+".swift")).read_text("utf-8")
        if sha256(src.encode("utf8")).hexdigest()!=PINS[name]:
            raise RuntimeError("Unexpected change to upstream "+name)
        rows=src.splitlines()
        return lambda i,j:"\n".join(rows[i-1:j])
    work=original("Agent/AgentTimelineWork")
    server=original("Agent/AgentBridgeServer")
    feedback=original("Editor/Timeline/EditorTimelineAgentFeedback")
    geometry=original("Editor/Timeline/EditorTimelineClipGeometry")
    viewport=original("Editor/Timeline/EditorTimelineView")
    ink=original("Editor/Timeline/AgentTimelineInk")
    overview=original("Editor/Timeline/EditorTimelineOverview")
    outline=original("MediaEngine/CursorAssetLibrary")
    metrics=original("Editor/Timeline/EditorTimelineOverlayTracks")
    colors=original("DesignSystem/EditorDesignTokens")
    # Keep the original functions intact. Only the target framework types and
    # namespace are supplied by the host. No macOS files are modified.
    source=(ROOT/"native-core"/"AgentTimeline.swift.in").read_text("utf-8")
    marker = (ROOT.parent/"dogsc/Sources/DogSCApp/Editor/Timeline/EditorTimelineRecordingMarkers.swift").read_text("utf8")
    height = marker.split("struct TimelineMarkerStrip {",1)[1].splitlines()[1]
    source += "\nprivate enum TimelineMarkerStrip {\n"+height+"\n}\n"
    for name,text in {
        "WORK":work(7,99),"CLOCK":server(272,277),"STEP":server(1974,2012),
        "OVERVIEW":work(117,159),
        "MARKS":overview(17,23),
        "JOINS":work(343,356),
        "REPORT":server(770,834),
        "ACTION":feedback(4,16),"CONTEXT":feedback(20,327),
        "CLIPS":geometry(4,65),"VIEWPORT":viewport(389,426),
        "INK":ink(7,205),"ANIMATION":ink(207,241),"POINTER":ink(245,504),
        "OUTLINE":outline(13,25),"INSET":metrics(2257,2257),"PALETTE":colors(22,23)
    }.items():
        assert source.count("@"+name+"@")==1
        source=source.replace("@"+name+"@",text)
    dst=obj/"AgentTimeline.swift"
    dst.write_text(source,encoding="utf-8",newline="\n")
    return dst
