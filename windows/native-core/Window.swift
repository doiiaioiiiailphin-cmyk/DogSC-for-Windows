import Foundation
import RecorderCore

@_cdecl("dogsc_window_opacity")
public func dogscWindowOpacity(_ entering: Int32, _ fraction: Double) -> Double {
    let direction: WindowDissolve.Direction = entering == 0 ? .leave : .enter
    return Double(direction.value(at: fraction))
}

@_cdecl("dogsc_island_rect")
public func dogscIslandRect(_ initial: UnsafePointer<Double>?, _ final: UnsafePointer<Double>?,
                            _ fraction: Double, _ output: UnsafeMutablePointer<Double>?) {
    guard let initial, let final, let output, fraction.isFinite else { return }
    func read(_ row: UnsafePointer<Double>) -> CGRect {
        CGRect(x: row[0],y: row[1],width: row[2],height: row[3])
    }
    let result=RecorderIslandLayout.interpolate(from: read(initial),to: read(final),fraction: fraction)
    output[0] = result.minX
    output[1] = result.minY
    output[2] = result.width
    output[3] = result.height
}
