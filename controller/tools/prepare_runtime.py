"""为当前 Windows 安装准备独立 Python 标准库和 Node，不安装全局包。"""
import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

PROJECT = Path(__file__).resolve().parents[2]
DEST = PROJECT / "build" / "local-runtime"
SKIP = {"site-packages", "__pycache__", "test", "tests", "tkinter", "turtledemo", "idlelib", "ensurepip",
        "venv", "lib2to3", "__phello__", "sitecustomize.py", "usercustomize.py"}


def copy(src, dst):
    if src.is_symlink() or not src.is_file():
        raise ValueError("缺少运行文件或含有链接 " + src.name)
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(src, dst)


def check(target):
    node = target / "node" / "node.exe"
    python = target / "python" / "python.exe"
    with tempfile.TemporaryDirectory() as path:
        env = {k: v for k, v in os.environ.items() if not k.startswith(("PYTHON", "CTL_", "DIGILIVE_", "NODE_"))}
        env.update(CTL_TOKEN="runtime-check", CTL_DATA=path, CTL_DB=str(Path(path) / "empty.db"),
                   CTL_LEGACY_DB=str(Path(path) / "none.db"), DIGILIVE_NODE=str(node))
        subprocess.run([str(node), "-e", "if(!globalThis.WebSocket) process.exit(2)"],
                       env=env, cwd=path, check=True, timeout=12)
        subprocess.run([str(python), "-B", "-X", "utf8", "-c",
                        "import ssl, sqlite3, asyncio, wave, gec, subprocess, build_desktop; "
                        "from ctl import desktop, collector, edge_tts, store; "
                        "assert edge_tts.available();store.init();assert store.config()"],
                       env=env, cwd=path, check=True, timeout=18)


def prepare(node):
    if os.name != "nt" or sys.version_info < (3, 10) or sys.maxsize <= 2**32:
        raise ValueError("需要 Windows 64 位的 Python 3.10 以上解释器")
    if DEST.exists():
        check(DEST)
        print("本机独立环境已就绪", DEST)
        return
    base = Path(sys.base_prefix)
    suffix = str(sys.version_info.major) + str(sys.version_info.minor)
    DEST.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=DEST.parent) as temp:
        root = Path(temp)
        target = root / "python"
        for name in ("python.exe", "python3.dll", "python" + suffix + ".dll", "LICENSE.txt",
                     "vcruntime140.dll", "vcruntime140_1.dll"):
            copy(base / name, target / name)
        for src in (base / "DLLs").iterdir():
            if src.name.startswith(("_test", "_ctypes_test", "_tk", "tk8", "tcl8")):
                continue
            if src.suffix.lower() in (".dll", ".pyd"):
                copy(src, target / "DLLs" / src.name)
        for parent, dirs, files in os.walk(base / "Lib"):
            dirs[:] = [d for d in dirs if d not in SKIP and not (Path(parent) / d).is_symlink()]
            for name in files:
                if name not in SKIP and name.endswith(".py"):
                    src = Path(parent) / name
                    copy(src, target / src.relative_to(base))
        # 固定搜索目录，避免加载外部 site-packages、任意工作目录或同名用户脚本。
        modules = [".", "Lib", "DLLs", r"..\..\..\controller", r"..\..\..\controller\tools"]
        (target / ("python" + suffix + "._pth")).write_text("\n".join(modules) + "\n", encoding="ascii")
        copy(node.resolve(strict=True), root / "node" / "node.exe")
        check(root)
        root.rename(DEST)
    print("本机独立环境已就绪", DEST)


if __name__ == "__main__":
    options = argparse.ArgumentParser(description=__doc__)
    options.add_argument("--node", type=Path, required=True)
    prepare(options.parse_args().node)
