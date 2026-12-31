"""只打包临时目录内的占位文件，检查归档边界与解压后的文件。"""
import ast
from contextlib import redirect_stdout
import io
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import build_release as release

SEVEN = shutil.which("7z") or r"C:\Program Files\7-Zip\7z.exe"


class ReleaseTest(unittest.TestCase):
    def test_controller_imports_are_included(self):
        # 只检查发布模块用到的本地依赖，避免把废弃的屏幕采集等工具重新打包。
        modules = {Path(item).stem for item in release.SOURCE if item.startswith("controller/ctl/")}
        root = Path(__file__).resolve().parents[1] / "ctl"
        for module in modules:
            tree = ast.parse((root / (module + ".py")).read_text("utf-8-sig"))
            for stmt in ast.walk(tree):
                if isinstance(stmt, ast.ImportFrom) and stmt.level == 1:
                    local = {stmt.module.split(".")[0]} if stmt.module else {alias.name for alias in stmt.names}
                    self.assertFalse(local - modules, f"{module} missing {local - modules}")
        self.assertNotIn("screen_ocr", modules)

    def setUp(self):
        parent = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.source = parent / "project"
        self.deploy = parent / "runtime copy"
        self.out = parent / "packages"
        self.marker = b"EXCLUDED-FIXTURE"

        def create(root, name, data=b"fixture"):
            p = root / name
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(data)

        for path in (*release.SOURCE, "controller/tools/ffmpeg.exe"):
            create(self.source, path)
        for path in release.RUNTIME:
            create(self.deploy, path)
        for path in release.TREES:
            create(self.deploy, path + "/required.dll")
            for extra in ["/debug.log", "/test.db-wal", "/operator-password.txt", "/.env", "/__pycache__/a.pyc"]:
                create(self.deploy, path + extra, self.marker)
        for path in ["controller/data/operator-password.txt", "controller/data/controller.db", ".git/config",
                     "controller/data/screen/shot.png", ".tmp/backup.txt", "controller/tools/.gec.txt",
                     "controller/logs/stderr.txt", "controller/state/private.json"]:
            create(self.source, path, self.marker)
        for path in [release.LIVE + "/data/custom_config.json", release.LIVE + "/config.yaml",
                     release.LEGACY + "/data/livestream.db", release.LIVE + "/data/avatars/example/sample.mp4"]:
            create(self.deploy, path, self.marker)
        create(self.deploy, release.LIVE + "/data/avatars/example/full_imgs/00000000.png")
        create(parent, "private.txt", self.marker)
        text = "def _choice(*args): pass\n" + release.ANCHOR + "\n'--transport','virtualcam']\ninstall_av_sync()\n"
        create(self.deploy, "tools/local_engine.py", release._bootstrap(text.encode(), self.source / "controller/data"))

    def test_file_plan_uses_approved_paths_and_never_writes_output(self):
        with redirect_stdout(io.StringIO()):
            release.build(self.source, self.deploy, self.out, Path(SEVEN), plan=True)
        self.assertFalse(self.out.exists())
        files = release.manifest(self.source, self.deploy)
        self.assertIn("tools/av_sync.py", files)
        self.assertIn("安装说明.md", files)
        self.assertIn(release.LIVE + "/data/avatars/example/full_imgs/00000000.png", files)
        self.assertNotIn(release.MARKER.encode(), files["tools/local_engine.py"])
        for file in files.values():
            self.assertNotIn(self.marker, file if isinstance(file, bytes) else file.read_bytes())

    def test_studio_does_not_depend_on_legacy_backend(self):
        legacy = self.deploy / release.LEGACY
        legacy.rename(self.deploy / "unused")
        files = release.manifest(self.source, self.deploy, include_legacy=False)
        self.assertIn("controller/ctl/installed.py", files)
        self.assertIn("tools/LocalEngine.exe", files)
        self.assertFalse(any(k.startswith(release.LEGACY + "/") for k in files))

    def test_rejects_drive_root_nested_output_and_path_traversal(self):
        for base, dest in [(self.source, self.source / "bad"), (self.source, self.deploy / "bad"),
                           (Path(self.source.anchor), self.out)]:
            with self.assertRaises(ValueError):
                release.build(base, self.deploy, dest, Path(SEVEN), plan=True)
        with self.assertRaises(ValueError):
            release.checked(self.source, "../private.txt")

    @unittest.skipUnless(Path(SEVEN).is_file(), "需要 7-Zip")
    def test_extract_and_compare_both_archive_types(self):
        for runtime in (None, self.deploy):
            with redirect_stdout(io.StringIO()):
                target = release.build(self.source, runtime, self.out, Path(SEVEN))
            extracted = self.out / (target.stem + "-extracted")
            subprocess.run([SEVEN, "x", str(target), "-o" + str(extracted)], check=True, stdout=subprocess.DEVNULL)
            expected = release.manifest(self.source, runtime)
            actual = {p.relative_to(extracted).as_posix(): p.read_bytes() for p in extracted.rglob("*") if p.is_file()}
            self.assertEqual(set(actual), set(expected))
            for name, item in expected.items():
                self.assertEqual(actual[name], item if isinstance(item, bytes) else item.read_bytes())


if __name__ == "__main__":
    unittest.main()
