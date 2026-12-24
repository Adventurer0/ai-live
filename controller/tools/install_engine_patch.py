"""更新 LocalEngine 使用的 Python 补丁，保留原件，不启动或停止服务。

默认只核对。确认要落盘时执行 python tools/install_engine_patch.py --apply。
"""
import argparse
import ast
from datetime import datetime
import os
from pathlib import Path
import re
import shutil
import tempfile


HERE = Path(__file__).resolve().parent
DATA = HERE.parent / "data"
MARKER = "# DigiLive controller selections"
ANCHOR = "sys.argv[:] = ['LiveTalking', '--model', 'wav2lip', '--avatar_id', _avatar,"


def _bootstrap(raw, data):
    text = raw.decode("utf-8")
    nl = "\r\n" if "\r\n" in text else "\n"
    text = text.replace("\r\n", "\n")
    if text.count(ANCHOR) != 1 or "install_av_sync()" not in text or "def _choice(" not in text:
        raise ValueError("当前引擎启动适配器的布局与本版不同，未覆盖")
    start = text.index(MARKER) if MARKER in text else text.index(ANCHOR)
    fragment = f'''{MARKER}
_ctl_data = {str(data.resolve())!r}
_avatar = _choice(os.path.join(_ctl_data, 'engine-avatar.txt'), _avatar,
                  re.compile(r'^[A-Za-z0-9_.-]{{1,64}}$'))
_voice = _choice(os.path.join(_ctl_data, 'engine-voice.txt'), _voice,
                 re.compile(r'^[A-Za-z0-9_.:-]{{1,80}}$'))
'''
    if MARKER in text and not re.fullmatch(
            r"# DigiLive controller selections\n_ctl_data = [^\n]+\n"
            r"_avatar = _choice\([^\n]+\n +re.compile\([^\n]+\n"
            r"_voice = _choice\([^\n]+\n +re.compile\([^\n]+\n", text[start:text.index(ANCHOR)]):
        raise ValueError("适配器中的形象设置已被改动，请先核对")
    merged = text[:start] + fragment + text[text.index(ANCHOR):]
    return merged.replace("\n", nl).encode("utf-8")


def _replace(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix="install-", delete=False) as f:
        tmp = Path(f.name)
        f.write(data)
    try:
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def install(tools, data, backups, apply=False, *, check=False):
    tools = tools.resolve(strict=True)
    entry, patch = tools / "local_engine.py", tools / "av_sync.py"
    if not (tools / "LocalEngine.exe").is_file() or not patch.is_file():
        raise ValueError("目录不包含预期的 LocalEngine 和既有音画补丁")
    old = {p: p.read_bytes() for p in (entry, patch)}
    adapted = _bootstrap(old[entry], data)
    # 同目录发行包本来就用相对路径读取当前控制器，无需写入机器专属的绝对路径。
    original = old[entry].decode("utf-8")
    if (data.resolve() == tools.parent / "controller" / "data" and MARKER not in original
            and all(f"'controller', 'data', 'engine-{key}.txt'" in original for key in ("avatar", "voice"))):
        adapted = old[entry]
    new = {entry: adapted, patch: (HERE / "av_sync.py").read_bytes()}
    for p, content in new.items():
        ast.parse(content, filename=str(p))
    changed = [p for p in new if new[p] != old[p]]
    if not changed:
        print("补丁及形象设置路径已是当前版本")
        return None
    print("待更新", ", ".join(p.name for p in changed))
    if check:
        raise ValueError("补丁或控制台路径与引擎不一致，请停播后核对部署目录")
    if not apply:
        return None
    backup = backups / datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    backup.mkdir(parents=True, exist_ok=False)
    for p in changed:
        shutil.copy2(p, backup / p.name)
        if (backup / p.name).read_bytes() != old[p] or p.read_bytes() != old[p]:
            raise RuntimeError(f"源文件已变更，未覆盖 {p.name}")
    written = []
    try:
        for p in changed:
            _replace(p, new[p])
            written.append(p)
            if p.read_bytes() != new[p]:
                raise RuntimeError(f"落盘核对失败 {p.name}")
    except Exception:
        for p in reversed(written):
            _replace(p, old[p])
        raise
    print("备份", backup)
    print("只写入了 Python 文件，下一次启动 LocalEngine 时加载")
    return backup


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tools", type=Path, default=Path(r"D:\DigiLive\tools"))
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true")
    mode.add_argument("--check", action="store_true", help="发现待更新文件时返回失败")
    opts = parser.parse_args()
    install(opts.tools, DATA, HERE.parents[1] / ".tmp" / "engine-backup", opts.apply, check=opts.check)
