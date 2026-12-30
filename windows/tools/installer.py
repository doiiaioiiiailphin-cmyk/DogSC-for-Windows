"""Build a per-user, offline x64 setup with NSIS 3 and the same payload as the ZIP."""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

import package

ROOT = package.ROOT
NAME = f"DogSC-Setup-{package.VERSION}-x64.exe"


def compiler():
    candidates = [shutil.which("makensis.exe")]
    for key in ("ProgramFiles(x86)", "ProgramFiles"):
        if key in os.environ:
            candidates.append(Path(os.environ[key]) / "NSIS" / "Bin" / "makensis.exe")
    for path in candidates:
        if path and Path(path).is_file():
            return Path(path)
    raise FileNotFoundError("Install NSIS 3 with its Modern UI 2 components.")


def removal_script(files):
    # Never recursively delete a user-selected directory. Only remove files
    # listed in this build and remove their directories if they are empty.
    dirs = set()
    for name in files:
        path = Path(name)
        if path.is_absolute() or ".." in path.parts or any(c in name for c in '$"*?'):
            raise ValueError(f"Invalid package entry: {name}")
        dirs.update(path.parents)
        yield f'Delete "$INSTDIR\\{path}"'
    for path in sorted(dirs - {Path(".")}, key=lambda p: (-len(p.parts), str(p))):
        yield f'RMDir "$INSTDIR\\{path}"'


def make_setup(work, output, *, native=False):
    work = work.resolve(strict=True)
    exe = output.resolve(strict=True) / NAME
    if exe.exists() or exe.is_symlink():
        raise FileExistsError(exe)
    core = work / "dist" / "DogSC"
    package.verify_files(core)
    if native:
        package.check(core / "DogSC.exe", native=True)
    files = package.inventory(core)
    size = sum(((core / name).stat().st_size + 1023) // 1024 for name in files)
    (work / "remove.nsh").write_text("\n".join(removal_script(files)) + "\n", encoding="utf-8-sig")
    # Reuse the actual multi-resolution icon embedded by PyInstaller.
    icon, = (work / "work" / "DogSC").glob("generated-*.ico")
    script = Path(__file__).with_name("DogSC.nsi").resolve()
    staging = work / NAME
    command = [str(compiler()), "/V3", "/INPUTCHARSET", "UTF8", f"/DWORK={work}",
               f"/DOUTPUT={staging}", f"/DAPPICON={icon}", f"/DSIZE_KB={size}",
               f"/DVERSION={package.VERSION}", f"/DBUILD={package.BUILD_NUMBER}", str(script)]
    print(f"Packing {len(files)} files ({size/1024:.1f} MiB)", flush=True)
    env = dict(os.environ, TEMP=str(work), TMP=str(work))
    subprocess.run(command, cwd=work, env=env, check=True)
    if staging.resolve(strict=True).parent != work or exe.exists():
        raise FileExistsError(exe)
    digest = package.digest(staging)
    staging.rename(exe)
    print(f"{exe}\nSHA256 {digest}", flush=True)


def build(output, native):
    if sys.platform != "win32" or sys.maxsize <= 2**32:
        raise RuntimeError("Windows x64 Python is required")
    compiler()
    output.mkdir(parents=True, exist_ok=True)
    if (output / NAME).exists():
        raise FileExistsError(output / NAME)
    model = package.model.FOLDER
    if not model.is_dir():
        package.model.fetch()
    package.validate_model(model)
    with TemporaryDirectory(prefix="dogsc-setup-", dir=output) as tmp:
        work = Path(tmp).resolve()
        package.freeze(ROOT / "DogSC.spec", work)
        package.freeze(ROOT / "speech" / "DogSCSpeech.spec", work)
        core = work / "dist" / "DogSC"
        shutil.copytree(work / "dist" / "DogSCSpeech", core / "DogSCSpeech")
        shutil.copytree(model, core / "models" / model.name)
        make_setup(work, output, native=native)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=ROOT / "release")
    parser.add_argument("--native", action="store_true")
    args = parser.parse_args()
    build(args.out.resolve(), args.native)
