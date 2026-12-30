"""Pack the two backing scales of the original timeline's CATextLayer readouts."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

import numpy as np
from PySide6.QtGui import QImage

ROOT = Path(__file__).resolve().parents[1]
TARGET = ROOT/"studio"/"agent_readouts.zip"


def alpha(folder, row, scale):
    w, h = row["frame"]
    count = row["count"]
    file = folder/f"{row['index']}-{scale}x.png"
    image = QImage(str(file)).convertToFormat(QImage.Format.Format_RGBA8888)
    if image.isNull() or (image.width(), image.height()) != (w*scale, h*count*scale):
        raise ValueError(file)
    pixels = np.frombuffer(image.constBits(), np.uint8).reshape(count, h*scale, w*scale, 4)
    # The capture group uses the original editor's flipped view hierarchy.
    result = pixels[:, :, :, 3].copy()
    # Store only changed coverage relative to the first row. Each sample
    # uses the same tabular digit at every numeric position.
    result[1:] ^= result[0]
    return result


def build(folder, dest=TARGET):
    records = json.loads((folder/"index.json").read_text(encoding="utf8"))
    if len(records) != 1006:
        raise ValueError("Incomplete set of CATextLayer readouts")
    index, seen = [], set()
    banks={s: {} for s in (1,2)}
    offsets={s: [] for s in (1,2)}
    temp = dest.with_suffix(".zip.tmp")
    with ZipFile(temp, "w") as archive:
        def write(name, data):
            archive.writestr(ZipInfo(name), data, compress_type=ZIP_DEFLATED, compresslevel=9)
        for row in records:
            key, cuts, w, h = row["template"], row["cuts"], *row["frame"]
            identifier = (key, w, h)
            if (identifier in seen or len(cuts) != key.count("#") or
                    row["count"] != (10 if cuts else 1) or len(set(row["advances"])) != 1 or
                    row["index"] != len(index)):
                raise ValueError(row)
            seen.add(identifier)
            if h != 14:
                raise ValueError("Timeline label height changed")
            index.append([key,w,h,cuts,len(offsets[1])])
            # The same columns occur repeatedly across clocks and edge hints.
            # Preserve the samples losslessly as a dictionary of vertical strips.
            for scale in (1, 2):
                pixels=alpha(folder,row,scale)
                if len(pixels)==1:
                    pixels=np.pad(pixels,((0,9),(0,0),(0,0)))
                bank=banks[scale]
                offsets[scale].extend(bank.setdefault(column.tobytes(),len(bank))
                                      for column in pixels.transpose(2,0,1))
        for scale in (1,2):
            if len(banks[scale])>65536:
                raise ValueError("Column dictionary overflow")
            write(f"bank.{scale}",b"".join(banks[scale]))
            write(f"map.{scale}",np.asarray(offsets[scale],"<u2").tobytes())
        write("index.json", json.dumps(index, ensure_ascii=False, separators=(",",":")).encode("utf8"))
    with ZipFile(temp) as archive:
        if archive.testzip() or len(archive.namelist()) != 5:
            raise ValueError("Readout archive damaged")
        for scale in (1,2):
            bank=np.frombuffer(archive.read(f"bank.{scale}"),np.uint8).reshape(-1,10,14*scale)
            indices=np.frombuffer(archive.read(f"map.{scale}"),"<u2")
            for row,(_,w,h,_,offset) in zip(records,index,strict=True):
                stored=bank[indices[offset*scale:(offset+w)*scale]].transpose(1,2,0)
                if not np.array_equal(stored[:row["count"]],alpha(folder,row,scale)):
                    raise ValueError((row["template"],scale))
    temp.replace(dest)
    print(len(index), "templates", dest.stat().st_size, "bytes")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("run", type=int)
    args = parser.parse_args()
    folder = ROOT/".build"/"audit"/"runs"/str(args.run)/"dogsc-native"/"AgentTimelineViews"/"ink"/"readouts"
    build(folder)
