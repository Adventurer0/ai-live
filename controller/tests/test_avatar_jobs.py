"""形象生成只使用临时文件夹及引擎回执样本。"""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from ctl import avatars


class AvatarJobs(unittest.TestCase):
    def test_tasks_use_engine_progress_and_keep_errors_but_drop_callback(self):
        task = dict(task_id="1", status="running", progress=0, notify_url="https://example.invalid")
        for reply in ([task], {"data": [task]}, {"tasks": [task]}, {"code": 0, "data": {"tasks": [task]}}):
            with patch.object(avatars, "_engine_json", return_value=reply):
                self.assertEqual(avatars.list_tasks("http://test"), [{"task_id":"1","status":"running","progress":0}])
        with patch.object(avatars, "_engine_json", return_value={"data":{"tasks":[]}}):
            self.assertEqual(avatars.list_tasks("http://test"), [])
        for response in ({"code":-1,"msg":"拒绝"}, {"data":None}, {"tasks":"invalid"}):
            with patch.object(avatars, "_engine_json", return_value=response), self.assertRaises(ValueError):
                avatars.list_tasks("http://test")

    def test_failed_submission_is_not_success_on_http_200(self):
        with patch.object(avatars.urllib.request, "urlopen") as mock:
            mock.return_value.__enter__.return_value.read.return_value=b'{"code":-1,"msg":"missing detector"}'
            with self.assertRaisesRegex(ValueError, "missing detector"):
                avatars.generate("http://test", b"body", "multipart/form-data")
            mock.return_value.__enter__.return_value.read.return_value=b'{"code":0,"data":{"task_id":"abc"}}'
            self.assertEqual(avatars.generate("http://test", b"body", "multipart/form-data")["data"]["task_id"], "abc")

    def test_local_model_notice_and_incomplete_avatar(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root / "data/avatars"
            with patch.object(avatars, "AVATAR_ROOT", folder), patch.object(avatars, "SELECT_FILE", root / "selected"):
                (folder / "one/full_imgs").mkdir(parents=True)
                (folder / "one/full_imgs/0.png").touch()
                with self.assertRaisesRegex(ValueError, "未生成完整"):
                    avatars.select("one")
                self.assertFalse(avatars.SELECT_FILE.exists())
                (folder / "one/coords.pkl").touch()
                self.assertEqual(avatars.select("one"), "one")
                (root / "_internal/avatars/wav2lip").mkdir(parents=True)
                (root / "app.exe").touch()
                (root / "models").mkdir()
                (root / "models/wav2lip.pth").touch()
                self.assertIn("musetalk", avatars.generation_limits("http://127.0.0.1:8010"))
                self.assertFalse(avatars.generation_limits("http://external:8010"))
                (root / "models/musetalk").mkdir()
                self.assertFalse(avatars.generation_limits("http://127.0.0.1:8010"))
