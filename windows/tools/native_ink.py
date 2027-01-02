"""Build DogSC's authored ink paths and timing against a Qt command sink."""
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[1]


def original_ink(output=None):
    app = ROOT.parent / 'dogsc' / 'Sources' / 'DogSCApp'

    def read(name):
        path = app / (name + '.swift')
        if subprocess.check_output(['git', '-C', str(app), 'status', '--porcelain', '--', str(path)]):
            raise ValueError('Changed sticker source: ' + name)
        return '\n'.join(s for s in path.read_text('utf8').splitlines() if not s.startswith('import ')) + '\n'

    geometry = read('MediaEngine/InkGeometry')
    canvas = read('Editor/Canvas/InkCanvasGeometry')
    # The independent editing surface can come from either the inspector or
    # the timeline, so use a memberwise initializer for these five numbers.
    canvas = canvas[:canvas.index('    init?(_ scene:')] + canvas[canvas.index('    var handles:'):]
    catalog = read('Editor/Library/StickerCatalog')
    catalog = (catalog[:catalog.index('/// Stable identifiers')] +
               catalog[catalog.index('extension StickerInk.Style'):catalog.index('    var supportsMirror:')] + '}\n')
    renderer = read('MediaEngine/InkRenderer')
    renderer = renderer[:renderer.index('    struct Raster {')] + renderer[renderer.index('    func paint()'):]
    renderer = renderer[:renderer.index('        c.addPath(path)')] + '''
        c.draw(path, fill, line, width)
    }

''' + renderer[renderer.index('    func stroke('):]
    renderer = renderer[:renderer.index('        let font = CTFont')] + '''
        c.text(string, center, size, limit, color)
    }
}
'''
    materials = read('MediaEngine/InkMaterials')
    materials = materials[:materials.index('        let rect = shape.boundingBoxOfPath')] + '''
        c.gradient(shape, colors)
    }

    func shadow(depth: Double, blur: Double, color: CGColor) {
        c.shadow(depth, blur, color)
    }

''' + materials[materials.index('    func enamel('):]
    derived = '\n'.join((geometry, canvas, catalog, renderer, materials,
                          *(read('MediaEngine/Ink' + s) for s in ('Boxes', 'Callouts', 'Strokes'))))
    derived = (derived.replace('CGMutablePath', 'InkPath').replace('CGPath', 'InkPath')
               .replace('CGColor', 'InkColor').replace('CGContext', 'InkContext')
               .replace('appLocalized(', 'inkLocalized('))
    source = (ROOT / 'native-core' / 'InkBridge.swift.in').read_text('utf8')
    path = (output or ROOT / '.build' / 'swift' / 'obj') / 'InkBridge.swift'
    path.write_text(source.replace('__ORIGINAL_INK__', derived), encoding='utf8', newline='\n')
    return path
