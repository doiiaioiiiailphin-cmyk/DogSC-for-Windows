"""Stage v0.4.3 capture geometry and writer monitoring in the Swift build."""
import json
from pathlib import Path
import re
import subprocess

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT.parent / "dogsc" / "Sources" / "DogSCApp" / "Capture"
OBJ = ROOT / ".build" / "swift" / "obj"


def original_framing() -> list[Path]:
    def upstream(name):
        file = SOURCE / name
        if subprocess.check_output(["git","-C",str(file.parent),"status","--porcelain","--",file.name]):
            raise ValueError("Modified capture source: " + name)
        return file.read_text(encoding="utf8")

    def staged(name, code):
        path = OBJ / name
        path.write_text(code,encoding="utf8",newline="\n")
        return path

    OBJ.mkdir(parents=True,exist_ok=True)
    results = []
    for name in ("CaptureAreaSelectionLayout.swift","CaptureRegionGrid.swift","FramingGuides.swift"):
        code = upstream(name)
        # Windows exposes CGRect and related value types from Foundation.
        results.append(staged(name,code.replace("import CoreGraphics\n","import Foundation\n",1)))
    window = upstream("CaptureWindowSelection.swift")
    first = window.index("    private func confirmationCardFrame(for target: CGRect) -> CGRect {")
    last = window.index("\n    }",first)+6
    device = upstream("CaptureWindowPresentationPolicy.swift")
    begin = device.index("enum CaptureSelectionCardPlacement {")
    end = device.index("\n}",begin)+2
    area = upstream("CaptureAreaSelection.swift")
    a = area.index("            let usable = bounds.insetBy",area.index("private func changeAspectPreset"))
    b = area.index("            transitionSelection",a)
    scale = area.index("    private var interfaceScale: CGFloat {")
    scale_end = area.index("\n    }",scale)+6
    # The two NSView methods only need bounds, logical scale and current selection.
    code = """import Foundation
struct OriginalPickerGeometry {
    let bounds: CGRect
""" + area[scale:scale_end] + """
    func window(_ target: CGRect) -> CGRect { confirmationCardFrame(for: target) }
""" + window[first:last] + """
    func aspectRect(_ selectionRect: CGRect?, grid: CaptureRegionGrid, aspect: CGFloat) -> CGRect {
""" + area[a:b] + """
            let center = selectionRect ?? bounds
            return grid.centered(size, at: CGPoint(x:center.midX,y:center.midY))
    }
}
""" + device[begin:end] + "\n"
    results.append(staged("OriginalPickerGeometry.swift",code))

    # This section of RecorderViews has no AppKit or SwiftUI dependency. Keep
    # the entire presentation (including number formatting) and policy intact.
    views = upstream("RecorderViews.swift")
    first = views.index("struct RecordingQualityWarningPresentation:")
    last = views.index("struct SetupView: View {", first)
    quality = views[first:last]
    resource = ROOT.parent / "dogsc" / "Resources" / "en.lproj" / "Localizable.strings"
    if subprocess.check_output(["git", "-C", str(resource.parent), "status", "--porcelain",
                                "--", resource.name]):
        raise ValueError("Modified capture localization: " + resource.name)
    english = dict(re.findall(r'^"([^"]+)"\s*=\s*"([^"]*)";', resource.read_text("utf8"), re.M))
    keys = sorted(set(re.findall(r'appLocalized\("([^"]+)"\)', quality)))
    code = """import Foundation
import RecorderCore
let recordingQualityEnglish = TaskLocal(wrappedValue: false)
private func appLocalized(_ key: String) -> String {
    guard recordingQualityEnglish.get() else { return key }
    switch key {
"""
    for key in keys:
        code += '    case %s: return %s\n' % tuple(
            json.dumps(value, ensure_ascii=False) for value in (key, english[key]))
    code += "    default: return key\n    }\n}\n\n"
    results.append(staged("OriginalRecordingQuality.swift", code + quality))

    # Companion to the RecorderIslandLayout.interpolate slice in CursorPreview.
    # Use a separate namespace so it can also be checked outside the linker.
    island = upstream("RecorderIslandLayout.swift")
    first = island.index("    static let full = CGSize(")
    last = island.index("    static func interpolate(", first)
    code = "import Foundation\n\nenum OriginalIslandMetrics {\n" + island[first:last] + "}\n"

    tour = upstream("../Onboarding/FirstUseTour.swift")
    first = tour.index("struct FirstUseTourStep {")
    last = tour.index("\n}", first) + 2
    code += "enum OriginalTourGeometry {\n" + tour[first:last] + "\n"
    first = tour.index("    static func cardFrame(target:")
    last = tour.index("\n    }", first) + 6
    code += tour[first:last] + "\n"
    first = tour.index("            let expanded = target.insetBy(")
    last = tour.index("        case .editor:", first)
    code += """    static func focusRect(target: CGRect, bounds: CGRect) -> CGRect {
        let frame: CGRect
        struct Edge { let lineWidth: CGFloat }
        let edge = Edge(lineWidth: 1.6)
""" + tour[first:last] + "        return frame\n    }\n}\n"
    results.append(staged("OriginalRecorderLayout.swift", code))
    return results
