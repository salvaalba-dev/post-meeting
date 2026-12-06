import sys,unittest,tempfile,json,importlib.util
from pathlib import Path
from types import SimpleNamespace
HERE=Path(__file__).parent
sys.path.insert(0,str(HERE))
import routing_common as c
if (HERE/'routing-catalog.json').exists():c.CATALOG=HERE/'routing-catalog.json'
def load(name,file):
    spec=importlib.util.spec_from_file_location(name,HERE/file);mod=importlib.util.module_from_spec(spec);spec.loader.exec_module(mod);return mod
r=load('route','resolve-route.py');f=load('fin','finalize-recording.py');w=load('order','meeting-order.py')
class RoutingTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name);self.mp4=self.root/'wrong-title_2026-11-27-09-00-00.mp4'
    def tearDown(self):self.tmp.cleanup()
    def write(self,suffix,doc):Path(str(self.mp4)+suffix).write_text(json.dumps(doc))
    def fake(self,args,**kw):self.args=args;return SimpleNamespace(returncode=0,stdout='secretaria\n')
    def test_metadata_exact_room_and_no_raw_department_authority(self):
        self.write('.jibri.json',{'meeting_url':'https://meet.example.org/exact-room','department':'finanzas'})
        self.assertEqual(r.resolve(self.mp4,'python','lookup',self.fake),'secretaria');self.assertEqual(self.args[-1],'room:exact-room')
    def test_override_priority(self):
        Path(str(self.mp4)+'.dept').write_text('almaponia');self.assertEqual(r.resolve(self.mp4,'python','lookup',self.fake),'almaponia')
    def test_invalid_explicit_metadata_blocks_fallback(self):
        self.write('.meta.json',{})
        with self.assertRaises(ValueError):r.resolve(self.mp4,'python','lookup',self.fake)
    def test_foreign_host_blocks_fallback(self):
        self.write('.jibri.json',{'meeting_url':'https://example.com/exact-room'})
        with self.assertRaises(ValueError):r.resolve(self.mp4,'python','lookup',self.fake)
    def test_missing_order_stays_hold(self):
        with self.assertRaises(ValueError):r.resolve(self.mp4,'python','lookup',lambda *a,**k:SimpleNamespace(returncode=0,stdout=''))
    def test_invalid_department_rejected(self):
        with self.assertRaises(ValueError):c.department('nodo_de_avila')
    def test_duplicate_json_rejected(self):
        with self.assertRaises(ValueError):c.decode_json(b'{"department":"proyectos","department":"secretaria"}')
    def test_room_mismatch_rejected(self):
        with self.assertRaises(ValueError):c.validate_order({'room':'wrong','department':'secretaria'},'exact-room')
    def test_metadata_preserved_before_mp4_and_retry(self):
        source=self.root/'session';source.mkdir();media=source/'test.mp4';media.write_bytes(b'fixture')
        data=b'{"meeting_url":"https://meet.example.org/exact-room"}';(source/'metadata.json').write_bytes(data);f.finalize(source,self.root)
        self.assertEqual((self.root/'test.mp4').read_bytes(),b'fixture');self.assertEqual((self.root/'test.mp4.jibri.json').read_bytes(),data);self.assertTrue((source/'metadata.json').exists());self.assertFalse(media.exists());f.finalize(source,self.root)
    def test_missing_metadata_retains_source(self):
        source=self.root/'session';source.mkdir();(source/'test.mp4').write_bytes(b'fixture')
        with self.assertRaises(OSError):f.finalize(source,self.root)
        self.assertTrue((source/'test.mp4').exists());self.assertFalse((self.root/'test.mp4').exists())
    def test_collision_never_overwrites(self):
        source=self.root/'session';source.mkdir();(source/'test.mp4').write_bytes(b'new');(source/'metadata.json').write_text('{}');(self.root/'test.mp4').write_bytes(b'old')
        with self.assertRaises(ValueError):f.finalize(source,self.root)
        self.assertEqual((self.root/'test.mp4').read_bytes(),b'old');self.assertTrue((source/'test.mp4').exists())
    def test_order_retry_and_conflict(self):
        order=dict(room='exact-room',title='Test',requester='test operator',department='secretaria',ordered_by='secretaria',created='2026-11-27T00:00:00+00:00')
        drive=SimpleNamespace(find=lambda room:{'id':'existing'},read_order=lambda fid:dict(order))
        self.assertEqual(w.save_order(order,drive),'existing')
        with self.assertRaises(ValueError):w.save_order(dict(order,department='almaponia'),drive)
    def test_duplicate_drive_order_rejected(self):
        drive=c.Drive.__new__(c.Drive);drive.request=lambda *a,**k:{'files':[{'id':'a'},{'id':'b'}]}
        with self.assertRaises(ValueError):drive.find('exact-room')
    def test_multipart_has_crlf(self):
        drive=c.Drive.__new__(c.Drive);drive.folder=lambda *a,**k:None
        def request(*a,**kw):
            self.assertIn(b'\r\nContent-Type:',kw['data']);self.assertNotIn(b'\\r\\n',kw['data']);return {'id':'test'}
        drive.request=request;drive.create({'room':'exact-room','department':'secretaria'})
if __name__=='__main__':unittest.main(verbosity=1)
