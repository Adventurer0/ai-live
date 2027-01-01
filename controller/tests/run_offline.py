"""复制最小控制器到临时目录，用假引擎和合成 WAV 运行回归，不读取部署数据库。"""
import argparse
from datetime import datetime, timedelta, timezone
import json
from contextlib import closing
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import wave

ROOT = Path(__file__).resolve().parents[1]


def run(node):
    # 现有 HTTP 集成测试使用 18030。端口冲突时不能对其他服务发送测试评论。
    with closing(socket.socket()) as check:
        check.bind(("127.0.0.1", 18030))
    with tempfile.TemporaryDirectory(prefix="digilive-offline-") as temp:
        scratch = Path(temp)
        root = scratch / "controller"
        for sub, pattern in (("ctl", "*.py"), ("tests", "test*.py"), ("static", "*.*"), ("state", "catalog.json")):
            (root / sub).mkdir(parents=True)
            for file in (ROOT / sub).glob(pattern):
                if file.is_file():
                    shutil.copy2(file, root / sub / file.name)
        # 只更新临时目录里的测试样本。排播截止时间按真实时钟计算，固定日期会让新年后全部回答过期。
        seed = root / "state" / "catalog.json"
        catalog = json.loads(seed.read_text(encoding="utf-8"))
        demos = {p["sku"] for p in catalog["products"] if p["status"] == "test"}
        horizon = (datetime.now(timezone.utc).date() + timedelta(days=30)).isoformat()
        for fact in catalog["facts"]:
            if (fact["sku"] in demos and fact.get("source_id", "").startswith("S-TEST-")
                    and fact.get("valid_to") == "2026-12-31"):
                fact["valid_to"] = max(fact["valid_to"], horizon)
        seed.write_text(json.dumps(catalog, ensure_ascii=False), encoding="utf-8")
        shutil.copy2(ROOT / "tests" / "measure_break_in.py", root / "tests" / "measure_break_in.py")
        tools = root / "tools"
        tools.mkdir()
        for name in ("av_sync.py", "install_engine_patch.py", "build_release.py", "offline_voice.ps1"):
            shutil.copy2(ROOT / "tools" / name, tools / name)
        demo = scratch / "avatars" / "demo"
        (demo / "full_imgs").mkdir(parents=True)
        (demo / "coords.pkl").touch()
        (demo / "full_imgs" / "0.jpg").touch()
        with wave.open(str(tools / "mock.wav"), "wb") as w:
            w.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
            w.writeframes(b"\x00\x05\x00\xfb" * 8000)
        (tools / "synth2.mjs").write_text(
            "import {copyFileSync} from 'node:fs'; "
            "copyFileSync('mock.wav',process.argv[process.argv.indexOf('--out')+1]);", encoding="utf-8")
        env = {k: v for k, v in os.environ.items() if not k.startswith(("CTL_", "DIGILIVE_"))}
        env.update(CTL_AVATAR_ROOT=str(scratch / "avatars"), CTL_AVATAR_SELECT=str(scratch / "avatar.txt"),
                   CTL_DATA=str(scratch / "empty"), CTL_DB=str(scratch / "empty" / "fixture.db"),
                   CTL_LEGACY_DB=str(scratch / "absent.db"), CTL_TOKEN="test-operator",
                   CTL_ENGINE="http://127.0.0.1:1", CTL_ENGINE_EXE=str(scratch / "absent.exe"),
                   CTL_CATALOG=str(root / "state" / "catalog.json"), DIGILIVE_NODE=str(node),
                   PYTHONPATH=str(root), PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1",
                   PYTHONIOENCODING="utf-8", NO_PROXY="127.0.0.1,localhost", TMP=temp, TEMP=temp)
        rc = subprocess.run([sys.executable, "-X", "utf8", "-m", "unittest", "discover", "-s", "tests", "-v"],
                            cwd=root, env=env)
        return rc.returncode


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--node", help="Node.js 可执行文件")
    args = parser.parse_args()
    sys.path.insert(0, str(ROOT))
    from ctl.edge_tts import NODE
    path = shutil.which(args.node or str(NODE))
    if not path:
        parser.error("请用 --node 指定 Node.js 的可执行文件")
    sys.exit(run(Path(path).resolve(strict=True)))
