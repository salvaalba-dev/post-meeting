#!/usr/bin/env python3
"""Create and verify an explicit order before invitation. Never sends messages."""
import argparse,datetime,fcntl,hashlib,json,sys
from pathlib import Path
from routing_common import Drive,RoutingError,FIELDS,validate_order

def save_order(order,drive):
    found=drive.find(order['room'])
    if found:
        old=validate_order(drive.read_order(found['id']),order['room'],full=True)
        if any(old[k]!=order[k] for k in FIELDS if k!='created'): raise RoutingError('existing-order-conflict')
        return found['id']
    result=drive.create(order)
    found=drive.find(order['room'])
    if not found or found['id']!=result['id']: raise RoutingError('created-order-not-unique')
    verified=validate_order(drive.read_order(result['id']),order['room'],full=True)
    if any(verified[k]!=order[k] for k in FIELDS): raise RoutingError('order-readback-mismatch')
    return result['id']

def main():
    p=argparse.ArgumentParser(description=__doc__)
    for key in ('room','title','requester','department','ordered-by'): p.add_argument('--'+key,required=True)
    p.add_argument('--dry-run',action='store_true')
    a=p.parse_args()
    order={'room':a.room,'title':a.title,'requester':a.requester,'department':a.department,'ordered_by':a.ordered_by,'created':datetime.datetime.now(datetime.timezone.utc).isoformat()}
    validate_order(order,a.room,full=True)
    if a.dry_run:
        print('[dry-run] explicit order validated; no Drive writes or notifications');return
    lockdir=Path.home()/'.cache/au-meeting-orders';lockdir.mkdir(parents=True,exist_ok=True,mode=0o700)
    with (lockdir/(hashlib.sha256(a.room.encode()).hexdigest()+'.lock')).open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        fid=save_order(order,Drive(writer=True))
    print('ORDER_VERIFIED '+fid+' department='+a.department)
if __name__=='__main__':
    try: main()
    except Exception as exc:
        print('ERROR order: '+(str(exc) if isinstance(exc,RoutingError) else 'Drive-or-credentials-unavailable')+'; invitation not sent',file=sys.stderr)
        sys.exit(2)
