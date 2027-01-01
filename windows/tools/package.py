"""Make and verify a private onedir release. Run after building DogCapture.dll."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
from shutil import copytree
import subprocess
import sys
from tempfile import TemporaryDirectory,mkdtemp
from time import monotonic
import zipfile

from check_package import check
import model

ROOT=Path(__file__).resolve().parents[1]
BUILD=ROOT/'.build'
VERSION='0.4.4'
BUILD_NUMBER=29
ARCHIVE=f'DogSC-Windows-{VERSION}-x64.zip'


def digest(file):
    with file.open('rb') as handle:
        return hashlib.file_digest(handle,'sha256').hexdigest()


def inventory(folder):
    entries={}
    for entry in sorted(folder.rglob('*')):
        if entry.is_symlink() or not entry.resolve().is_relative_to(folder):
            raise ValueError(f'Unexpected link {entry}')
        if entry.is_file():
            entries[entry.relative_to(folder).as_posix()]=digest(entry)
    return entries


def check_archive(archive,expected,work,*,publish=False):
    # Files are checked against the same frozen tree which passed the application
    # checks. A rebuild in the source directory never changes this reference.
    work=work.resolve(strict=True)
    if publish and archive.resolve(strict=True)!=work/'dist'/ARCHIVE:
        raise ValueError("Unexpected release archive path")
    with TemporaryDirectory(dir=work,prefix='便携版 解压 ') as temp:
        with zipfile.ZipFile(archive,'r') as z:
            if set(z.namelist())!={'DogSC/'+s for s in expected} or len(z.namelist())!=len(expected):
                raise RuntimeError('Unexpected archive entries')
            z.extractall(temp)
        restored=Path(temp)/'DogSC'
        if inventory(restored)!=expected:
            raise RuntimeError('Archive verification failed')
        validate_model(restored/'models'/model.FOLDER.name)
        check(restored/'DogSC.exe',native=False)
        if inventory(restored)!=expected:
            raise RuntimeError('Self test modified portable application files')
        if publish:
            # Ship exactly the files we just proved survive zip extraction.
            target=work/'dist'/'DogSC'
            if (restored.resolve(strict=True).parent.parent!=work or
                    target.resolve()!=target or target.exists() or target.is_symlink()):
                raise RuntimeError('Expected a new, empty release path')
            restored.rename(target)


def freeze(spec,folder):
    env=dict(os.environ)
    env['PYINSTALLER_CONFIG_DIR']=str(BUILD/'config')
    env['PYTHONDONTWRITEBYTECODE']='1'
    log=folder/(spec.stem+'.log')
    with log.open('wb') as output:
        step=subprocess.run([sys.executable,'-X','utf8','-m','PyInstaller','--distpath',
                             str(folder/'dist'),'--workpath',str(folder/'work'),str(spec)],
                            cwd=ROOT,env=env,stdout=output,stderr=subprocess.STDOUT)
    if step.returncode:
        print(log.read_text('utf8',errors='replace')[-4000:])
        step.check_returncode()


def validate_model(folder):
    if not all(model.verify(folder/name,size,expected) for name,(size,expected) in model.FILES.items()):
        raise RuntimeError('Incomplete multilingual model')
    for entry in folder.iterdir():
        if entry.name not in model.FILES:
            raise RuntimeError(f'Unexpected model content {entry}')


def verify_files(folder):
    exe=folder/'DogSC.exe'
    import win32api
    info=win32api.GetFileVersionInfo(str(exe),'\\')
    for key in ('FileVersion','ProductVersion'):
        ms,ls=info[key+'MS'],info[key+'LS']
        file_version=f'{ms>>16}.{ms&65535}.{ls>>16}.{ls&65535}'
        if file_version!=f'{VERSION}.{BUILD_NUMBER}':
            raise RuntimeError(f'Unexpected {key} {file_version}')
    expected={
        '_internal/capture/DogCapture.dll':ROOT/'capture'/'DogCapture.dll',
        '_internal/engine/DogSCOptics.dll':ROOT/'engine'/'DogSCOptics.dll',
        '_internal/engine/cursor_assets.zip':ROOT/'engine'/'cursor_assets.zip',
        '_internal/studio/glyphs.json':ROOT/'studio'/'glyphs.json',
        '_internal/studio/inspector_assets.zip':ROOT/'studio'/'inspector_assets.zip',
        '_internal/ui_motion.zip':ROOT/'ui_motion.zip',
        '_internal/ui_lessons.zip':ROOT/'ui_lessons.zip',
        '_internal/ui_tour.zip':ROOT/'ui_tour.zip',
        '_internal/studio/catalog.json':ROOT/'studio'/'catalog.json',
        '_internal/studio/application_tools.json':ROOT/'studio'/'application_tools.json',
        '_internal/studio/project_assets.json':ROOT/'studio'/'project_assets.json',
        '_internal/studio/mac_metrics.json':ROOT/'studio'/'mac_metrics.json',
        '_internal/studio/agent_metrics.json':ROOT/'studio'/'agent_metrics.json',
        '_internal/studio/agent_readouts.zip':ROOT/'studio'/'agent_readouts.zip',
        '_internal/studio/assistant_meter.zip':ROOT/'studio'/'assistant_meter.zip',
        '_internal/studio/attribute_surfaces.json':ROOT/'studio'/'attribute_surfaces.json',
        '_internal/studio/button_surfaces.zip':ROOT/'studio'/'button_surfaces.zip',
        '_internal/fonts/NotoSansSC-VF.ttf':ROOT/'fonts'/'NotoSansSC-VF.ttf',
        '_internal/fonts/OFL.txt':ROOT/'fonts'/'OFL.txt',
        '_internal/Resources/AppIconMaster.png':ROOT.parent/'dogsc'/'Resources'/'AppIconMaster.png',
        '_internal/Resources/Agent/DogSCMotion.js':ROOT.parent/'dogsc'/'Resources'/'Agent'/'DogSCMotion.js',
        '_internal/licenses/DogSC/LICENSE':ROOT.parent/'dogsc'/'LICENSE',
        '_internal/licenses/Whisper-MIT.txt':ROOT/'tools'/'licenses'/'Whisper-MIT.txt',
    }
    intro=ROOT/'recorder'/'opening'
    fonts=ROOT.parent/'dogsc'/'Resources'/'Fonts'
    art=fonts.parent/'Support'/'FolderArt'
    expected.update({f'_internal/Resources/Support/FolderArt/{src.relative_to(art).as_posix()}':src
                     for src in art.rglob('*') if src.is_file()})
    for name in ('Drift.m4a','Glass.m4a','Sweep.m4a','NightRadio.m4a'):
        expected[f'_internal/Resources/Support/Soundtrack/{name}']=fonts.parent/'Support'/'Soundtrack'/name
    expected.update({f'_internal/Resources/Fonts/{src.name}':src for src in fonts.iterdir() if src.is_file()})
    for child in ('engine/recorder_core','studio/title_assets','recorder/viewfinder'):
        base=ROOT/child
        expected.update({f'_internal/{child}/{src.relative_to(base).as_posix()}':src
                         for src in base.rglob('*') if src.is_file()})
    files={f'{appearance}{layers}.{ext}' for appearance in ('dark','light')
           for layers in ('','-layers') for ext in ('json','zst')} | {'libzstd.dll','Zstandard-LICENSE.txt'}
    expected.update({f'_internal/recorder/opening/{name}':intro/name for name in files})
    for rel,src in expected.items():
        if digest(folder/rel)!=digest(src):
            raise RuntimeError(f'Version mismatch {rel}')
    if not (folder/'DogSCSpeech'/'DogSCSpeech.exe').is_file():
        raise RuntimeError('Speech worker missing')
    validate_model(folder/'models'/model.FOLDER.name)


def verify(folder,native):
    verify_files(folder)
    check(folder/'DogSC.exe',native=native)
    return inventory(folder)


def compact_workspace(work):
    """Enable transparent compression only inside this new build directory."""
    if (not work.name.startswith("package-") or not work.is_dir()
            or work.resolve(strict=True).parent!=BUILD.resolve(strict=True)
            or work.is_symlink() or any(work.iterdir())):
        raise ValueError('Expected a new, empty package directory')
    command=Path(os.environ["SystemRoot"])/"System32"/"compact.exe"
    subprocess.run([str(command),"/C","/Q",str(work)],check=True,stdout=subprocess.DEVNULL)
    if not work.stat().st_file_attributes & 0x800:
        raise OSError("This drive does not support NTFS compression")


def assemble(work, source, reuse_worker, native):
    (work/'dist').mkdir()
    archive=work/'dist'/ARCHIVE
    with TemporaryDirectory(dir=work,prefix='freeze-') as scratch:
        stage=Path(scratch)
        freeze(ROOT/'DogSC.spec',stage)
        core=stage/'dist'/'DogSC'
        if reuse_worker:
            worker=BUILD/'speech'/'DogSCSpeech'
            copytree(worker,core/'DogSCSpeech')
        else:
            with TemporaryDirectory(dir=stage,prefix='worker-') as worker_dir:
                worker=Path(worker_dir)
                freeze(ROOT/'speech'/'DogSCSpeech.spec',worker)
                fresh=worker/'dist'/'DogSCSpeech'
                if (fresh.resolve(strict=True)!=fresh or core.resolve(strict=True)!=core or
                        not fresh.is_relative_to(stage) or not core.is_relative_to(stage)):
                    raise RuntimeError('Unexpected staging path')
                fresh.rename(core/'DogSCSpeech')
        print('Preparing speech runtime',flush=True)
        copytree(source,core/'models'/source.name)
        print('Verifying portable app',flush=True)
        expected=verify(core,native)
        print('Compressing',len(expected),'files',flush=True)
        with zipfile.ZipFile(archive,'x',compression=zipfile.ZIP_DEFLATED,compresslevel=5) as z:
            for rel in expected:
                z.write(core/rel,'DogSC/'+rel)
    print('Extracting and comparing all files',flush=True)
    check_archive(archive,expected,work,publish=True)
    return expected


def publish(work,output,expected,start):
    dist=work/'dist'
    archive=dist/ARCHIVE
    core=dist/'DogSC'
    if (dist.resolve(strict=True)!=dist or core.resolve(strict=True)!=core or
            archive.resolve(strict=True)!=archive or output.parent.resolve(strict=True)!=output.parent):
        raise RuntimeError('Unexpected release path')
    result=dict(version=VERSION,build=BUILD_NUMBER,archive=ARCHIVE,sha256=digest(archive),bytes=archive.stat().st_size,
                exe=digest(core/'DogSC.exe'),capture=digest(core/'_internal'/'capture'/'DogCapture.dll'),
                files=len(expected),seconds=round(monotonic()-start,2),destination=str(output))
    (work/'inventory.json').write_text(json.dumps(expected,indent=2,ensure_ascii=False),encoding='utf8')
    if output.exists() or output.is_symlink():
        raise FileExistsError(output)
    dist.rename(output)
    (work/'verification.json').write_text(json.dumps(result,indent=2),encoding='utf8')
    print(json.dumps(result,indent=2,ensure_ascii=False),flush=True)


def build(destination,reuse_worker=False,native=False,compact=False):
    if sys.platform!='win32' or sys.maxsize<=2**32:
        raise RuntimeError('Windows x64 Python is required')
    if destination.exists() or destination.is_symlink():
        raise FileExistsError(destination)
    if destination.parent.resolve()!=ROOT:
        raise ValueError('Build output must be an unused subdirectory of windows/')
    if not (ROOT/'capture'/'DogCapture.dll').is_file():
        raise FileNotFoundError('Run capture/build.ps1 first')
    if not (ROOT/'engine/recorder_core/DogSCCore.dll').is_file():
        raise FileNotFoundError('Build the native RecorderCore bridge with tools/native_core.py')
    BUILD.mkdir(exist_ok=True)
    if BUILD.resolve().parent!=ROOT:
        raise ValueError('Invalid build folder')
    source=model.FOLDER
    if not source.is_dir() and (ROOT/'release'/'DogSC'/'models'/source.name).is_dir():
        source=ROOT/'release'/'DogSC'/'models'/source.name
    if not source.is_dir():
        model.fetch()
    validate_model(source)
    work=Path(mkdtemp(prefix='package-',dir=BUILD))
    print('Work',work,flush=True)
    start=monotonic()
    if compact:
        compact_workspace(work)
    expected=assemble(work,source,reuse_worker,native)
    publish(work,destination,expected,start)


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--out',type=Path,default=ROOT/'release')
    parser.add_argument('--reuse-worker',action='store_true')
    parser.add_argument('--native',action='store_true')
    parser.add_argument('--compact',action='store_true',help="Use NTFS compression in the new package only")
    args=parser.parse_args()
    build(args.out.resolve(),args.reuse_worker,args.native,args.compact)
