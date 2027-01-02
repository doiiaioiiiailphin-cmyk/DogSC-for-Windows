# -*- mode: python ; coding: utf-8 -*-
from pathlib import Path
import importlib.metadata
import cv2
import runpy
import sys

root = Path(SPECPATH)
source = root.parent/'dogsc'
resources = source/'Resources'
# Use the same bounds for pinned shortcuts as for running Qt windows.
shell_image = runpy.run_path(str(root/'ui_app_icon.py'))['taskbar_image'](resources)
shell_icon = Path(workpath)/'DogSC-taskbar.png'
if not shell_image.save(str(shell_icon)):
    raise RuntimeError('Cannot prepare DogSC Windows icon')
files = [
    (str(Path(cv2.data.haarcascades)/'haarcascade_frontalface_alt2.xml'), 'cv2/data'),
    (str(resources/'AppIconMaster.png'), 'Resources'),
    (str(resources/'Support'/'AppreciationCode.jpg'), 'Resources/Support'),
    (str(resources/'Support'/'FolderArt'), 'Resources/Support/FolderArt'),
    (str(resources/'Support'/'TitleScenes'), 'Resources/Support/TitleScenes'),
    (str(resources/'en.lproj'/'Localizable.strings'), 'Resources/en.lproj'),
    (str(resources/'zh-Hans.lproj'/'Localizable.strings'), 'Resources/zh-Hans.lproj'),
    (str(resources/'Agent'), 'Resources/Agent'),
    (str(resources/'Fonts'), 'Resources/Fonts'),
    (str(root/'fonts'), 'fonts'),
    (str(resources/'Support'/'Soundtrack'/'Interaction'), 'Resources/Support/Soundtrack/Interaction'),
    (str(resources/'Support'/'Soundtrack'/'FeltKeys.pcm'), 'Resources/Support/Soundtrack'),
    *[(str(resources/'Support'/'Soundtrack'/name), 'Resources/Support/Soundtrack')
      for name in ('Drift.m4a','Glass.m4a','Sweep.m4a','NightRadio.m4a')],
    (str(root/'studio'/'glyphs.json'), 'studio'),
    (str(root/'studio'/'project_assets.json'), 'studio'),
    (str(root/'studio'/'inspector_assets.zip'), 'studio'),
    (str(root/'ui_motion.zip'), '.'),
    (str(root/'ui_lessons.zip'), '.'),
    (str(root/'ui_tour.zip'), '.'),
    (str(root/'studio'/'title_assets'), 'studio/title_assets'),
    (str(root/'engine'/'recorder_core'), 'engine/recorder_core'),
    (str(root/'engine'/'cursor_assets.zip'), 'engine'),
    (str(root/'studio'/'catalog.json'), 'studio'),
    (str(root/'studio'/'application_tools.json'), 'studio'),
    (str(root/'studio'/'mac_metrics.json'), 'studio'),
    (str(root/'studio'/'agent_metrics.json'), 'studio'),
    (str(root/'studio'/'agent_readouts.zip'), 'studio'),
    (str(root/'studio'/'assistant_meter.zip'), 'studio'),
    (str(root/'studio'/'attribute_surfaces.json'), 'studio'),
    (str(root/'studio'/'button_surfaces.zip'), 'studio'),
    (str(root/'recorder'/'opening'), 'recorder/opening'),
    (str(root/'recorder'/'viewfinder'), 'recorder/viewfinder'),
    (str(root/'speech'/'whisper_worker.py'), 'speech'),
    (str(root/'tools'/'licenses'), 'licenses'),
    (str(source/'LICENSE'), 'licenses/DogSC'),
    (str(Path(sys.base_prefix)/'LICENSE.txt'), 'licenses/Python'),
]
for library in ['PySide6','PySide6_Essentials','PySide6_Addons','shiboken6','av','numpy','opencv-python','pillow',
                'pywin32','charset-normalizer','packaging','certifi']:
    try:
        dist = importlib.metadata.distribution(library)
    except importlib.metadata.PackageNotFoundError:
        continue
    for item in dist.files or ():
        if item.name.upper().startswith(('LICENSE','COPYING','NOTICE','LGPL','GPL')) and item.suffix in ('.txt','.md','') and not item.name.startswith('LicenseRef-Qt-Commercial'):
            if dist.locate_file(item).is_file():
                extra = '' if '.dist-info' in item.parts[0] else '/' + item.parent.as_posix()
                files.append((str(dist.locate_file(item)), 'licenses/'+library+extra))
hidden=['PySide6.QtWebEngineCore','PySide6.QtWebEngineWidgets','PySide6.QtMultimedia',
        'PySide6.QtNetwork','av','cv2','numpy','PIL.ImageFont','PIL.ImageDraw','PIL.Image',
        'studio.assistant','studio.mcp_server','studio.diagnostics','speech']
for package in ['motion','formats']:
    if (root/package/'__init__.py').exists():
        hidden.append(package)
a = Analysis([str(root/'bootstrap.py')], pathex=[str(root)],
             binaries=[(str(root/'capture'/'DogCapture.dll'),'capture'),
                       (str(root/'engine'/'DogSCOptics.dll'),'engine')],
             datas=files, hiddenimports=hidden, hookspath=[], hooksconfig={},
             runtime_hooks=[], noarchive=False,
             excludes=['matplotlib','IPython','pytest','torch','torchvision','sympy','transformers',
                       'faster_whisper','ctranslate2','whisper','scipy','pandas','sklearn','jax','keras',
                       'PyQt6','PyQt5','PySide2','tkinter','notebook','tensorflow','onnxruntime','numba',
                       'soundfile','sphinx','boto3','wx','jupyter','opentelemetry',
                       'clr','clr_loader','pythonnet','win32com','Pythonwin','pythoncom','win32api',
                       'psutil','yaml','IPython','pyreadline3','pywin32_system32'])
# Keep the WebEngine runtime, without the 78 MB development inspector payload.
def needed(entry):
    name=Path(entry[0]).name.lower()
    if name.endswith('.debug.pak') or name.startswith('opencv_videoio_ffmpeg'):
        return False
    return True
a.datas=[entry for entry in a.datas if needed(entry)]
a.binaries=[entry for entry in a.binaries if needed(entry)]
pyz=PYZ(a.pure)
exe=EXE(pyz,a.scripts,[],exclude_binaries=True,name='DogSC',debug=False,
        bootloader_ignore_signals=False,strip=False,upx=False,console=False,
        disable_windowed_traceback=False,argv_emulation=False,target_arch=None,
        icon=str(shell_icon),manifest=str(root/'tools'/'app.manifest'),
        version=str(root/'tools'/'version.txt'))
coll=COLLECT(exe,a.binaries,a.datas,strip=False,upx=False,name='DogSC')
