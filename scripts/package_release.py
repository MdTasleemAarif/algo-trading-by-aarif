#!/usr/bin/env python3
"""Create a source-only release ZIP with a checksum manifest and no state/secrets."""
from __future__ import annotations
import argparse
import hashlib
from pathlib import Path
import zipfile

ROOT = Path(__file__).resolve().parents[1]
EXCLUDED = {'node_modules','.next','dist','__pycache__','.git','.pytest_cache','data','backups','test-results','playwright-report'}


def eligible(path: Path) -> bool:
    rel = path.relative_to(ROOT)
    if not path.is_file() or path.is_symlink() or path.name == 'MANIFEST.sha256':
        return False
    if any(part in EXCLUDED or part.startswith('.venv') for part in rel.parts):
        return False
    if path.name.startswith('.env') and path.name != '.env.example':
        return False
    return not (path.suffix in {'.pyc','.log','.tsbuildinfo','.db','.sqlite','.zip','.dump','.enc','.fernet','.pem','.key'} or path.name.endswith(('.db-wal','.db-shm')))


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--output',required=True)
    args=parser.parse_args()
    output=Path(args.output).resolve()
    output.parent.mkdir(parents=True,exist_ok=True)
    files=sorted(p for p in ROOT.rglob('*') if eligible(p))
    manifest=[]
    with zipfile.ZipFile(output,'w',compression=zipfile.ZIP_DEFLATED,compresslevel=9) as archive:
        for path in files:
            relative=path.relative_to(ROOT).as_posix()
            data=path.read_bytes()
            manifest.append(hashlib.sha256(data).hexdigest()+'  '+relative)
            info=zipfile.ZipInfo(ROOT.name+'/'+relative,(2026,10,24,0,0,0))
            info.compress_type=zipfile.ZIP_DEFLATED
            info.external_attr=(0o755 if path.suffix=='.sh' else 0o644)<<16
            archive.writestr(info,data)
        archive.writestr(ROOT.name+'/MANIFEST.sha256','\n'.join(manifest)+'\n')
    with zipfile.ZipFile(output) as archive:
        assert archive.testzip() is None
        for line in archive.read(ROOT.name+'/MANIFEST.sha256').decode().splitlines():
            digest,name=line.split('  ',1)
            assert hashlib.sha256(archive.read(ROOT.name+'/'+name)).hexdigest()==digest
    print('Archive:',output)
    print('Source files:',len(files))
    print('Bytes:',output.stat().st_size)
    print('SHA256:',hashlib.sha256(output.read_bytes()).hexdigest())


if __name__=='__main__':
    main()
