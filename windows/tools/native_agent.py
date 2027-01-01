"""Compile the original timeline feedback, projection and layer choreography."""
from pathlib import Path
from hashlib import sha256
from native_motion import ROOT

PINS = {
    "Agent/AgentTimelineWork": "46a04bb5fda052a78fbbca76366a4a28ea5152e6a6722f27fcd468c7e29e6671",
    "Agent/AgentBridgeServer": "73aeddec92168f04ddd83ef23c18b927f557b5f2735075b6d176b4fead44e76c",
    "Editor/Timeline/EditorTimelineAgentFeedback": "b97306788cd0ed380bcdcfa648b2f421acb8c73e43f965893cec966086f82d12",
    "Editor/Timeline/EditorTimelineOverlayTracks": "2ccd1448631a0a56d906d65bffe18e51f3315772ceac10bc702b60d3e0c8c543",
    "Editor/Timeline/EditorTimelineView": "d4ec012684d7202ca4f32844c80b79f3a3589b4ae3c03372893c4aa0f1751457",
    "Editor/Timeline/AgentTimelineInk": "6d45bc1cd63a92dbd8a079336630817b3286730fe71910cd5d653733ea006764",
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
    for name,text in {
        "WORK":work(7,89),"CLOCK":server(264,269),"STEP":server(1809,1847),
        "OVERVIEW":work(107,149),
        "MARKS":overview(17,23),
        "JOINS":work(286,299),
        "REPORT":server(707,754),
        "ACTION":feedback(4,16),"CONTEXT":feedback(20,326),
        "CLIPS":geometry(4,65),"VIEWPORT":viewport(389,426),
        "INK":ink(7,205),"ANIMATION":ink(207,241),"POINTER":ink(245,501),
        "OUTLINE":outline(13,25),"INSET":metrics(2248,2248),"PALETTE":colors(22,23)
    }.items():
        assert source.count("@"+name+"@")==1
        source=source.replace("@"+name+"@",text)
    dst=obj/"AgentTimeline.swift"
    dst.write_text(source,encoding="utf-8",newline="\n")
    return dst
