"""Fetch a pinned multilingual model, independently verifying every file."""
from __future__ import annotations

import hashlib
from pathlib import Path
import subprocess
import tempfile
from urllib.parse import quote

ROOT=Path(__file__).resolve().parents[1]
FOLDER=ROOT/'.build'/'models'/'faster-whisper-small'
REVISION='536b0662742c02347bc0e980a01041f333bce120'
BASE='https://huggingface.co/Systran/faster-whisper-small/resolve/'+REVISION+'/'
# The binary uses Hugging Face LFS SHA-256. Small files use Git blob checksums.
FILES={
    'README.md': (1998,'16511f6106ead2fbc3a1480957a217c2661a5a98'),
    'config.json':(2370,'e5047537059bd8f182d9ca64c470201585015187'),
    'tokenizer.json':(2203239,'7818adb6de9fa3064d3ff81226fdd675be1f6344'),
    'vocabulary.txt':(459861,'c9074644d9d1205686f16d411564729461324b75'),
    'model.bin': (483546902,'3e305921506d8872816023e4c273e75d2419fb89b24da97b4fe7bce14170d671'),
}


def verify(path,size,expected):
    if not path.is_file() or path.stat().st_size!=size:
        return False
    with path.open('rb') as h:
        if len(expected)==64:
            got=hashlib.file_digest(h,'sha256').hexdigest()
        else:
            got=hashlib.sha1(f'blob {size}\0'.encode()+h.read()).hexdigest()
    return got==expected


def fetch():
    FOLDER.mkdir(parents=True,exist_ok=True)
    for name,(size,digest) in FILES.items():
        out=FOLDER/name
        if not verify(out,size,digest):
            if out.exists():
                raise FileExistsError(str(out))
            with tempfile.TemporaryDirectory(dir=FOLDER) as temp:
                part=Path(temp)/name
                subprocess.run(['curl.exe','--fail','--location','--silent','--show-error',
                                '--proto','=https','--proto-redir','=https','--max-redirs','6',
                                '--max-filesize',str(size),'--max-time','720','--connect-timeout','18',
                                '--speed-time','40','--speed-limit','8192','--retry','2','--output',
                                str(part),BASE+quote(name)],check=True)
                if not verify(part,size,digest):
                    raise OSError(f'Checksum mismatch for {name}')
                part.rename(out)
        print(name,size,'OK',flush=True)


if __name__=='__main__':
    fetch()
