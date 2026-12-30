# -*- mode: python ; coding: utf-8 -*-
"""Standalone, offline inference helper. Keep model.bin separate."""
from pathlib import Path
import importlib.metadata as metadata
import sys
from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs

source=Path(SPECPATH)
# Only the top-level lazy namespace is imported by faster_whisper.utils.
# This helper accepts a local model folder and has no repository operations.
# Exclude the optional Hugging Face clients, web projects and type-only imports.
hub=Path(metadata.distribution("huggingface_hub").locate_file("huggingface_hub"))
optional=["huggingface_hub."+p.stem for p in hub.iterdir()
          if p.stem not in ("__init__","__pycache__") and (p.is_dir() or p.suffix==".py")]
data=collect_data_files("faster_whisper",includes=["assets/*.onnx"])
data.append((str(Path(sys.base_prefix)/"LICENSE.txt"),"licenses/Python"))
for name in ("ctranslate2","faster-whisper","tokenizers","av","numpy","onnxruntime",
             "onnxruntime-directml","onnxruntime-gpu","huggingface_hub","tqdm","packaging",
             "filelock","pyyaml","typing_extensions","colorama","requests","certifi",
             "idna","urllib3","charset_normalizer","httpx","httpcore","sniffio","h11","anyio"):
    try:
        dist=metadata.distribution(name)
    except metadata.PackageNotFoundError:
        continue
    for item in dist.files or ():
        if item.name.upper().startswith(("LICENSE","NOTICE","COPYING","THIRDPARTYNOTICES")):
            if dist.locate_file(item).is_file():
                data.append((str(dist.locate_file(item)),"licenses/"+name))
a=Analysis([str(source/"whisper_worker.py")],pathex=[str(source)],
           binaries=collect_dynamic_libs("ctranslate2"),datas=data,
           hiddenimports=["ctranslate2._ext","ctranslate2.models","tokenizers","onnxruntime",
                          "onnxruntime.capi.onnxruntime_pybind11_state","av"],
           excludes=optional+["torch","torchaudio","torchvision","transformers","ctranslate2.converters",
                     "ctranslate2.specs","IPython","matplotlib","tkinter","scipy","hf_xet",
                     "mcp","fastapi","starlette","websockets","httpx","flask","pydantic_core","watchfiles",
                     "jedi","pygments","cryptography","win32","pywintypes","uvicorn","orjson","httpcore",
                     "PySide6","PyQt6","PyQt5","pandas","tensorflow","pytest","cv2","datasets",
                     "sklearn","keras","jax","numba","numexpr","sympy","sphinx","jupyter",
                     "nvidia","onnx","tensorflow_probability","onnxruntime.tools","pydantic",
                     "win32com","win32api","pythoncom","pythonnet","Pythonwin","clr",
                     "notebook","PIL","boto3","fsspec","awscli","tensorboard",
                     "openai","gradio","rich","opentelemetry","setuptools","pyreadline3","psutil"],
           hookspath=[],runtime_hooks=[],noarchive=False)
# Silero uses the ONNX Python extension's CPU provider. Standalone C API and
# DirectML SDK DLLs are not required by the Windows Python wheel's CPU path.
a.binaries=[entry for entry in a.binaries if Path(entry[0]).name.lower()
            not in {"directml.dll","onnxruntime.dll"}]
pyz=PYZ(a.pure)
exe=EXE(pyz,a.scripts,[],exclude_binaries=True,name="DogSCSpeech",console=True,
        strip=False,upx=False,bootloader_ignore_signals=False,debug=False)
coll=COLLECT(exe,a.binaries,a.datas,strip=False,upx=False,name="DogSCSpeech")

