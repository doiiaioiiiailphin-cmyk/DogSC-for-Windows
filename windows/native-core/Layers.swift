// Window-independent adapters to RecorderCore. The image names are positional
// keys in an immutable snapshot; no filenames or artwork need cross the ABI.
import Foundation
import RecorderCore

struct ImageParameters: Decodable {
    let id: UUID
    let timing: OverlayTiming
    let position: NormalizedPoint
    let width: Double
    let animation: StickerAnimationPreset
    let curve: ElementMotionCurve
    let exit: StickerAnimationPreset?
    let enterDuration: Double
    let exitDuration: Double
    let blur: Double
    let blurCamera: Bool
    let hideScreen: Bool
    let hideCamera: Bool
    let layer: Int

    func makeClip(index: Int) -> StickerClip {
        StickerClip(id: id, timing: timing, relativePath: String(index), position: position,
                    width: width, animation: animation, animationCurve: curve, exitAnimation: exit,
                    enterDuration: enterDuration, exitDuration: exitDuration, backdropBlur: blur,
                    backdropBlurIncludesCamera: blurCamera, hidesScreen: hideScreen,
                    hidesCamera: hideCamera, layerIndex: layer)
    }
}

struct LayerParameters: Decodable {
    let images: [ImageParameters]
    let masks: [MosaicClip]
    let suppressInitial: Bool
}

final class LayerScene {
    let project: RecorderProject
    let stickers: StickerTransitionTrack
    let count: Int

    init(_ input: LayerParameters) {
        var images = input.images.enumerated().map { $1.makeClip(index: $0) }
        // When the opening owns the first entrance, keep the original duration
        // budget and automatic exit. The opening itself is composited separately.
        if input.suppressInitial {
            let authored = StickerTransitionTrack(images)
            for i in images.indices where images[i].timing.startTime <= 0.0001 {
                if authored.hasJoinedEntry(images[i].id) { continue }
                let leave = images[i].exitAnimation ?? images[i].animation.automaticExit
                images[i].exitAnimation = leave
                images[i].animation = .none
            }
        }
        stickers = StickerTransitionTrack(images)
        project = RecorderProject(timeline: ProjectTimeline(mosaicClips: input.masks))
        count = images.count
    }

    func write(time: Double, output: UnsafeMutablePointer<Double>, size: Int) -> Int32 {
        // Request normalized composition coordinates. Motion, visibility, joins,
        // backdrop handoffs and mask progress all come from the original evaluator.
        let frame = FrameSceneEvaluator.scene(project: project, time: time,
                canvasSize: CompositionSize(width: 1920, height: 1080),
                sourceAspectRatio: 16.0 / 9.0, stickerTrack: stickers)
        return write(frame: frame, time: time, output: output, size: size)
    }

    // Composite callers can supply their complete scene. The evaluator must
    // receive this instance's sticker track and masks, in authored order.
    func write(frame: FrameScene, time: Double, output: UnsafeMutablePointer<Double>, size: Int) -> Int32 {
        let masks = project.timeline.mosaicClips
        guard size >= 4 + count * 5 + masks.count * 8 else { return 0 }
        let background = frame.stickerBackdrop
        output[0] = background.screenSuppression
        output[1] = background.cameraSuppression
        output[2] = background.screenBlur
        output[3] = background.cameraBlur
        for i in 0..<count { output[4 + i * 5] = 0 }
        for image in frame.stickers {
            guard let i = Int(image.relativePath), i >= 0, i < count else { return 0 }
            let row = output + 4 + i * 5
            row[0] = 1
            row[1] = image.transitionProgress
            row[2] = image.offset.x
            row[3] = image.offset.y
            row[4] = image.scale
        }
        var current = frame.screen.mosaics.makeIterator()
        for (i, mask) in masks.enumerated() {
            let row = output + 4 + count * 5 + i * 8
            row[0] = -1
            guard mask.timing.contains(time) else { continue }
            guard let scene = current.next() else { return 0 }
            row[0] = scene.transitionProgress
            row[1] = scene.sourceRect.x + scene.sourceRect.width / 2
            row[2] = scene.sourceRect.y + scene.sourceRect.height / 2
            row[3] = scene.sourceRect.width
            row[4] = scene.sourceRect.height
            row[5] = scene.cornerRadius
            row[6] = scene.intensity
            row[7] = scene.spotlightDimming
        }
        return 1
    }
}

@_cdecl("dogsc_layers_create")
public func createLayers(_ data: UnsafePointer<UInt8>?, _ size: Int) -> UnsafeMutableRawPointer? {
    guard let data, size > 0, let params = try? JSONDecoder().decode(
        LayerParameters.self, from: Data(bytes: data, count: size)
    ) else { return nil }
    return Unmanaged.passRetained(LayerScene(params)).toOpaque()
}

@_cdecl("dogsc_layers_evaluate")
public func evaluateLayers(_ ptr: UnsafeMutableRawPointer?, _ time: Double,
        _ output: UnsafeMutablePointer<Double>?, _ size: Int) -> Int32 {
    guard let ptr, let output, time.isFinite else { return 0 }
    let scene = Unmanaged<LayerScene>.fromOpaque(ptr).takeUnretainedValue()
    return scene.write(time: max(0, time), output: output, size: size)
}

@_cdecl("dogsc_layers_free")
public func releaseLayers(_ ptr: UnsafeMutableRawPointer?) {
    if let ptr { Unmanaged<LayerScene>.fromOpaque(ptr).release() }
}

// EditorCanvasPreviewLayout uses this only for a paused playhead. Never
// suppress the second half of an existing handoff or change the export.
@_cdecl("dogsc_layers_initial")
public func initialLayers(_ ptr: UnsafeMutableRawPointer?, _ time: Double, _ duration: Double,
                          _ output: UnsafeMutablePointer<Int>?, _ capacity: Int) -> Int {
    guard let ptr, let output, time.isFinite, duration.isFinite, duration > 0 else { return -1 }
    let scene = Unmanaged<LayerScene>.fromOpaque(ptr).takeUnretainedValue()
    let indices = scene.stickers.initialFrameIndices(at: time, frameDuration: duration)
    guard indices.count <= capacity else { return -1 }
    for (i, source) in indices.enumerated() { output[i] = source }
    return indices.count
}

// ProjectTimeline.visualLayer uses the same [layer, timing] domain for
// StickerClip, AnimationClip and VideoClip. No media references are required.
@_cdecl("dogsc_visual_layer")
public func visualLayer(_ spans: UnsafePointer<Double>?, _ count: Int,
                        _ start: Double, _ duration: Double) -> Int {
    guard let spans, count > 0 else { return 0 }
    var clips = [StickerClip]()
    clips.reserveCapacity(count)
    for index in 0..<count {
        let timing = spans + 3 * index
        guard timing[0].isFinite, timing[1].isFinite, timing[2].isFinite,
              timing[2] >= 0, timing[2] < Double(Int32.max) else { continue }
        clips.append(StickerClip(timing: .init(startTime: timing[0], duration: timing[1]),
                                 relativePath: "", layerIndex: Int(timing[2])))
    }
    return ProjectTimeline(stickerClips: clips).visualLayer(for: .init(startTime: start, duration: duration))
}
