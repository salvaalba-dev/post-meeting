#!/usr/bin/env python3
"""Return only a department from a unique, explicit room order."""
import re,sys
from routing_common import Drive,RoutingError,room_name,validate_order

def main():
    key=sys.argv[1]
    room=room_name(key[5:] if key.startswith('room:') else re.sub(r'_\d{4}-\d{2}-\d{2}-\d{2}-\d{2}-\d{2}$','',key))
    drive=Drive();found=drive.find(room)
    if found: print(validate_order(drive.read_order(found['id']),room)['department'])
if __name__=='__main__':
    try: main()
    except Exception:
        print('HOLD order lookup: unavailable-or-invalid-explicit-order',file=sys.stderr)
        sys.exit(2)
