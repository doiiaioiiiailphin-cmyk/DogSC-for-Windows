"""Compile v0.4.3's clipboard snapshot and placement code without its AppKit I/O."""
from hashlib import sha256

from native_motion import ROOT, function, read


def render_placement(obj):
    src = read("Shell/EditorEffectTransfer")
    if sha256(src.encode()).hexdigest() != "8eec3e5f2448913850397a859a1521977c54d47e0c9bd74b3073f1f000dac676":
        raise ValueError("Review placement excerpts against the active DogSC version")
    sheet = read("Timeline/EditorAttributePasteSheet")
    if sha256(sheet.encode()).hexdigest() != "adfe0c19d725885075bf3b0119683ad478203775d47049787ba3636c1c1cdd82":
        raise ValueError("Review attribute groups against the active DogSC version")

    # Ranges in the immutable Swift source. Only the SwiftUI store, system
    # pasteboard, external file imports and async transaction are hosted by Qt.
    lines = src.splitlines()

    def excerpt(a, b):
        return "\n".join(lines[a - 1:b])

    snap = excerpt(216, 290).replace("let timeline = store.project.timeline", "let timeline = self.timeline")
    snap = snap.replace("store.recordingDurations()", "sourceDurations")
    snap = snap.replace("context.projectAssetURL(for: clip.relativePath)", "nil")
    snap += "\n        var snapshot = EditorCopiedSelection(items: items)\n"
    snap += excerpt(293, 301).replace("store.project.", "project.").replace(
        "if count == 1, case let .primary", "if let project, count == 1, case let .primary")
    # The host checks package identity before sending a project-backed canvas.
    attributes = excerpt(365, 375) + "\n" + excerpt(383, 440)
    attributes = attributes.replace("store.recordingDurations()", "sourceDurations").replace("store.project", "project")
    place = "\n".join((excerpt(644, 654), excerpt(656, 659), excerpt(664, 681), excerpt(684, 698),
                       excerpt(700, 703),
                       "                let selection = try appendTimedClip(item, at: time, to: &timeline, newGroups: newGroups)",
                       excerpt(706, 707), excerpt(709, 716)))
    place = place.replace("store.project.motion.defaultZoomTransitionDuration", "transition")
    append = excerpt(757, 791) + "\n" + excerpt(800, 828)
    append = append.replace("context.media.camera != nil || store.project.sources.contains(where: { $0.media.camera != nil })",
                            "hasCamera")
    pieces = {
        "PRIMARY": "private " + excerpt(6, 55),
        "GROUPS": "private " + sheet[sheet.index("enum ClipAttributeGroup:"):sheet.index("struct AttributePasteRequest:")],
        "PAYLOAD": excerpt(57, 111),
        "COPIED": excerpt(120, 127) + "\n" + excerpt(130, 141),
        "ERROR": "private " + excerpt(143, 158),
        "SNAPSHOT": snap,
        "ATTRIBUTES": attributes,
        "APPLY": excerpt(445, 605),
        "PRESERVE": excerpt(879, 888),
        "MODE": excerpt(624, 634),
        "PLACE": place,
        "APPEND": append,
        "SNAP": function(src, "private func insertionTime("),
        "FINISH": excerpt(892, 951),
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

