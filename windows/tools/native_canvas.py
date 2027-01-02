"""Compile native CanvasPreview geometry and gesture math from the pinned editor."""
from native_motion import ROOT, read, function


def between(source, start, end):
    offset = source.index(start)
    return source[offset:source.index(end, offset)]


def declaration(source, signature):
    return between(source, signature, "\n}")+"\n}"


def render_canvas(obj):
    preview = read("Canvas/EditorCanvasPreview")
    transforms = read("Canvas/EditorScreenTransform")
    interaction = read("Canvas/EditorCanvasInteractionSupport")
    drag = read("Canvas/EditorCanvasPreview+Manipulation")
    overlay = read("Canvas/EditorCanvasOverlayInteraction")
    alignment = read("Canvas/CanvasOverlayAlignment")
    move_camera=between(drag[drag.index("guard let origin = cameraDragOrigin,"):],
                        "let base = Double(min(size.width, size.height))", "canvasSnapGuideX =")
    move_camera=move_camera.replace("interactionSceneProject.camera","cameraStyle").replace(
        "Double(previewRenderScale(for: size))","styleScale")
    camera_resize=between(drag[drag.index("guard let origin = cameraSizeOrigin,"):],
                          "let delta = Double(", "editorStore.updateCanvasScale(")
    video=overlay[overlay.index("func videoResizeGesture("):]
    animation=overlay[overlay.index("func animationResizeGesture("):]
    mosaic = between(overlay, "guard let projection = CanvasMosaicProjection(screen),\n                      let delta =", "\n            }\n}\n            .onEnded")
    mosaic = mosaic.replace("else { return }", "else { return 0 }")
    mosaic = mosaic.replace("if let corner = mosaicResizeCorner,\n                   let origin = mosaicResizeOrigin {", "if let corner = mosaicResizeCorner {")
    mosaic = mosaic.replace("} else if let origin = mosaicDragOrigin {", "} else {")
    mosaic = mosaic.replace("updateMosaicDragPreview(clipID: clip.id, snapped: snapped)", "writeRect(snapped)")
    if mosaic.count("writeRect(snapped)")!=2 or "mosaicDragOrigin" in mosaic or "mosaicResizeOrigin" in mosaic:
        raise RuntimeError("Mosaic gesture changed upstream")
    # FrameSceneEvaluator supplies all the inputs, including live automatic focus.
    # Include only the SwiftUI-free bodies and expose them in the local C ABI.
    anchor = read("Canvas/CanvasMotionAnchor")
    movement = declaration(anchor, "struct CanvasMotionAnchorDrag {")
    movement = movement[:movement.index("    let selection:")] + movement[movement.index("    let start:"):]
    anchor_type = declaration(anchor, "enum CanvasMotionAnchor {")
    anchor_type = anchor_type[:anchor_type.index("    var selection:")] + anchor_type[anchor_type.index("    var isZoom:"):]
    # The SwiftUI interaction lifetime is held by Qt. Keep the pre-drag sampling,
    # covered-zoom and inverse mapping inside the original CanvasPreview methods.
    begin = between(anchor, "    private func beginAnchorDrag", "    private func anchorGesture")
    begin = begin.replace("private func beginAnchorDrag", "func beginAnchorDrag")
    begin = begin.replace("let time = playbackController.outputTime", "let time = playhead")
    begin = begin[:begin.index("        editorStore.beginInteraction")] + begin[begin.index("        // In continuous follow"):]
    begin = begin.replace("selection: anchor.selection, interactionID: id, reference: reference,", "")
    begin = begin.replace("mediaSession.sourceID(at: time)", "media.primary.slice(atOutputTime:time)?.sourceID")
    begin = begin.replace("sourceID.flatMap { mediaSession.sourceDisplaySize(for: $0) } ?? mediaSession.primarySourceDisplaySize",
                          "CGSize(width: aspect, height: 1)")
    begin = begin.replace("mediaSession.outputDuration", "duration").replace("mediaSession.mediaPlan?.pointer", "media.pointer")
    begin = begin.replace("mediaSession.mediaPlan?.recordingMatches ?? [:]", "media.recordingMatches")
    begin = begin.replace("previewAspectRatio", "nil").replace("editorStore.comparesScreenEffects", "false")
    position = function(anchor, "func position(in screen:").replace("FrameScreenScene", "Scene")
    position = position.replace("func position(in screen:", "static func position(isZoom: Bool, in screen:")
    frame = (ROOT.parent/"dogsc/Sources/RecorderCore/FrameScene.swift").read_text("utf8")
    rotation = (ROOT.parent/"dogsc/Sources/RecorderCore/MediaRotation.swift").read_text("utf8")
    screen = between(drag,"let travel = value.translation.width * direction.width","editorStore.updateCanvasScale(")
    screen = screen.replace("scope == .screen(.base)", "isBase").replace(
        "project.timeline.insertedMedia(atOutputTime: playbackController.latestOutputTime) == nil","!isInsert")
    zoom_time = between(preview[preview.index("private func interactionPreviewTime("):],
                        "if clip.paceMode == .pullBack", "case let .cameraMotion")
    tilt_time = between(preview[preview.index("private func interactionPreviewTime("):],
                        "let settledStart: TimeInterval = clip.paceMode == .slowPush\n                ? (current >= clip.timing.", "// Overlays")
    sticker_size = between(overlay[overlay.index("func stickerResizeGesture("):],
                           "let pointer = CGPoint(", "editorStore.updateInteraction")
    form=(ROOT/"native-core"/"CanvasEditor.swift.in").read_text(encoding="utf8")
    tokens={
        "CORNER":declaration(preview,"enum OverlayResizeCorner:"),
        "TRANSFORMS":between(transforms,"struct CanvasRotationOrigin {","extension CanvasPreview"),
        "SNAP":declaration(interaction,"enum CanvasSnapMath {"),
        "ALIGNMENT":declaration(alignment, "struct CanvasOverlayAlignment {"),
        "MOTION_ANCHOR":"\n".join((anchor_type, movement, position)),
        "BEGIN_ANCHOR":begin,
        "SCALE":declaration(read("../DesignSystem/EditorSliderScale"),"enum EditorSliderScale {"),
        "ROTATION":between(rotation,"        public var outputAspect:", "\n    }"),
        "MAPPING":between(frame, "    public func contentPoint(", "    /// The cursor"),
        "PROJECTION":declaration(overlay, "struct CanvasMosaicProjection {").replace("FrameScreenScene", "Scene"),
        "MOSAIC":("\n".join(function(overlay,"func "+name+"(") for name in (
             "mosaicSelectionQuad","snappedMosaicRect","snappedMosaicResize"))).replace("FrameScreenScene","Scene").replace("MosaicClip","Mask"),
        "MOSAIC_MOVE":mosaic,
        "CAMERA_MOVE":move_camera,
        "CAMERA_SIZE":camera_resize.replace("scope.isCameraMotion","isCameraMotion"),
        "CAMERA_CLAMP":between(drag[drag.index("guard let origin = cameraSizeOrigin,"):],
                                "min(max(origin + delta",",\n                                    scope:"),
        "VIDEO_SIZE":between(video,"let start = max(hypot", "editorStore.updateInteraction"),
        "ANIMATION_SIZE":between(animation,"let startDistance = max(hypot","editorStore.updateInteraction"),
        "SUBTITLE":between(overlay[overlay.index("func subtitleSelectionTarget("):],
                           "let margin = min(max(origin.y", "let ids ="),
        "CAMERA_HIT":between(overlay,"var cameraHitLayer: Double {","\n}"),
        "CHROME":between(interaction,"enum CanvasObjectInteractionPhase:", "@MainActor"),
        "HANDLE":function(transforms,"static func rotationHandlePosition("),
        "STICKER_TYPES":declaration(preview,"struct StickerRotationHandleGeometry {")+"\n"+declaration(preview,"struct StickerResizeGestureOrigin {"),
        "STICKER_HANDLES":function(overlay,"func stickerHandlePoint(")+"\n"+function(overlay,"func stickerRotationHandleGeometry("),
        "STICKER_SIZE":sticker_size,
        "SCREEN_SIZE":screen,
        "SETTLED":function(preview,"nonisolated static func settledInteractionPreviewTime("),
        "ZOOM_TIME":zoom_time,
        "TILT_TIME":tilt_time,
    }
    for key,value in tokens.items():
        token="@"+key+"@"
        if form.count(token)!=1:raise ValueError(key)
        form=form.replace(token,value)
    path=obj/"CanvasEditor.swift"
    path.write_text(form,encoding="utf8",newline="\n")
    return path
