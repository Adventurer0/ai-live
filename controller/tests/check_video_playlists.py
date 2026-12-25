"""本机视频解码集成测试。只用临时纯色无音轨片段和独立内存，不连接直播程序或微信。"""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
with patch.dict(os.environ, CTL_TOKEN="offline-only"):
    from ctl import links, scenery


def sample(path, color):
    subprocess.run([str(scenery.FFMPEG), "-nostdin", "-v", "error", "-f", "lavfi", "-i",
                    "color=c=" + color + ":s=80x120:d=0.48:r=25", "-pix_fmt", "yuv420p",
                    "-an", "-c:v", "mpeg4", "-threads", "1", str(path)], check=True, timeout=12,
                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


class FilmTest(unittest.TestCase):
    def test_actual_rotation_frame_content_switch_and_bad_media(self):
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (tmp / "子目录").mkdir()
        sample(tmp / "后拍.mp4", "red")
        sample(tmp / "子目录/前拍.mp4", "blue")
        sample(tmp / "另一款.mp4", "lime")
        (tmp / "坏片.mp4").write_bytes(b"invalid video")
        products = {sku: {"name": sku} for sku in ("A", "B", "C", "D")}
        cfg = scenery.validate_video(dict(links.DEFAULT["video"], enabled=True, folder=str(tmp),
            playlists={"A": ["子目录/前拍.mp4", "坏片.mp4", "后拍.mp4"],
                       "B": ["另一款.mp4"], "C": ["不存在.mp4"], "D": []}))
        out = scenery.Background()
        self.addCleanup(out.stop)
        out.configure(cfg, products)

        def wait_clip(name, channel):
            until = time.monotonic() + 6
            while time.monotonic() < until:
                with out.lock:
                    if out.phase == "playing" and out.clip == name:
                        bgr = list(out.buffer[scenery.OFFSET:scenery.OFFSET + 3])
                        self.assertGreater(bgr[channel], 220)
                        self.assertLess(sum(bgr) - bgr[channel], 20)
                        return
                time.sleep(.01)
            self.fail(f"未切到 {name}，最后状态 {out.status()}")

        generation = out.select("A")
        wait_clip("前拍.mp4", 0)
        self.assertEqual(generation, out.select("A"))
        wait_clip("后拍.mp4", 2)
        self.assertEqual(out.status()["bad"], 1)
        wait_clip("前拍.mp4", 0)
        self.assertNotEqual(generation, out.select("B"))
        wait_clip("另一款.mp4", 1)
        for target in ("C", "D"):
            out.select(target)
            with out.lock:
                self.assertEqual(out.phase, "neutral")
                self.assertEqual(out.buffer[scenery.OFFSET:], scenery.NEUTRAL)
        self.assertIn("-an", scenery.decoder_args(tmp / "后拍.mp4", False))
        self.assertFalse(out.status()["ready"], "没有连接真实画面接收端时不能报告已显示")


if __name__ == "__main__":
    unittest.main()
