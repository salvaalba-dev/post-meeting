#!/usr/bin/env python3
"""Publish an MP4 only after preserving raw Jibri metadata. No STT invocation."""
import os,sys,tempfile
from pathlib import Path
from routing_common import read_json,RoutingError

def publish_metadata(target,data):
    if target.exists():
        if target.is_symlink() or target.read_bytes()!=data: raise RoutingError('metadata-collision')
        return
    fd,tmp=tempfile.mkstemp(prefix='.jibri-',dir=target.parent)
    try:
        with os.fdopen(fd,'wb') as stream:
            stream.write(data);stream.flush();os.fsync(stream.fileno())
        os.chmod(tmp,0o644)
        os.link(tmp,target)
    finally: os.unlink(tmp)

def finalize(source,root=Path('/var/recordings')):
    root=root.resolve();original=Path(source)
    if original.is_symlink(): raise RoutingError('invalid-recording-directory')
    source=original.resolve(strict=True)
    if source==root or source.parent!=root: raise RoutingError('recording-directory-outside-root')
    mp4s=sorted(source.glob('*.mp4'))
    if not mp4s: return
    metadata=source/'metadata.json'
    if metadata.is_symlink(): raise RoutingError('invalid-metadata-file')
    read_json(metadata);data=metadata.read_bytes()
    for mp4 in mp4s:
        if mp4.is_symlink() or not mp4.is_file(): raise RoutingError('invalid-recording-file')
        target=root/mp4.name
        if target.exists(): raise RoutingError('recording-name-collision')
        publish_metadata(Path(str(target)+'.jibri.json'),data)
        os.link(mp4,target);mp4.unlink()
        print('PUBLISHED '+mp4.name+' metadata='+mp4.name+'.jibri.json',flush=True)
if __name__=='__main__':
    try: finalize(sys.argv[1])
    except Exception as exc:
        print('HOLD finalize: '+(str(exc) if isinstance(exc,RoutingError) else 'metadata-or-file-operation-failed'),file=sys.stderr)
        sys.exit(1)
