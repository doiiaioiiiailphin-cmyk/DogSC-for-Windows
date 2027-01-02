"""Extract TitleScene metadata from the pinned upstream Swift declaration."""
import json
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT.parent / "dogsc/Sources/DogSCApp/Editor/Library/TitleScene.swift"
DEST = ROOT / "studio/title_assets/scenes.json"


def generate():
    text = SOURCE.read_text("utf8")
    folders = text.split("enum Folder:",1)[1].split("struct Field:",1)[0]
    labels = dict(re.findall(r'case (\w+) = "([^"]+)"', folders))
    sections = {labels[key]: re.findall(r'\.(\w+)', entries)
                for key,entries in re.findall(r'case \.(\w+): \[([^\]]+)\]', folders)}
    drawing = text.split("var drawing: String",1)[1].split("var previewURL:",1)[0]
    drawings = {scene:name for group,name in re.findall(r'case ([.\w,\s]+): "(\w+)"',drawing)
                for scene in re.findall(r'\.(\w+)',group)}
    overlays = set(re.findall(r'\.(\w+)',text.split("var isOverlay:",1)[1].split("default:",1)[0]))
    scenes = {}
    for key,name,seconds,poster,sound,body in re.findall(
            r'case \.(\w+):\s*\.init\("([^"]+)", ([\d.]+), ([\d.]+), "([^"]+)", \[(.*?)\]\)',
            text.split("var definition: Definition",1)[1],re.S):
        fields = [dict(name=n,sample=s,limit=int(limit),digitsOnly="digitsOnly: true" in options,
                       multiline="multiline: true" in options) for n,s,limit,options in
                  re.findall(r'\.init\("([^"]+)", "([^"]*)", (\d+)([^)]*)\)',body)]
        scenes[key] = dict(name=name,duration=float(seconds),poster=float(poster),sound=sound,
                           fields=fields,drawing=drawings[key],overlay=key in overlays)
    ids = [key for values in sections.values() for key in values]
    if len(ids)!=32 or len(set(ids))!=32 or len(overlays)!=12 or not all(scenes[k]["fields"] for k in ids):
        raise ValueError("Unexpected upstream title definitions")
    return dict(folders=sections,scenes={k:scenes[k] for k in ids})


def posters(catalog):
    """Extract the closest native-resolution frames, as TitleScenePosters does."""
    import av
    movies=ROOT.parent/"dogsc/Resources/Support/TitleScenes/Previews"
    for key,scene in catalog["scenes"].items():
        seconds=scene["poster"]
        with av.open(str(movies/(key+".mp4"))) as video:
            stream=video.streams.video[0]
            stream.codec_context.thread_count=1
            offset=stream.start_time or 0
            best=None
            distance=float("inf")
            for frame in video.decode(stream):
                delta=(frame.pts-offset)*float(stream.time_base)-seconds
                if abs(delta)<distance:
                    best,distance=frame,abs(delta)
                if delta>=0:
                    break
            if not best or distance>1/24+1e-6:
                raise ValueError(f"Missing title preview frame for {key} at {seconds}")
            best.to_image().save(DEST.parent/f"scene-{key}.jpg",quality=90,subsampling=0,optimize=True)


if __name__=="__main__":
    data=generate()
    posters(data)
    DEST.write_text(json.dumps(data, ensure_ascii=False, indent=2)+"\n", encoding="utf8")
