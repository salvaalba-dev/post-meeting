#!/usr/bin/python3
"""Use only runtime-owned trusted private conversation metadata for defaults."""
import argparse, os, re, sys, json
from pathlib import Path
import yaml
sys.path.insert(0, "/opt/post-meeting/releases/phantommeet-f38cf87/phantommeet/src")
from phantommeet.request_defaults import resolve_request, RequestContextError

def npub(value):
    alphabet="qpzry9x8gf2tvdw0s3jn54khce6mua7l"
    acc=bits=0; data=[]
    for byte in bytes.fromhex(value):
        acc=(acc<<8)|byte; bits+=8
        while bits>=5:
            bits-=5; data.append((acc>>bits)&31)
    if bits: data.append((acc<<(5-bits))&31)
    values=[ord(c)>>5 for c in "npub"]+[0]+[ord(c)&31 for c in "npub"]+data+[0]*6
    chk=1
    for v in values:
        top=chk>>25; chk=((chk&0x1ffffff)<<5)^v
        for i,g in enumerate((0x3b6a57b2,0x26508e6d,0x1ea119fa,0x3d4233dd,0x2a1462b3)):
            if (top>>i)&1: chk^=g
    chk^=1
    return "npub1"+"".join(alphabet[v] for v in data+[(chk>>(5*(5-i)))&31 for i in range(6)])

def verified_context(env):
    if env.get("PHANTOMBOT_TRUSTED")!="1" or not env.get("PHANTOMBOT_TURN_ID") or not env.get("PHANTOMBOT_PERSONA"):
        return "", ""
    conv=env.get("PHANTOMBOT_CONVERSATION", "")
    if re.fullmatch(r"telegram:[1-9][0-9]*",conv):
        return "telegram",conv.split(":",1)[1]
    if re.fullmatch(r"phantomchat:[a-f0-9]{64}",conv):
        return "nostr",npub(conv.split(":",1)[1])
    return "", ""

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--org",required=True)
    for n in ("title","requester","department","sender-channel","sender-id"):
        p.add_argument("--"+n,default="")
    a=p.parse_args()
    channel,sender=verified_context(os.environ)
    if (a.sender_channel or a.sender_id) and (a.sender_channel,a.sender_id)!=(channel,sender):
        raise RequestContextError("sender arguments do not match verified runtime context")
    if not a.requester and not sender:
        raise RequestContextError("verified private sender unavailable; ask for an explicit requester (group ids are not people)")
    org=yaml.safe_load(Path(a.org).read_text())
    catalog=json.loads(Path("/opt/post-meeting/routing-catalog.json").read_text())["departments"]
    by_id={row["id"]:row for row in org["departments"]}
    org["departments"]=[by_id.get(key,{"id":key,"name":key}) for key in catalog]
    requester,dept=resolve_request(org, title=a.title,requester=a.requester,department=a.department,sender_channel=channel,sender_id=sender)
    sys.stdout.buffer.write((requester+"\n"+dept+"\n").encode())

if __name__=="__main__":
    try: main()
    except (RequestContextError,OSError,ValueError,yaml.YAMLError) as exc:
        print("error: meeting context unresolved: "+(str(exc) if isinstance(exc,RequestContextError) else "org source unavailable"),file=sys.stderr)
        sys.exit(2)
