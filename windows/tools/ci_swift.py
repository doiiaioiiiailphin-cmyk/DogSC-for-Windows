"""Stage the x64 Swift 6.4.4 compiler, SDK and runtime on a hosted runner.

Read the same MSI components that supply the local build. Avoid dependence on
the interactive user's installation root or a newly refreshed Windows PATH.
"""
import hashlib
import msilib
from pathlib import Path
import shutil
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory

URL = ("https://download.swift.org/swift-6.4.4-release/windows10/"
       "swift-6.4.4-RELEASE/swift-6.4.4-RELEASE-windows10.exe")
SHA256 = "ead2fd8269437d2fbb993f076f05d04824a93b685f0d290d0cedf4c35a51a525"

# These Burn container offsets, MSI database IDs and cabinet sequence ranges
# apply only to the exact, hash-checked Windows x64 installer above.
CONTAINERS = (
    (842450234, ((4, 17, 1, 1094), (5, 18, 1, 278))),
    (1527308328, ((10, 23, 1, 100), (12, 29, 1, 438), (12, 31, 570, 700))),
)


def msi_files(msi):
    db = msilib.OpenDatabase(str(msi), msilib.MSIDBOPEN_READONLY)

    def query(fields):
        view = db.OpenView("SELECT " + fields)
        view.Execute(None)
        while row := view.Fetch():
            yield [row.GetString(i+1) for i in range(row.GetFieldCount())]
        view.Close()

    dirs = {key: (parent, name) for key, parent, name in
            query("Directory,Directory_Parent,DefaultDir FROM Directory")}
    components = dict(query("Component,Directory_ FROM Component"))
    for key, comp, name, size, index in query("File,Component_,FileName,FileSize,Sequence FROM File"):
        folder = components[comp]
        parts = [name.split("|")[-1]]
        while folder:
            parent, label = dirs[folder]
            if label not in (".", "SourceDir"):
                parts.append(label.split(":")[0].split("|")[-1])
            elif folder in ("RUNTIMEDIR_amd64", "LIBEXECDIR_amd64"):
                parts.append("bin" if folder == "RUNTIMEDIR_amd64" else "libexec")
            folder = parent
        relative = "/".join(reversed(parts)).removeprefix("LocalApp/Programs/Swift/")
        yield int(index), key, relative, int(size)


def expand(cab, pattern, target):
    subprocess.run(["expand.exe", str(cab), "-F:" + pattern, str(target)],
                   check=True, stdout=subprocess.DEVNULL)


def stage(bundle, root):
    with bundle.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != SHA256:
            raise ValueError("Unexpected Swift 6.4.4 x64 installer")
    root.mkdir()
    for offset, groups in CONTAINERS:
        with TemporaryDirectory(dir=bundle.parent) as cache:
            cache = Path(cache)
            cabinet = cache / "swift.cab"
            with bundle.open("rb") as src, cabinet.open("xb") as out:
                src.seek(offset)
                signature, _, length = struct.unpack("<4sII", src.read(12))
                if signature != b"MSCF" or length > bundle.stat().st_size - offset:
                    raise ValueError("Unexpected Swift container")
                src.seek(offset)
                while length:
                    part = src.read(min(length, 8 * 1024 * 1024))
                    if not part:
                        raise EOFError("Truncated Swift container")
                    out.write(part)
                    length -= len(part)
            for number in sorted({n for msi, cab, _, _ in groups for n in (msi, cab)}):
                expand(cabinet, f"a{number}", cache)
            for msi, cab, first, last in groups:
                with TemporaryDirectory(dir=cache) as expanded:
                    expand(cache / f"a{cab}", "*", expanded)
                    for seq, key, name, size in msi_files(cache / f"a{msi}"):
                        if not first <= seq <= last:
                            continue
                        source = Path(expanded) / key
                        dest = (root / name).resolve()
                        if not dest.is_relative_to(root) or source.stat().st_size != size:
                            raise ValueError(f"Invalid Swift component: {name}")
                        dest.parent.mkdir(exist_ok=True, parents=True)
                        if not dest.exists():
                            shutil.copyfile(source, dest)
                        if dest.stat().st_size != size:
                            raise IOError(f"Incomplete Swift component: {name}")


if __name__ == "__main__":
    target = Path(sys.argv[1]).resolve()
    with TemporaryDirectory(dir=target.parent) as tmp:
        installer = Path(tmp) / "swift.exe"
        subprocess.run(["curl.exe", "--fail", "--location", "--silent", "--show-error",
                        "--retry", "3", "--proto", "=https", "--proto-redir", "=https",
                        "--output", str(installer), URL], check=True)
        stage(installer, target)
