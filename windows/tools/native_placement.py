"""Compile v0.4.3's clipboard snapshot and placement code without its AppKit I/O."""
from hashlib import sha256

from native_motion import ROOT, function, read


def render_placement(obj):
    src = read("Shell/EditorEffectTransfer")
    if sha256(src.encode()).hexdigest() != "9ddba706c0146a09183fea00a997978de25ec37470236a2b41fe07f9c1e611d3":
        raise ValueError("Review placement excerpts against the active DogSC version")
    sheet = read("Timeline/EditorAttributePasteSheet")
    if sha256(sheet.encode()).hexdigest() != "c49a04c11e89ccb64dedb4d32ed6e5a82bc79170715d8dbba2cb0f70e6fe90ab":
        raise ValueError("Review attribute groups against the active DogSC version")

    # Ranges in the immutable Swift source. Only the SwiftUI store, system
    # pasteboard, external file imports and async transaction are hosted by Qt.
    lines = src.splitlines()

    def excerpt(a, b):
        return "\n".join(lines[a - 1:b])

    snap = excerpt(215, 289).replace("let timeline = store.project.timeline", "let timeline = self.timeline")
    snap = snap.replace("store.recordingDurations()", "sourceDurations")
    snap = snap.replace("context.projectAssetURL(for: clip.relativePath)", "nil")
    snap += "\n        var snapshot = EditorCopiedSelection(items: items)\n"
    snap += excerpt(292, 300).replace("store.project.", "project.").replace(
        "if count == 1, case let .primary", "if let project, count == 1, case let .primary")
    # The host checks package identity before sending a project-backed canvas.
    attributes = excerpt(364, 374) + "\n" + excerpt(382, 436)
    attributes = attributes.replace("store.recordingDurations()", "sourceDurations").replace("store.project", "project")
    place = "\n".join((excerpt(639, 649), excerpt(651, 654), excerpt(659, 676), excerpt(678, 692),
                       excerpt(694, 697),
                       "                let selection = try appendTimedClip(item, at: time, to: &timeline, newGroups: newGroups)",
                       excerpt(700, 701), excerpt(703, 710)))
    place = place.replace("store.project.motion.defaultZoomTransitionDuration", "transition")
    append = excerpt(724, 758) + "\n" + excerpt(767, 795)
    append = append.replace("context.media.camera != nil || store.project.sources.contains(where: { $0.media.camera != nil })",
                            "hasCamera")
    pieces = {
        "PRIMARY": "private " + excerpt(6, 54),
        "GROUPS": "private " + sheet[sheet.index("enum ClipAttributeGroup:"):sheet.index("struct AttributePasteRequest:")],
        "PAYLOAD": excerpt(56, 110),
        "COPIED": excerpt(119, 126) + "\n" + excerpt(129, 140),
        "ERROR": "private " + excerpt(142, 157),
        "SNAPSHOT": snap,
        "ATTRIBUTES": attributes,
        "APPLY": excerpt(441, 600),
        "PRESERVE": excerpt(846, 855),
        "MODE": excerpt(619, 629),
        "PLACE": place,
        "APPEND": append,
        "SNAP": function(src, "private func insertionTime("),
        "FINISH": excerpt(859, 918),
    }
    body = (ROOT / "native-core" / "Placement.swift.in").read_text(encoding="utf8")
    for key, value in pieces.items():
        marker = "@PLACEMENT_" + key + "@"
        if body.count(marker) != 1 or not value.strip():
            raise ValueError("Incomplete placement excerpt " + key)
        body = body.replace(marker, value)
    out = obj / "Placement.swift"
    out.write_text(body, encoding="utf8", newline="\n")
    return out

