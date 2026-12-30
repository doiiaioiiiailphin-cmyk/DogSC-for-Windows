// C ABI for Windows playback and encoding. All trajectories, timings and geometry
// are evaluated in the upstream RecorderCore module linked into this library.
import Foundation
import RecorderCore

final class PointerModel {
    let track: PointerTrack
    let symbols: [CursorAssetID?]
    let indices: [CursorAssetID:Int]

    init() {
        symbols = []
        indices = [:]
        track = OriginalCursorPreview.track
    }

    init(_ samples: UnsafePointer<Double>, _ count: Int, _ symbols: [String]) {
        let assets = symbols.map { $0.isEmpty ? nil : CursorAssetID(rawValue:$0) }
        self.symbols = assets
        var table = [CursorAssetID:Int]()
        for (i, value) in assets.enumerated() {
            if let value { table[value] = i }
        }
        indices = table
        var events = [PointerEventRecord]()
        events.reserveCapacity(count)
        for i in 0..<count {
            let p = samples + i * 6
            if !p[0].isFinite || !p[1].isFinite || !p[2].isFinite { continue }
            let k = p[4] >= 0 && p[4] < Double(assets.count) ? assets[Int(p[4])] : nil
            events.append(PointerEventRecord(time:p[0], location:.init(x:p[1], y:p[2]),
                         kind:p[3] == 1 ? .leftClick : (p[3] == 2 ? .rightClick : .move),
                         cursorAssetID:k, isDragging:p[5] == 1 ? true : nil))
        }
        track = PointerTrack(events)
    }
}

@_cdecl("dogsc_core_version")
public func coreVersion() -> Int32 { 40301 }

@_cdecl("dogsc_pointer_demo")
public func demoPointer() -> UnsafeMutableRawPointer {
    Unmanaged.passRetained(PointerModel()).toOpaque()
}

@_cdecl("dogsc_pointer_create")
public func makePointer(_ data: UnsafePointer<Double>?, _ count: Int,
                        _ ids: UnsafePointer<UInt8>?, _ bytes: Int) -> UnsafeMutableRawPointer? {
    guard let data, let ids, count > 0, bytes > 0,
          let names = try? JSONDecoder().decode([String].self,from:Data(bytes:ids,count:bytes)) else { return nil }
    return Unmanaged.passRetained(PointerModel(data,count,names)).toOpaque()
}

@_cdecl("dogsc_pointer_free")
public func freePointer(_ raw: UnsafeMutableRawPointer?) {
    if let raw { Unmanaged<PointerModel>.fromOpaque(raw).release() }
}

private let moves: [CursorMotionStyle] = [.smooth,.glide,.medium,.rapid,.none]
private let clicks: [CursorClickEffectStyle] = [.ripple,.glow,.pulse,.burst,.none]

@_cdecl("dogsc_pointer_evaluate")
public func evaluate(_ raw: UnsafeMutableRawPointer?, _ time: Double, _ mode: Int32,
                     _ click: Int32, _ style: UnsafePointer<Double>?, _ result: UnsafeMutablePointer<Double>?) -> Int32 {
    guard let raw, let style, let result, time.isFinite, moves.indices.contains(Int(mode)),
          clicks.indices.contains(Int(click)) else { return -1 }
    let model = Unmanaged<PointerModel>.fromOpaque(raw).takeUnretainedValue()
    let m = MotionStyle(cursor:moves[Int(mode)], cursorSpringMass:style[0],
                        cursorSpringStiffness:style[1],cursorSpringDamping:style[2])
    let c = CursorStyle(hideWhenIdle:style[3] > 0, idleDelay:style[3], clickEffectStyle:clicks[Int(click)],
                        motionTiltStrength:style[4],pressesOnClick:style[5] != 0)
    let v = model.track.evaluation(at:time, motion:m, style:c)
    guard let p = v.position else { return 0 }
    result[0] = p.x
    result[1] = p.y
    guard let frame = v.cursor else { return 1 }
    result[2] = frame.pressScale
    result[3] = frame.rotationRadians
    result[4] = frame.clickPhase?.progress ?? -1
    result[5] = frame.velocity.x
    result[6] = frame.velocity.y
    result[7] = Double(frame.recordedCursorAssetID.flatMap { model.indices[$0] } ?? -1)
    result[8] = frame.location.x
    result[9] = frame.location.y
    return 2
}

@_cdecl("dogsc_pointer_layout")
public func layout(_ shortEdge: Double, _ scale: Double, _ metrics: UnsafePointer<Double>?,
                   _ out: UnsafeMutablePointer<Double>?) -> Int32 {
    guard let metrics, let out else { return 0 }
    let m = CursorAssetMetrics(hotspot:.init(x:metrics[0],y:metrics[1]),
                  intrinsicSize:.init(width:metrics[2],height:metrics[3]),
                  clickColor:.init(rgb24:0),scaleReferenceHeight:metrics[4])
    guard let r = CursorRenderGeometry.layout(pointer:.init(x:0,y:0),canvasShortEdge:shortEdge,
                                             styleSize:scale,metrics:m) else { return 0 }
    out[0] = r.origin.x
    out[1] = r.origin.y
    out[2] = r.size.width
    out[3] = r.size.height
    out[4] = r.clickEffectHeight
    return 1
}

@_cdecl("dogsc_click_geometry")
public func feedback(_ index: Int32, _ progress: Double, _ height: Double, _ opacity: Double,
                     _ scale: Double, _ o: UnsafeMutablePointer<Double>?) -> Int32 {
    guard let o, clicks.indices.contains(Int(index)),
          let g = CursorRenderGeometry.clickGeometry(style:clicks[Int(index)],progress:progress,
                      baseHeight:height,opacityMultiplier:opacity,scaleMultiplier:scale) else { return 0 }
    o[0] = g.primaryDiameter
    o[1] = g.primaryLineWidth
    o[2] = g.primaryOpacity
    o[3] = g.primaryIsFilled ? 1 : 0
    o[4] = g.primaryGlowRadius
    o[5] = g.secondaryDiameter
    o[6] = g.secondaryLineWidth
    o[7] = g.secondaryOpacity
    o[8] = g.secondaryIsFilled ? 1 : 0
    o[9] = g.secondaryGlowRadius
    o[10] = g.accentOffset
    o[11] = g.accentSize
    o[12] = g.accentOpacity
    return 1
}
