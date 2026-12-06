"""Explicit meeting order routing. No title inference or default destination."""
import json, os, re, urllib.parse, urllib.request, uuid
from pathlib import Path
CATALOG = Path(os.environ.get('ROUTING_CATALOG') or Path(__file__).resolve().parent / 'routing-catalog.json')
MEETING_HOST = os.environ.get('MEETING_HOST', 'meet.example.org')
FIELDS = ('room','title','requester','department','ordered_by','created')
class RoutingError(ValueError): pass

def unique(pairs):
    out = {}
    for k,v in pairs:
        if k in out: raise RoutingError('duplicate-json-key')
        out[k] = v
    return out

def decode_json(data):
    if len(data) > 65536: raise RoutingError('metadata-too-large')
    value = json.loads(data.decode('utf-8'), object_pairs_hook=unique)
    if not isinstance(value, dict): raise RoutingError('invalid-json-object')
    return value

def read_json(path):
    with open(path,'rb') as stream: return decode_json(stream.read(65537))

def room_name(value):
    if not isinstance(value,str) or not re.fullmatch(r'[a-z0-9][a-z0-9_-]{0,199}', value): raise RoutingError('invalid-room')
    return value

def room_from_url(value):
    if not isinstance(value,str): raise RoutingError('meeting-url-required')
    u = urllib.parse.urlsplit(value)
    if u.scheme != 'https' or u.hostname != MEETING_HOST or u.port not in (None,443) or u.username or u.password or u.query or u.fragment: raise RoutingError('invalid-meeting-url')
    return room_name(urllib.parse.unquote(u.path.lstrip('/')))

def catalog(): return read_json(CATALOG)

def department(value):
    if not isinstance(value,str) or not re.fullmatch(r'[a-z][a-z0-9_-]{0,63}',value): raise RoutingError('invalid-department')
    if value not in catalog()['departments']: raise RoutingError('department-not-configured-in-both-maps')
    return value

def validate_order(doc,room,full=False):
    room_name(room)
    if doc.get('room') != room: raise RoutingError('order-room-mismatch')
    department(doc.get('department'))
    if full:
        for k in FIELDS:
            v=doc.get(k)
            if not isinstance(v,str) or not v.strip() or len(v)>1000 or any(ord(c)<32 for c in v): raise RoutingError('order-field-required:'+k)
        from datetime import datetime
        created=datetime.fromisoformat(doc['created'].replace('Z','+00:00'))
        if created.tzinfo is None: raise RoutingError('created-timezone-required')
    return doc

class Drive:
    def __init__(self, writer=False):
        import google.oauth2.service_account as sa
        import google.auth.transport.requests as tr
        if writer and os.geteuid()!=0:
            key=os.environ.get('GOOGLE_APPLICATION_CREDENTIALS','/etc/post-meeting/google-service-account.json')
            subject=os.environ.get('GOOGLE_WORKSPACE_SUBJECT','secretaria@example.org')
        else:
            key='/opt/whisper-transcribe/google-service-account.json'
            subject='secretaria@example.org'
        scopes=['https://www.googleapis.com/auth/drive' if writer else 'https://www.googleapis.com/auth/drive.readonly']
        self.creds=sa.Credentials.from_service_account_file(key,scopes=scopes,subject=subject)
        self.creds.refresh(tr.Request())
    def request(self,path,params=None,data=None,content_type=None,method='GET',upload=False,raw=False):
        base='https://www.googleapis.com/'+('upload/drive/v3/' if upload else 'drive/v3/')
        params=dict(params or {});params['supportsAllDrives']='true'
        headers={'Authorization':'Bearer '+self.creds.token}
        if content_type: headers['Content-Type']=content_type
        req=urllib.request.Request(base+path+'?'+urllib.parse.urlencode(params),data=data,headers=headers,method=method)
        with urllib.request.urlopen(req,timeout=25) as response: body=response.read(65537)
        return body if raw else decode_json(body)
    def folder(self,fid,write=False):
        doc=self.request('files/'+fid,{'fields':'id,name,mimeType,trashed,capabilities(canAddChildren)'})
        if doc.get('trashed') or doc.get('mimeType')!='application/vnd.google-apps.folder': raise RoutingError('invalid-drive-folder')
        if write and not doc.get('capabilities',{}).get('canAddChildren'): raise RoutingError('drive-folder-not-writable')
        return doc
    def find(self,room):
        folder=catalog()['orders_folder'];room_name(room)
        result=self.request('files',{'q':"name='%s.json' and '%s' in parents and trashed=false"%(room,folder),'fields':'nextPageToken,incompleteSearch,files(id,name,mimeType)','includeItemsFromAllDrives':'true','pageSize':100})
        files=result.get('files',[])
        if result.get('incompleteSearch'): raise RoutingError('incomplete-order-search')
        if result.get('nextPageToken') or len(files)>1: raise RoutingError('ambiguous-order')
        return files[0] if files else None
    def read_order(self,fid): return decode_json(self.request('files/'+fid,{'alt':'media'},raw=True))
    def create(self,order):
        self.folder(catalog()['orders_folder'],write=True)
        self.folder(catalog()['departments'][order['department']],write=True)
        boundary='au_'+uuid.uuid4().hex
        meta={'name':order['room']+'.json','mimeType':'application/json','parents':[catalog()['orders_folder']]}
        body=(('--'+boundary+'\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n').encode()+json.dumps(meta).encode()+('\r\n--'+boundary+'\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n').encode()+json.dumps(order,ensure_ascii=False).encode()+('\r\n--'+boundary+'--\r\n').encode())
        return self.request('files',{'uploadType':'multipart','fields':'id,name'},data=body,content_type='multipart/related; boundary='+boundary,method='POST',upload=True)
