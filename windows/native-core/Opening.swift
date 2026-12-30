// Small host for the original SharedFrameRenderer.renderOpening extension.
// CIImage is represented as an immutable operation graph. Windows executes
// the raster nodes only. All choreography is supplied by OpeningRenderer.swift.
import Foundation
import RecorderCore

enum SharedFrameRenderer {
    static func fastGaussianBlur(_ source: CIImage, radius: CGFloat, extent: CGRect) -> CIImage {
        CIImage(op: .blur, inputs: [source], extent: extent, parameters: [radius])
    }
}

struct CIColor {
    let red, green, blue, alpha: CGFloat
    init(red: CGFloat, green: CGFloat, blue: CGFloat, alpha: CGFloat = 1) {
        self.red=red; self.green=green; self.blue=blue; self.alpha=alpha
    }
    static let white = CIColor(red: 1, green: 1, blue: 1)
    static let black = CIColor(red: 0, green: 0, blue: 0)
}

struct CGAffineTransform {
    let a,b,c,d,tx,ty: CGFloat
}

let kCIInputBrightnessKey = "brightness"
let kCIInputSaturationKey = "saturation"
let kCIInputMaskImageKey = "mask"
let kCIInputBackgroundImageKey = "base"

enum CIFilter {
    final class Radial {
        var color0 = CIColor.white
        var color1 = CIColor.black
        var center = CGPoint.zero
        var radius0: Float = 0
        var radius1: Float = 1
        var outputImage: CIImage? {
            CIImage(op: .gradient, inputs: [], extent: .zero,
                    parameters: [center.x,center.y,CGFloat(radius0),CGFloat(radius1)])
        }
    }
    static func radialGradient() -> Radial { Radial() }
}

final class CIImage {
    enum Operation: Int {
        case source, transform, gradient, blur, adjust, blend, solid, over, title
        case linear, corner, sourceOut, glyph, caption
        case tile, radial, cloud, camera, circular
    }
    let op: Operation
    let inputs: [CIImage]
    let extent: CGRect
    let parameters: [CGFloat]

    init(op: Operation, inputs: [CIImage], extent: CGRect, parameters: [CGFloat]=[]) {
        self.op=op; self.inputs=inputs; self.extent=extent; self.parameters=parameters
    }

    convenience init(color: CIColor) {
        self.init(op: .solid, inputs: [], extent: .zero, parameters: [color.red,color.green,color.blue,color.alpha])
    }

    func cropped(to box: CGRect) -> CIImage {
        CIImage(op: op, inputs: inputs, extent: box, parameters: op == .over ? [1]:parameters)
    }

    func clampedToExtent() -> CIImage { self }

    func transformed(by t: CGAffineTransform) -> CIImage {
        // clampedToExtent camera sources keep infinite sampling support.
        // Compose the source-to-aperture transform before decoding a pixel.
        if op == .camera {
            let m=parameters
            let v=[m[0]*t.a,m[1]*t.d,m[2]*t.a+t.tx,m[3]*t.d+t.ty]
            return CIImage(op:op,inputs:inputs,extent:extent,parameters:v)
        }
        let bounds = CGRect(x: t.a*extent.minX + t.tx,y: t.d*extent.minY+t.ty,
                            width: extent.width*t.a,height: extent.height*t.d)
        return CIImage(op: .transform, inputs: [self], extent: bounds, parameters: [t.a,t.b,t.c,t.d,t.tx,t.ty])
    }

    func applyingFilter(_ filter: String, parameters p: [String:Any]) -> CIImage {
        if filter=="CIAffineTile",op == .tile,parameters.count>=4,
           let t=p["inputTransform"] as? CGAffineTransform {
            var shift=parameters
            shift[2]=t.tx
            shift[3]=t.ty
            return CIImage(op:.tile,inputs:[],extent:extent,parameters:shift)
        }
        if filter == "CISourceOutCompositing", let base=p[kCIInputBackgroundImageKey] as? CIImage {
            return CIImage(op:.sourceOut,inputs:[self,base],extent:extent)
        }
        if filter == "CIBlendWithMask",
           let mask=p[kCIInputMaskImageKey] as? CIImage, let base=p[kCIInputBackgroundImageKey] as? CIImage {
            return CIImage(op: .blend, inputs: [self,base,mask], extent: extent)
        }
        func number(_ key: String, _ fallback: CGFloat) -> CGFloat {
            if let n=p[key] as? CGFloat { return n }
            if let n=p[key] as? Double { return CGFloat(n) }
            return fallback
        }
        return CIImage(op: .adjust, inputs: [self], extent: extent,
                       parameters: [number(kCIInputBrightnessKey,0),number(kCIInputSaturationKey,1)])
    }

    func composited(over base: CIImage) -> CIImage {
        CIImage(op: .over, inputs: [self,base], extent: base.extent)
    }

    // A fixed interface for immutable Core Image graph nodes. The first
    // four columns contain the operation and dependency indices, followed
    // by crop bounds, then the parameters of the corresponding operation.
    func write(to out: UnsafeMutablePointer<Double>, capacity: Int, stride: Int = 16) -> Int {
        var indices=[ObjectIdentifier:Int]()
        func visit(_ node: CIImage) -> Int {
            let key=ObjectIdentifier(node)
            if let existing=indices[key] { return existing }
            let children=node.inputs.map(visit)
            let row=indices.count
            if (row+1)*stride>capacity || children.contains(-1) || node.parameters.count>stride-8 { return -1 }
            indices[key]=row
            let buffer=out+row*stride
            buffer[0]=Double(node.op.rawValue)
            for j in 0..<3 { buffer[1+j]=j<children.count ? Double(children[j]) : -1 }
            buffer[4]=node.extent.minX
            buffer[5]=node.extent.minY
            buffer[6]=node.extent.width
            buffer[7]=node.extent.height
            for (j,p) in node.parameters.enumerated() { buffer[8+j]=Double(p) }
            return row
        }
        return visit(self)+1
    }
}

@_cdecl("dogsc_opening")
public func buildOpening(_ preset: Int32, _ info: UnsafePointer<Double>?,
                         _ title: UnsafePointer<CChar>?, _ out: UnsafeMutablePointer<Double>?, _ capacity: Int) -> Int {
    guard let info, let out, capacity >= 16,
          OpeningSequencePreset.gallery.indices.contains(Int(preset)),
          info[0]>0, info[1]>0, info[2].isFinite, info[3].isFinite else { return 0 }
    let sequence=OpeningSequence(isEnabled: true, preset: OpeningSequencePreset.gallery[Int(preset)],
                                 headline:title.flatMap { String(validatingCString:$0) },duration:info[3])
    let size=CGSize(width:info[0],height:info[1])
    let box=CGRect(origin:.zero,size:size)
    guard let opening=FrameOpening(sequence: sequence,time: info[2],focus: .init(x:info[4],y:info[5])) else { return 0 }
    let glyphs=CGRect(x: info[6],y:info[7],width:info[8],height:info[9])
    return OpeningType.bounds.withValue(glyphs) {
        let source=CIImage(op:.source,inputs:[],extent:box)
        let result=SharedFrameRenderer.renderOpening(source,opening,extent:box)
        return result.write(to:out,capacity:capacity)
    }
}
