// The UI, source-point transform, preview and export use RecorderCore's exact coefficients.
import RecorderCore

@_cdecl("dogsc_media_rotation")
public func dogscMediaRotation(_ turns:Int32, _ degrees:Double, _ aspect:Double,
                               _ out:UnsafeMutablePointer<Double>) {
    let rotation = MediaRotation(quarterTurns:Int(turns), adjustment:degrees)
    let transform = MediaRotation.Transform(rotation:rotation, sourceAspect:aspect)
    out[0] = Double(rotation.quarterTurns)
    out[1] = rotation.adjustment
    out[2] = transform.sourceAspect
    out[3] = transform.swapsAxes ? 1 : 0
    out[4] = transform.cosine
    out[5] = transform.sine
}
