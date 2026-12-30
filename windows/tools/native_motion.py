"""Build-time host for the original shot editor and live inspector previews."""
from pathlib import Path
import subprocess

ROOT=Path(__file__).resolve().parents[1]
UPSTREAM=ROOT.parent/"dogsc"/"Sources"/"DogSCApp"/"Editor"


def read(relative):
    file=UPSTREAM/(relative+".swift")
    if subprocess.check_output(["git","-C",str(file.parent),"status","--porcelain","--",file.name]):
        raise ValueError("Changed upstream editor file "+relative)
    return file.read_text(encoding="utf-8")


def function(src,signature):
    begin=src.index("    "+signature)
    return src[begin:src.index("\n    }",begin)+6]


def render_envelope(obj):
    src=read("Inspector/EditorZoomEnvelope")
    body=(ROOT/"native-core"/"Envelope.swift.in").read_text(encoding="utf-8")
    anchor=src.index("        Canvas { context, _ in")
    pieces={
        "TYPES":src[src.index("private final class EnvelopeCurveCache"):src.index("private struct EnvelopeCanvas:")],
        "FIELDS":src[src.index("    private enum Node:"):src.index("    var body: some View")],
        "MATH":src[src.index("    private func plotRect("):src.index("    private func axisLabels(")],
        "STROKES":src[src.index("            let plot = drawing.plot",anchor):src.index("\n        }\n    }",anchor)],
        "SPANS":src[src.index("        let spans:"):src.index("        return ZStack",src.index("        let spans:"))],
    }
    for k,v in pieces.items():
        body=body.replace("@ENVELOPE_"+k+"@",v)
    out=obj/"Envelope.swift"
    out.write_text(body,encoding="utf-8",newline="\n")
    return out


def screen_drafts(inspector):
    """Embed the actual callback closures of ScreenMotionTargetInspector."""
    part=inspector[inspector.index("struct ScreenMotionTargetInspector:"):inspector.index("// MARK: - Camera motion")]
    drafts=[]
    for command,key,arity in ((3,"onLeadInChanged",1),(4,"onReturnChanged",1),
                              (6,"onDurationChanged",1),(7,"onChanged",1),
                              (12,"onChanged",2),(13,"onZChanged",1),
                              (14,"onChanged",1)):
        anchors={7:'title: "目标大小"',12:"EditorTiltPad(",14:'title: "透视强度"'}
        offset=part.index(anchors[command]) if command in anchors else 0
        a=part.index("{",part.index(" "+key+": {",offset))
        balance=1
        for b in range(a+1,len(part)):
            balance+=int(part[b]=="{")-int(part[b]=="}")
            if balance==0:break
        code=part[a:b+1]
        if balance or "updateDraft {" not in code:raise ValueError(key)
        bind="applyPair" if arity==2 else "applyValue"
        drafts.append(f"        case {command}: {bind} {code}")
    return "\n".join(drafts)


def render_motion(obj):
    focus=read("Inspector/EditorZoomViews")
    tilt=read("../DesignSystem/EditorTiltPad")
    gallery=read("Library/EditorMovementShelf")
    transport=read("Timeline/EditorTimelineZoomTransport")
    inspector=read("Inspector/MotionInspectorViews")
    stage=read("Inspector/EditorInspectorArtwork")
    texture=read("Inspector/EditorLensTexturePicker")
    commands=read("Inspector/EditorInspectorCommands")
    manual=function(read("Timeline/EditorTimelineMotionEditing"),"func createManualMotionClip(")
    form=(ROOT/"native-core"/"MotionEditor.swift.in").read_text(encoding="utf-8")
    items={
        "FOCUS_DRAG":focus[focus.index("struct ZoomFocusDrag {"):focus.index("struct ZoomFocusMap: View")],
        "FOCUS_HEIGHT":next(line.strip()[len(".frame(height: "):-1] for line in focus.splitlines()
                            if ".frame(height: min(max(312" in line),
        "FOCUS_MATH":function(focus,"private func focusMapRect(")+"\n"+function(focus,"private func isCentered("),
        "TILT_PRESET":tilt[tilt.index("enum EditorScreenTiltPreset:"):tilt.index("/// Direct 3D orientation")],
        "TILT_LIMITS":tilt[tilt.index("    static let maximumX"):tilt.index("    private enum Axis:")],
        "TILT_CLAMP":function(tilt,"private func clamped("),
        "TILT_CHANGE":tilt[tilt.index("                    let x = clamped(origin.x"):tilt.index("                    EditorDragFrameCoalescer.shared.submit")],
        "TIMING":function(inspector,"static func maximumScreenDuration(")+"\n"+function(inspector,"private static func maximumDuration<Element>(")+"\n"+function(inspector,"private static func motionTimingPrecedes("),
        "SCREEN_TARGET":function(inspector,"static func screenClip("),
        "SCREEN_DRAFTS":screen_drafts(inspector),
        "MAKE_SHOT":function(transport,"func createZoom("),
        "SHOP":gallery[gallery.index("    func zoomUnderPlayhead"):gallery.index("\n}",gallery.index("    func zoomUnderPlayhead"))],
        "DEMO_CLIP":function(stage,"private var shot: ScreenMotionClip"),
        "DEMO_GRAPH":function(stage,"private func example("),
        "TEXTURE":texture[texture.index("        let rect = CGRect",texture.index("private enum TexturePreview")):
                          texture.index("        let input = CIImage",texture.index("private enum TexturePreview"))],
        "MAKE_SCREEN":function(commands,"func addScreenMotionAtPlayhead()"),
        "RANGE_SCREEN":manual[manual.index("        let style = track"):manual.index("        do {")],
        "ZOOM_BINDINGS":"\n".join(function(commands,"func "+name+"(") for name in (
            "zoomAnimationDoubleBinding","zoomAnimationFocusBinding","displayedZoomFocusBinding",
            "zoomAnimationOriginBinding","screenMotionOriginBinding","zoomAnimationTransitionDurationBinding",
            "zoomAnimationStartBinding","zoomAnimationDurationBinding")),
        "SCREEN_BINDINGS":inspector[inspector.index("    private var clip: ScreenMotionClip?"):inspector.index(
            "    var body: some View",inspector.index("    private var clip: ScreenMotionClip?"))],
    }
    for k,v in items.items():
        token="@"+k+"@"
        if token not in form:raise ValueError(k)
        form=form.replace(token,v)
    out=obj/"MotionEditor.swift"
    out.write_text(form,encoding="utf-8",newline="\n")
    return out
