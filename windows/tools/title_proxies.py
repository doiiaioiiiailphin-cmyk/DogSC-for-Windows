"""Rebuild transparent shelf proxies from the pinned Canvas scenes, never sample footage."""
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

import av

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from studio import title_design as art
from motion.render import render_motion


def generate(key, folder):
    resources = ROOT.parent / "dogsc/Resources"
    part = art.template(key)["motions"][0]
    html = art.page(resources,part["design"],art.SCENES[key]["duration"],True,{})
    spec = dict(width=448, height=252, fps=24)
    with TemporaryDirectory() as temp:
        movie = render_motion(spec,resources,Path(temp),html,title_canvas=True)
        target = folder / f"preview-{key}.avi"
        with av.open(movie["path"]) as src, av.open(str(target),"w") as dest:
            stream = dest.add_stream("ffv1", rate=spec["fps"])
            stream.pix_fmt = "bgra"
            stream.width,stream.height = spec["width"],spec["height"]
            stream.gop_size = 1
            for i,frame in enumerate(src.decode(video=0)):
                for packet in stream.encode(frame.reformat(format="bgra")):
                    dest.mux(packet)
            for packet in stream.encode():
                dest.mux(packet)
        with av.open(str(target)) as check:
            assert check.streams.video[0].frames==i+1
            assert check.streams.video[0].pix_fmt=="bgra"
        print(key, target.stat().st_size, flush=True)


if __name__ == "__main__":
    for key in sys.argv[1:] or [k for k,v in art.SCENES.items() if v["overlay"] or k in ("blackout","rewind")]:
        generate(key, ROOT/"studio/title_assets")
