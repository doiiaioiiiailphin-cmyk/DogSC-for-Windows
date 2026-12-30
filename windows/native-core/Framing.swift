// Minimal CoreGraphics path receiver for the upstream FramingGuides routines.
// Each request writes five doubles per element: kind, control x/y, terminal x/y.
// Geometry requests have no ownership or object pointer requirements.
import Foundation
import RecorderCore

// One per live recording. The recorder UI thread owns the handle exclusively.
private final class WriterHealth {
    var monitor = RecordingQualityWarningMonitor()
}

@_cdecl("dogsc_health_new")
public func dogscHealthNew() -> UnsafeMutableRawPointer {
    Unmanaged.passRetained(WriterHealth()).toOpaque()
}

@_cdecl("dogsc_health_release")
public func dogscHealthRelease(_ handle: UnsafeMutableRawPointer?) {
    if let handle { Unmanaged<WriterHealth>.fromOpaque(handle).release() }
}

@_cdecl("dogsc_health_sample")
public func dogscHealthSample(_ handle: UnsafeMutableRawPointer?, _ fps: Int32,
    _ elapsed: Double, _ written: Int64, _ dropped: Int64, _ paused: Int32,
    _ english: Int32, _ dst: UnsafeMutablePointer<UInt8>?, _ capacity: Int32) -> Int32 {
    guard let handle, let dst, capacity > 0, elapsed.isFinite, elapsed >= 0,
          written >= 0, written <= Int32.max, dropped >= 0, dropped <= Int32.max,
          let rate = OutputFrameRate(rawValue: Int(fps)) else { return -1 }
    let frame = FrameRateMeasurement(target: rate, deliveredFrames: Int(written),
        writerDroppedFrames: Int(dropped), elapsed: elapsed)
    let live = Unmanaged<WriterHealth>.fromOpaque(handle).takeUnretainedValue()
    return recordingQualityEnglish.withValue(english != 0) {
        live.monitor.consume(measurement: frame, isPaused: paused != 0)
        guard let notice = live.monitor.warning else { return 0 }
        let bytes = [notice.title, notice.recentDroppedFramesText, notice.recentWriteHealthText,
                     notice.droppedFramesText, notice.helpText].joined(separator: "\n").utf8
        guard bytes.count <= capacity else { return -1 }
        for (i, value) in bytes.enumerated() { dst[i] = value }
        return Int32(bytes.count)
    }
}

final class CGMutablePath {
    private(set) var values = [Double]()
    func move(to point: CGPoint) {
        values.append(contentsOf: [0, 0, 0, Double(point.x), Double(point.y)])
    }
    func addLine(to point: CGPoint) {
        values.append(contentsOf: [1, 0, 0, Double(point.x), Double(point.y)])
    }
    func addQuadCurve(to point: CGPoint, control: CGPoint) {
        values.append(contentsOf: [2, Double(control.x), Double(control.y), Double(point.x), Double(point.y)])
    }
    func addPath(_ path: CGPath) { values += path.values }
}

typealias CGPath = CGMutablePath

@_cdecl("dogsc_framing")
public func dogscFraming(_ op: Int32, _ row: UnsafePointer<Double>?, _ length: Int32,
                         _ out: UnsafeMutablePointer<Double>?, _ capacity: Int32) -> Int32 {
    guard let row, let out, length >= 4, length <= 16, capacity >= 4 else { return -1 }
    for i in 0..<Int(length) {
        guard row[i].isFinite && abs(row[i]) < 1_000_000_000 else { return -1 }
    }
    func rect(_ i: Int) -> CGRect {
        CGRect(x: row[i], y: row[i+1], width: row[i+2], height: row[i+3])
    }
    func write(_ box: CGRect) -> Int32 {
        out[0] = Double(box.minX)
        out[1] = Double(box.minY)
        out[2] = Double(box.width)
        out[3] = Double(box.height)
        return 4
    }
    func writePath(_ path: CGPath) -> Int32 {
        let entries = path.values.count
        guard entries <= capacity else { return -1 }
        for (index,value) in path.values.enumerated() { out[index] = value }
        return Int32(entries)
    }
    let box = rect(0)
    let source = OriginalPickerGeometry(bounds: box)
    let grid = CaptureRegionGrid(bounds: box, scale: 1)
    switch op {
    case 0:
        return writePath(FramingGuides.thirds(in: box))
    case 1 where length >= 5:
        return writePath(FramingGuides.handles(in: box, scale: row[4]))
    case 2 where length >= 7:
        return writePath(FramingGuides.brackets(in: box, length: row[4], radius: row[5], closed: row[6] != 0))
    case 3 where length >= 9:
        let scale = CaptureAreaSelectionLayout.scale(in: box, preferred: min(0.85, row[8]))
        return write(CaptureAreaSelectionLayout.toolbarFrame(for: rect(4), in: box, scale: scale))
    case 4 where length >= 8:
        return write(source.window(rect(4)))
    case 5 where length >= 9:
        return write(CaptureSelectionCardPlacement.deviceFrame(count: max(0,Int(row[8])), anchor: rect(4), visible: box))
    case 6 where length >= 9 && row[8] > 0:
        let region = rect(4)
        return write(source.aspectRect(region.isEmpty ? nil : region, grid: grid, aspect: row[8]))
    case 7 where length >= 11:
        let size = CGSize(width:row[8],height:row[9])
        let fitted = grid.fitted(size,limit:box.size,aspect:row[10] > 0 ? row[10] : nil)
        let region = rect(4)
        return write(grid.centered(fitted,at:CGPoint(x:region.midX,y:region.midY)))
    case 8 where length >= 13:
        let anchor = CGPoint(x:row[4], y:row[5])
        let pointer = CGPoint(x:row[6], y:row[7])
        let direction = CGPoint(x:row[8], y:row[9])
        let original = CGSize(width:row[10], height:row[11])
        return write(grid.resized(anchor:anchor,pointer:pointer,direction:direction,
                                  original:original,aspect:row[12] > 0 ? row[12] : nil))
    case 9 where length >= 14:
        let size = CGSize(width:row[12], height:row[13])
        return write(OriginalTourGeometry.cardFrame(target: rect(4), size: size, visible: box,
                                                   side: .below, avoiding: rect(8)))
    case 10 where length >= 7:
        let live = OriginalIslandMetrics.liveSize(compact: row[4] != 0, warning: row[5] != 0,
                                                  keyboard: row[6] != 0)
        out[0] = Double(live.width)
        out[1] = Double(live.height)
        out[2] = Double(OriginalIslandMetrics.clockOffset(box.size))
        out[3] = Double(OriginalIslandMetrics.expansion(at: box.width, keyboard: row[6] != 0))
        return 4
    case 11 where length >= 8:
        return write(OriginalTourGeometry.focusRect(target: rect(4), bounds: box))
    default:
        return -1
    }
}
