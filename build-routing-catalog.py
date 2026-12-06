#!/usr/bin/env python3
from pathlib import Path
import os,json,subprocess,tempfile
from routing_common import Drive,catalog
assert os.geteuid()==0
raw=subprocess.check_output(['bash','-c','. /opt/post-meeting/config; printf "%s\n===MAP===\n%s" "$DEPT_MAP" "$DEPT_INBOX_MAP"'],text=True)
a,b=raw.split('\n===MAP===\n')
m={x.split(':',1)[0].strip():x.split(':',1)[1].strip() for x in a.splitlines() if ':' in x}
i={x.split(':',1)[0].strip():x.split(':',1)[1].split('|')[0].strip() for x in b.splitlines() if ':' in x}
new={'orders_folder':catalog()['orders_folder'],'departments':{d:i[d] for d in sorted(m.keys()&i.keys()) if m[d] and i[d]}}
drive=Drive(writer=True);drive.folder(new['orders_folder'],write=True)
for fid in set(new['departments'].values()):drive.folder(fid,write=True)
target=Path('/opt/post-meeting/routing-catalog.json');fd,tmp=tempfile.mkstemp(dir=target.parent,prefix='.catalog-')
with os.fdopen(fd,'w') as out:json.dump(new,out,indent=2);out.flush();os.fsync(out.fileno())
os.chmod(tmp,0o644);os.replace(tmp,target)
print('CATALOG_VERIFIED',','.join(new['departments']))
