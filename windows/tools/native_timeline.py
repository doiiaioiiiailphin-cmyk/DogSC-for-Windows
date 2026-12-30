"""Compile geometry and drag rules directly from the unmodified DogSC sources."""
from native_motion import ROOT, function, read


def render_timeline(obj):
    marks = read("Timeline/EditorTimelineMotionMarks")
    interactions = read("Timeline/EditorTimelineInteraction")
    transport = read("Timeline/EditorTimelineZoomTransport")
    motion = read("Timeline/EditorTimelineMotionEditing")
    view = read("Timeline/EditorTimelineView")
    reducer = read("Shell/ProjectReducer")
    split = function(motion,"func splitMotionClip(")
    zoom = function(transport,"func splitZoomAnimation(")
    screen = split.index("        case .screen:")
    camera = split.index("        case .camera:")
    pieces = {
        "DIAGRAM":marks[marks.index("struct TimelineZoomProfile:"):marks.index("struct TimelineZoomMark:")],
        "ORDER":read("Timeline/EditorTimelineAuthoredOrder"),
        "TIMING":view[view.index("enum EditorMotionTimelinePresentation {"):view.index("enum EditorTimelineScrollWheelIntent:")],
        "TYPES":interactions[interactions.index("enum EditorMotionTimelineTrack:"):interactions.index("enum EditorOverlayTimelineKind:")],
        "ZOOM":function(transport,"func previewZoomAnimation("),
        "LINKED":motion[motion.index("        var partnerOrigins: [EditorMotionPartnerOrigin]"):
                        motion.index("        motionGestureOrigin = EditorMotionTimelineGestureOrigin(")],
        "MOTION":"\n".join(function(motion,"func "+name+"(") for name in (
            "persistedMotionClip","motionBounds","updateMotionTimingDraft","syncLinkedMotionPartners")),
        "RETIME":function(motion,"mutating func retimeScreenMotion("),
        "REMOVE":function(reducer,"mutating func removeZoomClips(")+"\n"+function(reducer,"mutating func removeMotionClips("),
        "SPLIT_TIMING":function(motion,"static func splitMotionTiming("),
        "SPLIT_ZOOM":zoom[zoom.index("        guard let index"):zoom.index("        do {")],
        "SPLIT_SCREEN":split[screen:split.index("            do {",screen)],
        "SPLIT_CAMERA":split[camera:split.index("            do {",camera)],
    }
    body = (ROOT/"native-core"/"Timeline.swift.in").read_text(encoding="utf8")
    for name,piece in pieces.items():
        marker = "@TIMELINE_"+name+"@"
        if marker not in body or not piece.strip():
            raise ValueError("Missing native timeline excerpt "+name)
        body = body.replace(marker,piece)
    out = obj/"Timeline.swift"
    out.write_text(body,encoding="utf8",newline="\n")
    return out

