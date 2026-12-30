"""Host the pinned DogSC chrome renderer without editing its Swift sources.

Only the platform adapters for bitmap, CoreText, gradient and path operations
live in Windows. Keep palette selection, device geometry, ordered layers, path
commands and glyph positioning in the original Swift methods.
"""
from hashlib import sha256
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
SRC=ROOT.parent/"dogsc"/"Sources"
MEDIA=SRC/"DogSCApp"/"MediaEngine"
PINNED={
    "EditorCanvasPreview+Manipulation":"aeb361243ba3b76ca72d72d1e902d11ad6d640ac4cc037ba4d62ec8a04a0fa72",
    "SharedFrameBackgroundRenderer":"e5cfc2f9e621edadb8eeac9c7726e72380d7deaefc8a04b70aa3f9817c671435",
    "SharedFrameChromeRenderer":"18f92bb8529b8bf22be5e61dba5ee294c6b5be24c5ed9c514639ed1a826c6519",
    "SharedFrameRenderer":"000afde64b75d30781321d3e522733957233ce564845a852850c01d47215c583",
    "ContinuousCornerMask":"7ed6288a34d8b311d7e974da14f01f967b51ea8629dbd9a5753175db9765aefb",
    "FrameScene":"e52fe25077c6b3fc1530514149c25e9be34a610f8930c74776e079b4be23fac6",
}


def load(name):
    base=SRC/"RecorderCore" if name=="FrameScene" else MEDIA
    if name=="EditorCanvasPreview+Manipulation":base=SRC/"DogSCApp"/"Editor"/"Canvas"
    body=(base/(name+".swift")).read_text("utf8")
    if sha256(body.encode()).hexdigest()!=PINNED[name]:
        raise ValueError("Unexpected upstream code in "+name)
    return body


def corner_kernel(directory):
    # Only the kernel signature and single-channel return type differ.
    # All signed distance math and coverage come from the original kernel.
    import re,textwrap
    code=piece(load("ContinuousCornerMask"),"kernel vec4 continuousCornerMask","\n        }",through=True)
    code=code.replace("kernel vec4 continuousCornerMask(","inline float continuousCornerMask(vec2 dest, ")
    code=code.replace("destCoord()","dest").replace("return vec4(alpha, alpha, alpha, alpha);","return alpha;")
    code=re.sub(r"(?<![\w.])(\d+\.\d+|\d+e-\d+)\b",r"\g<1>f",code)
    (directory/"ContinuousCorner.h").write_text(textwrap.dedent(code)+"\n",encoding="utf8")


def piece(body,start,end,*,through=False):
    a=body.index(start)
    b=body.index(end,a)
    return body[a:b+len(end) if through else b]


def render_chrome(directory):
    src=load("SharedFrameChromeRenderer")
    scene=load("FrameScene")
    render=load("SharedFrameRenderer")
    # Structure, device, desktop, browser and layer composition are verbatim.
    header=piece(src,"    private struct Geometry","        let components = color.components")
    symbols=piece(header,"    private enum Glyph: String {","    }").split("case ")[1].strip().split(", ")
    fragments={
        "CAMERARECT":piece(render,"    nonisolated static func cameraSourceCropRect(","\n    }",through=True),
        "RING":piece(render,"    nonisolated static func ringMask(","\n    }",through=True),
        "RECT":piece(render,"    nonisolated static func coreImageRect(","\n    }",through=True),
        "DECORATED":piece(render,"        let projectionRect = coreImageRect(\n            from: scene.projectionRect,","        let identityProjection = isIdentityProjection(scene)"),
        "LAYER":piece(render,"    private nonisolated static func screenChromeLayer(","\n    }",through=True),
        "HELPERS":piece(render,"    nonisolated static func roundedMask(","\n    }\n\n    ",through=True).rstrip()
                  +"\n"+piece(render,"    nonisolated static func coloredLayer(","\n    }",through=True),
        "HEADER":header,
        "GLYPHS":", ".join("."+s for s in symbols),
        "DRAW":piece(src,"            let s = pixels","            guard let cgImage"),
        "TEXT":piece(src,"        let scale = size / pixels","        guard !text.isEmpty, fontSize > 0 else"),
        "COLOR":piece(src,"    private nonisolated static func ciColor(","        let gradient = CIFilter("),
        "MASK":piece(src,"    private nonisolated static func masked(","\n}",through=True),
        "KIND":piece(scene,"        let isDark = style == .windowDark","        let authoredOuterRadius"),
        "PALETTE":piece(scene,"        return .chrome(\n            FrameScreenChromeScene(","\n    }"),
    }
    camera=piece(render,"    private nonisolated static func renderCamera(","\n    }",through=True)
    fragments.update(
        NATIVE=piece(render,"            let nativeMask = roundedMask(\n                rect: finalRect.applying(canvasToNative)",
                     "            if case .chrome = scene.decoration,"),
        PERSPECTIVE=piece(render,"        let nativeProjectionRect = projectionRect","        guard footprint.width > 0, footprint.height > 0"),
        DRAG=piece(load("EditorCanvasPreview+Manipulation"),"        let cover = max(Double(width) / sourceAspect, Double(height))",
                   "        editorStore.updateInteraction { proj in\n            proj.camera.contentPosition = nextPosition"),
        CAMERA=piece(camera,"        let contentRect = coreImageRect(","        var cameraLayer = transparent"),
        BORDER=piece(camera,"        if scene.borderWidth > 0 {","        let retouched ="),
        FILL=piece(camera,"        guard let fill = scene.contentFill","        let visibleLayer ="),
        SHADOW=piece(render[render.index("    nonisolated static func blurredShadowMask("):],
                     "        let scale: CGFloat","        guard scale < 0.99"))
    body=(ROOT/"native-core"/"Chrome.swift.in").read_text("utf8")
    for key,source in fragments.items():
        token="@"+key+"@"
        if body.count(token)!=1:raise ValueError(key)
        body=body.replace(token,source.rstrip())
    path=directory/"Chrome.swift"
    path.write_text(body,encoding="utf8",newline="\n")
    return path


def render_background(directory):
    src=load("SharedFrameBackgroundRenderer")
    body=(ROOT/"native-core"/"Background.swift.in").read_text("utf8")
    # Preserve the original declaration and calculation for every preset,
    # including the entire time-dependent dynamicFlowImage implementation.
    for tag,begin,end in [
          ("PATTERN","    private nonisolated static func patternImage(","        let colorSpace = CGColorSpaceCreateDeviceRGB()"),
          ("TILE","        context.scaleBy(x: renderScale","        guard let cgImage = context.makeImage()"),
          ("FLOW","    private nonisolated static func dynamicFlowImage(","    nonisolated static func backgroundImage(")]:
        token="@"+tag+"@"
        if body.count(token)!=1:raise ValueError(tag)
        body=body.replace(token,piece(src,begin,end).rstrip())
    path=directory/"Background.swift"
    path.write_text(body,encoding="utf8",newline="\n")
    return path
