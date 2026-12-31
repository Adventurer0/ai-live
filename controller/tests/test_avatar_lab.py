"""Local model lab tests. Run a synthetic worker and never touch a real GPU or profile."""
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from ctl import avatar_lab as lab


class Trial(unittest.TestCase):
    def setUp(self):
        base=Path(self.enterContext(tempfile.TemporaryDirectory()))
        worker=base/"worker.py"
        worker.write_text("""import sys,json,time
from pathlib import Path
path=Path(sys.argv[1])
print(json.dumps({'progress':45,'message':'training'}),flush=True)
if sys.argv[2]=='ultralight':
    time.sleep(30)
elif sys.argv[2]=='musetalk15':
    print(json.dumps({'progress':0,'message':'failed model','error':True}))
    sys.exit(1)
(path/'preview.mp4').write_bytes(b'mock MP4')
print(json.dumps({'progress':100,'message':'done','frames':12}))
""",encoding="utf8")
        for obj,k,v in ((lab.store,"DATA",base),(lab,"PYTHON",Path(sys.executable)),(lab,"WORKER",worker),
                        (lab,"capabilities",lambda:dict.fromkeys(lab.MODELS,True)),(lab.tts,"ffmpeg",lambda:"fake")):
            self.enterContext(patch.object(obj,k,v))
        self.addCleanup(lab.close)

    def wait(self,ident,status):
        for _ in range(150):
            row=lab._read(ident)
            if row["status"]==status and (status=="running" or ident not in lab._jobs):
                return row
            time.sleep(.03)
        self.fail(str(row))

    def test_form_preserves_binary_content_and_rejects_unknowns(self):
        binary=b"\xff\x01\r\nbytes\r\n"
        raw=(b'--ok\r\nContent-Disposition: form-data; name="model"\r\n\r\nfeathertalk\r\n'
             b'--ok\r\nContent-Disposition: form-data; name="source"; filename="../bad"\r\nContent-Type: video/mp4\r\n\r\n'
             +binary+b"\r\n--ok--\r\n")
        form='multipart/form-data; boundary=ok'
        parsed=lab.parts(raw,form)
        self.assertEqual(bytes(parsed["source"]),binary)
        self.assertEqual(parsed["model"],"feathertalk")
        for data in (raw[:-5],raw.replace(b'"source"',b'"model"'),raw.replace(b'"source"',b'"path"')):
            with self.assertRaises(ValueError):
                lab.parts(data,form)

    def test_success_reuse_and_delete(self):
        ident=lab.submit(dict(model="feathertalk",source=b"video",name="试验 1"))["id"]
        self.assertEqual(self.wait(ident,"completed")["frames"],12)
        self.assertEqual(lab.preview(ident).read_bytes(),b"mock MP4")
        second=lab.submit(dict(model="feathertalk",base=ident,drive=b"voice"))["id"]
        self.wait(second,"completed")
        self.assertEqual(len(lab.history()["jobs"]),2)
        with self.assertRaises(ValueError):
            lab.change(dict(action="delete",id=ident,confirmed=True))
        for item in (second,ident):
            lab.change(dict(action="delete",id=item,confirmed=True))
        self.assertEqual(lab.history()["jobs"],[])

    def test_failure_cancel_and_validation(self):
        for data in (dict(model="other"),dict(model="musetalk15",base="../"),
                     dict(model="ultralight",source=b"x",epochs=0),dict(model="feathertalk")):
            with self.assertRaises(ValueError):
                lab.submit(data)
        first=lab.submit(dict(model="musetalk15",source=b"mock"))["id"]
        self.assertEqual(self.wait(first,"failed")["message"],"failed model")
        with self.assertRaises(ValueError):
            lab.preview(first)
        second=lab.submit(dict(model="ultralight",source=b"mock"))["id"]
        self.wait(second,"running")
        with self.assertRaises(ValueError):
            lab.submit(dict(model="ultralight",source=b"x"))
        lab.change(dict(action="cancel",id=second))
        self.wait(second,"canceled")
        with self.assertRaises(ValueError):
            lab.folder("../secret")
