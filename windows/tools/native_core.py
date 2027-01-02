"""Build the original RecorderCore module and its small Windows C interface.

Use the signed Swift 6.4.4 x64 toolchain and the MSVC x64 developer environment.
The package-private module, Clang cache and compiler outputs stay in .build.
No original Swift source or resources are rewritten or generated in place.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT.parent / "dogsc" / "Sources" / "RecorderCore"
SOURCE_SHA = "648c2d704bb6df415c0b659544695da46e3e5189"
BRIDGE = ROOT / "native-core"
WORK = ROOT / ".build" / "swift"
TOOL = Path(os.environ.get("DOGSC_SWIFT_ROOT") or WORK / "tool").absolute()
OBJ = WORK / "obj"
RUNTIME = ROOT / "engine" / "recorder_core"
SDK = TOOL / "Platforms/6.4.4/Windows.platform/Developer/SDKs/Windows.sdk"
LIB = SDK / "usr/lib/swift/windows/x86_64"
BIN = TOOL / "Toolchains/6.4.4+NoAsserts/usr/bin"
def sha(file):
    with file.open("rb") as source:
        return hashlib.file_digest(source,"sha256").hexdigest()

def sources():
    tracked = sorted(SOURCE.rglob("*.swift"))
    if len(tracked) != 68:
        raise ValueError("Expected 68 Swift sources in upstream 0.4.5")
    git = ["git", "-C", str(SOURCE)]
    tag = subprocess.check_output(git+["rev-parse","HEAD"],text=True).strip()
    if tag != SOURCE_SHA or subprocess.check_output(git+["status","--porcelain","--","."]):
        raise ValueError("Original RecorderCore files must match DogSC 0.4.5")
    return tracked

def swift_ui_excerpts():
    # Take the authored demo at build time, without opening or modifying the App target.
    file=SOURCE.parent/"DogSCApp/Editor/Inspector/EditorInspectorMediaControls.swift"
    if subprocess.check_output(["git","-C",str(file.parent),"status","--porcelain","--",file.name]):
        raise ValueError("Changed cursor preview source")
    src=file.read_text(encoding="utf8")
    first=src.index("    private static let sampleHeight:",src.index("private struct EditorCursorStylePreview"))
    last=src.index("    @ViewBuilder private func pointer(",first)
    code="import Foundation\nimport RecorderCore\n\nenum OriginalCursorPreview {\n"+src[first:last]
    code+="    static var track: PointerTrack { demo }\n}\n"
    app=SOURCE.parent/"DogSCApp"
    for relative,signature,wrapper in (
        ("DesignSystem/WindowDissolve.swift","    enum Direction {","WindowDissolve"),
        ("Capture/RecorderIslandLayout.swift","    static func interpolate(from: CGRect","RecorderIslandLayout"),
    ):
        file=app/relative
        if subprocess.check_output(["git","-C",str(app),"status","--porcelain","--",relative]):
            raise ValueError("Unexpected original source: "+relative)
        source=file.read_text(encoding="utf8")
        start=source.index(signature)
        end=source.index("\n    }",start)+6
        code+="enum "+wrapper+" {\n"+source[start:end]+"\n}\n"
    output=OBJ/"CursorPreview.swift"
    output.write_text(code,encoding="utf8",newline="\n")
    return output

def audition_excerpts():
    """Copy complete declarations, including DogSC's waveform and audition clock."""
    app=SOURCE.parent/"DogSCApp"
    def get(path):
        if "/" not in path:path="MediaEngine/"+path
        f=app/(path+".swift")
        if subprocess.check_output(["git","-C",str(app),"status","--porcelain","--",str(f)]):
            raise ValueError("Original interaction samples must match DogSC 0.4.5")
        return f.read_text(encoding="utf8")
    score=get("MotionSoundScore")
    palette=get("MotionSoundPalette")
    samples=get("InteractionSoundSamples")
    renderer=get("InteractionSound")
    choice=get("Editor/Library/InteractionSoundAudition")
    # Only this source file sees the Bundle shim. The byte and time
    # calculations below are verbatim from the official target.
    text="""import Foundation
import RecorderCore
private struct Bundle {
    static let main = Bundle()
    func url(forResource name: String, withExtension suffix: String, subdirectory directory: String) -> URL? {
        InteractionFiles.location.withLock { base in
            base?.appendingPathComponent(directory).appendingPathComponent(name + "." + suffix)
        }
    }
}
enum MotionSoundScore {
"""
    text+=score[score.index("    static let rate ="):].splitlines(keepends=True)[0]
    text+=score[score.index("    static func wavHeader("):score.index("    func file(in package:")]+"}\n"
    text+=palette[palette.index("enum MotionSoundPalette {"):]+ "\n"
    text+=samples[samples.index("enum InteractionSoundChannel:"):]+ "\n"
    text+=renderer[renderer.index("struct InteractionSoundPlan:"):renderer.index("    private var zooms:")]+"}\n"
    text+=renderer[renderer.index("struct InteractionSoundRenderer {"):]+ "\n"
    text+=choice[choice.index("enum InteractionSoundChoice:"):choice.index("/// Nine short clips")]
    output=OBJ/"OriginalInteraction.swift"
    output.write_text(text,encoding="utf8",newline="\n")
    return output

def original_opening():
    # Keep every operation in the pristine renderOpening extension intact.
    # Windows supplies text outlines and implements the image operations.
    file=SOURCE.parent/"DogSCApp/MediaEngine/OpeningRenderer.swift"
    if subprocess.check_output(["git","-C",str(file.parent),"status","--porcelain","--",file.name]):
        raise ValueError("Changed upstream Openings source")
    src=file.read_text(encoding="utf8")
    out=OBJ/"OpeningRenderer.swift"
    renderer=src[src.index("extension SharedFrameRenderer {"):src.index("private enum OpeningType")]
    metrics=src[src.index("        guard box.width > 0"):src.index("        guard let ctx =")]
    bridge="""enum OpeningType {
    static let bounds = TaskLocal<CGRect>(wrappedValue: .zero)
    static func image(_ text: String, in size: CGSize) -> CIImage? {
        let box=bounds.get()
"""+metrics+"""
        return CIImage(op:.title,inputs:[],extent:CGRect(x:0,y:0,width:w,height:h),parameters:[scale,margin])
    }
}
"""
    out.write_text("import Foundation\nimport RecorderCore\n"+renderer+bridge,encoding="utf8",newline="\n")
    return out


def optics_coordinates():
    from native_optics import original
    src=original("ScreenOpticsRenderer.swift")
    constant=src[src.index("    private static let curvature"):src.index("    private static let tubeAddress")]
    focus=src[src.index("    static func focus("):src.index("    // Separate the luminance")]
    axis=src[src.index("        var origin = CIVector"):src.index("        let padding = ceil(reach")]
    body="""import Foundation
import RecorderCore
private typealias CIVector = CGPoint
enum ScreenOpticsRenderer {
"""+constant+focus+"""
    static func axes(_ screen: FrameScreenScene?, _ extent: CGRect) -> (CGPoint,CGPoint) {
"""+axis+"""
        return (origin,axis)
    }
}
"""
    out=OBJ/"OpticsCoordinates.swift"
    out.write_text(body,encoding="utf8",newline="\n")
    return out


def opening_stage():
    folder=SOURCE.parent/"DogSCApp/Editor/Inspector"
    files=["EditorInspectorArtwork.swift","EditorOpeningTiming.swift"]
    if subprocess.check_output(["git","-C",str(folder),"status","--porcelain","--",*files]):
        raise ValueError("Changed upstream opening stage")
    src=(folder/files[0]).read_text(encoding="utf8")
    start=src.index("        let included =",src.index("struct EditorOpeningStage: View"))
    progress=src[start:src.index("        return GeometryReader",start)]
    entrance=src[src.index("private struct OpeningEntrance: ViewModifier"):src.index("// MARK: - Zoom")]
    body=(BRIDGE/"OpeningStage.swift.in").read_text(encoding="utf8")
    out=OBJ/"OpeningStage.swift"
    out.write_text(body.replace("__UPSTREAM_ENTRANCE__",entrance).replace("__UPSTREAM_PROGRESS__",progress),
                   encoding="utf8",newline="\n")
    return out,folder/files[1]


def compile_core(bridge_only=False):
    from native_framing import original_framing
    from native_motion import render_motion,render_envelope
    from native_timeline import render_timeline
    from native_placement import render_placement
    from native_overlay import render_overlay
    from native_chrome import render_chrome,render_background
    from native_agent import render_agent
    from native_canvas import render_canvas
    from native_ink import original_ink
    files = sources()
    OBJ.mkdir(exist_ok=True,parents=True)
    if not all(p.is_file() for p in (BIN/"swift-frontend.exe",BIN/"lld-link.exe",LIB/"swiftrt.obj")):
        raise FileNotFoundError(f"Expected Swift 6.4.4 x64 in {TOOL}. Set DOGSC_SWIFT_ROOT to the directory containing Platforms, Toolchains and bin.")
    if shutil.which("cl") is None:
        raise RuntimeError("Use an x64 MSVC developer command prompt")
    assert "6.4.4" in subprocess.check_output([str(BIN/"swift-frontend.exe"),"-version"],text=True)
    def rel(path):
        if path.drive.casefold() != ROOT.drive.casefold():
            return str(path)
        return os.path.relpath(path,ROOT)
    def run(*cmd):
        subprocess.run(cmd,check=True,cwd=ROOT)
    options = [str(BIN/"swift-frontend.exe"),"-frontend","-swift-version","6","-target",
        "x86_64-unknown-windows-msvc","-sdk",rel(SDK),"-module-cache-path",rel(WORK/"mc"),
        "-I",rel(BRIDGE/"WinDigest"),"-I",rel(OBJ),"-parse-as-library","-disable-objc-interop",
        "-autolink-library","oldnames","-autolink-library","msvcrt","-Xcc","-D_MT","-Xcc","-D_DLL"]
    if not bridge_only:
        (WORK/"core.list").write_text("".join(rel(f)+"\n" for f in files),encoding="utf8",newline="\n")
        run("cl.exe","/nologo","/O2","/MD","/c",rel(BRIDGE/"WinDigest/digest.c"),"/Fo"+rel(OBJ/"digest.obj"))
        run(*options,"-c","-O","-module-name","CryptoKit",rel(BRIDGE/"CryptoKit.swift"),
            "-emit-module-path",rel(OBJ/"CryptoKit.swiftmodule"),"-o",rel(OBJ/"CryptoKit.obj"))
        run(*options,"-package-name","dogsc","-O","-c","-module-name","RecorderCore",
            "-filelist",rel(WORK/"core.list"),"-emit-module-path",rel(OBJ/"RecorderCore.swiftmodule"),
            "-o",rel(OBJ/"RecorderCore.obj"))
    run(*options,"-package-name","dogsc","-O","-c","-module-name","DogSCCore",rel(swift_ui_excerpts()),rel(audition_excerpts()),
        rel(original_opening()),rel(optics_coordinates()),rel(render_motion(OBJ)),rel(render_envelope(OBJ)),
        rel(render_timeline(OBJ)),rel(render_placement(OBJ)),rel(render_overlay(OBJ)),
        rel(render_chrome(OBJ)),rel(render_background(OBJ)),rel(render_agent(OBJ)),rel(render_canvas(OBJ)),rel(original_ink()),
        *(rel(p) for p in opening_stage()),*(rel(p) for p in original_framing()),
        *(rel(p) for p in sorted(BRIDGE.glob("*.swift")) if p.stem!="CryptoKit"),"-o",rel(OBJ/"Bridge.obj"))
    # Each Swift module is compiled separately and linked into one DLL.
    run(str(BIN/"lld-link.exe"),"/nologo","/dll","/dynamicbase","/nxcompat","/brepro","/ignore:4217",
        "/guard:cf","/out:"+rel(OBJ/"DogSCCore.dll"),"/libpath:"+rel(LIB),rel(LIB/"swiftrt.obj"),
        *(rel(OBJ/(p+".obj")) for p in ("digest","CryptoKit","RecorderCore","Bridge")),"bcrypt.lib")
    if sources() != files:
        raise RuntimeError("Upstream files changed during compilation")

def runtime_dependencies():
    import pefile
    available={f.name.casefold():f for f in (TOOL/"bin").glob("*.dll")}
    pending=[OBJ/"DogSCCore.dll"]
    seen=set()
    while pending:
        f=pending.pop()
        if f in seen:continue
        seen.add(f)
        yield f
        with pefile.PE(str(f),fast_load=True) as pe:
            pe.parse_data_directories(directories=[pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_IMPORT"],
                                                    pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_DELAY_IMPORT"]])
            for k in ("DIRECTORY_ENTRY_IMPORT","DIRECTORY_ENTRY_DELAY_IMPORT"):
                for entry in getattr(pe,k,()):
                    dep=available.get(entry.dll.decode("ascii").casefold())
                    if dep:pending.append(dep)

def stage():
    files=sources()
    RUNTIME.mkdir(exist_ok=True,parents=True)
    inventory={}
    for path in [*runtime_dependencies(),BRIDGE/"Swift-LICENSE.txt"]:
        dest=RUNTIME/path.name
        digest=sha(path)
        if not dest.exists() or sha(dest)!=digest:
            tmp=dest.with_suffix(".partial")
            shutil.copyfile(path,tmp)
            if sha(tmp)!=digest:
                raise IOError("Incomplete copy")
            tmp.replace(dest)
        inventory[path.name]=digest
    data=dict(upstream=SOURCE_SHA,swift="6.4.4",abi=40301,sourceFiles={p.name:sha(p) for p in files},
              binaries=inventory)
    (RUNTIME/"manifest.json").write_text(json.dumps(data,indent=2,sort_keys=True)+"\n",encoding="utf8")
    print(len(files),"unchanged sources,",len(inventory),"files,",sum(p.stat().st_size for p in RUNTIME.iterdir()),"bytes")
    print(*sorted(inventory),sep=" ")

if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--stage-only",action="store_true")
    parser.add_argument("--bridge-only",action="store_true")
    opts=parser.parse_args()
    if not opts.stage_only:compile_core(opts.bridge_only)
    stage()
