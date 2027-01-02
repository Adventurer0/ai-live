"""按相对路径清单组装 DigiLive，不扫描盘符或导出机器上的配置、收件箱、日志。"""
import argparse
import ast
from datetime import datetime
from pathlib import Path
import os
import re
import stat
import subprocess
import tempfile

from install_engine_patch import ANCHOR, MARKER, _bootstrap

ROOT = Path(__file__).resolve().parents[2]
LIVE = "runtime/livetalking-v2.0.1"
LEGACY = "runtime/livestream-v1.0.4"
SOURCE = (
    "Start-DigiLive-Controller.cmd", "Stop-DigiLive-Controller.cmd", "Start-DigiLive-Controller.ps1", "pack.ps1",
    "controller/desktop/Studio.cs", "controller/desktop/Channels.cs",
    "controller/desktop/Background.cs", "controller/desktop/DualCast.cs", "controller/desktop/Douyin.cs", "controller/desktop/Douyin.js", "controller/desktop/DouyinShop.js", "controller/desktop/Shop.js", "controller/desktop/Studio.manifest",
    "controller/desktop/DigiLive.ico", "controller/desktop/Exit.ico", "controller/desktop/DigiLive.iss",
    "controller/docs/首次使用.txt", "controller/docs/独立工作台.txt", "controller/docs/商品点播与背景.txt",
    "controller/README.md", "controller/docs/桌面工作台.md", "controller/docs/修复与复验-20261220.md", "controller/state/catalog.json",
    *("controller/ctl/" + n + ".py" for n in
      "__init__ audio_output avatar_lab avatars collector danmaku dashboard desktop douyin dualshelf edge_tts engine headless installed interaction links live_http llm main model_settings playout qa realtime reply_rules rulebook scenery script_import shop_bridge showcase store tts web".split()),
    *("controller/static/" + n for n in "control.html control.js dashboard.js workspace.js importer.js showcase.js replies.js avatar_jobs.js stage.html style.css".split()),
    *("controller/tools/" + n for n in
      "av_sync.py avatar_trial.py setup_avatar_lab.py build_desktop.py build_installer.py build_release.py prepare_runtime.py gec.py install_engine_patch.py install_shortcuts.ps1 offline_voice.ps1 synth2.mjs".split()),
    *("controller/tests/" + n for n in
      "ChannelMessagesTest.cs ShopControlsTest.cs test_audio_output.py test_av_sync.py test_avatar_jobs.py test_avatar_lab.py test_channels.py test_break_in.py test_controller.py test_dashboard.py test_desktop.py test_douyin.py test_dualshelf.py test_headless.py test_installed.py test_live_repairs.py test_release.py test_reply_rules.py test_script_import.py test_showcase.py test_settings_and_polling.py run_offline.py bench_idle.py measure_break_in.py ui_dashboard.cjs ui_workspace.cjs ui_douyin.cjs ui_import.cjs ui_showcase.cjs".split()),
)
# 只从发行版目录取依赖和静态资产，不收录旧后台 data、用户视频或历史备份。
RUNTIME = ("tools/LocalEngine.exe", LIVE + "/app.exe", LIVE + "/models/wav2lip.pth", LEGACY + "/main.exe")
TREES = ("tools/edge_tts_742", LIVE + "/_internal", LIVE + "/web", LEGACY + "/_internal")
EXCLUDE = re.compile(r"^\.|^__pycache__$|^(?:log|logs|screenshot|screenshots|backup)$|"
                     r"(?:\.db(?:[-.].*)?|\.sqlite\d*(?:-.*)?|\.log(?:\.\d+)?|\.pyc|\.tmp|\.bak|\.key|\.pfx|\.env)$|"
                     r"(?:password|token|secret|api[-_]?key)\.(?:txt|json|ini|yaml|yml)$", re.I)
AVATAR = re.compile(r"^[a-zA-Z0-9_-][a-zA-Z0-9_.-]{0,63}/(?:coords\.pkl|(?:face_imgs|full_imgs)/\d+\.(?:png|jpg|jpeg))$", re.I)


def checked(base, rel):
    path = base / rel
    if not path.is_relative_to(base) or ".." in path.parts:
        raise ValueError("清单路径越界")
    current = path
    while current != base:
        if current.is_symlink() or getattr(current.lstat(), "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError(f"拒绝跟随链接或挂载目录 {current}")
        current = current.parent
    if not path.resolve(strict=True).is_relative_to(base):
        raise ValueError(f"目录越界 {path}")
    return path


def tree(base, name):
    folder = checked(base, name)
    if not folder.is_dir():
        raise ValueError(f"缺少运行时目录 {name}")
    for parent, dirs, files in os.walk(folder, onerror=fail):
        dirs[:] = [d for d in dirs if not EXCLUDE.search(d)]
        for d in dirs:
            checked(base, (Path(parent) / d).relative_to(base))
        for filename in files:
            if not EXCLUDE.search(filename):
                yield (Path(parent) / filename).relative_to(base).as_posix()


def fail(exc):
    raise exc


def portable_engine(base):
    source = checked(base, "tools/local_engine.py").read_bytes()
    # 复用启动补丁安装器的结构校验。发行包默认读取同目录下的 controller/data。
    _bootstrap(source, base / "controller/data")
    text = source.decode("utf-8")
    if MARKER in text:
        text = text[:text.index(MARKER)] + text[text.index(ANCHOR):]
    ast.parse(text)
    return text.encode("utf-8")


def manifest(project, runtime=None, *, include_legacy=True):
    files = {}
    def add(name, base, source=None):
        if name in files or "\n" in name or "\r" in name:
            raise ValueError(f"无效的清单项 {name}")
        file = checked(base, source or name)
        if not file.is_file():
            raise ValueError(f"缺少文件 {name}")
        files[name] = file
    for rel in SOURCE:
        add(rel, project)
    if runtime is None:
        return files
    for rel in RUNTIME:
        if include_legacy or not rel.startswith(LEGACY + "/"):
            add(rel, runtime)
    add("controller/tools/ffmpeg.exe", project)
    for folder in TREES:
        if not include_legacy and folder.startswith(LEGACY + "/"):
            continue
        for rel in tree(runtime, folder):
            add(rel, runtime)
    avatars = LIVE + "/data/avatars"
    for rel in tree(runtime, avatars):
        if AVATAR.fullmatch(rel[len(avatars) + 1:]):
            add(rel, runtime)
    add("tools/av_sync.py", project, "controller/tools/av_sync.py")
    files["tools/local_engine.py"] = portable_engine(runtime)
    # 使用干净的本地默认值，不打包本机推流地址或参考音频配置。
    files[LIVE + "/config.yaml"] = (
        "l: 10\nm: 8\nr: 10\nbatch_size: 16\nmodel: wav2lip\n"
        "transport: virtualcam\nlistenport: 8010\nmax_session: 1\n"
        "avatar_id: wav2lip256_avatar1\ntts: edgetts\nREF_FILE: zh-CN-XiaoxiaoNeural\n"
    ).encode()
    files["安装说明.md"] = (
        "# DigiLive 本机运行\n\n解压后运行 Start-DigiLive-Controller.cmd。"
        "需要 64 位 Windows、Python 3.10 以上、支持 WebSocket 的 Node.js、.NET Framework 4.8 和 WebView2。"
        "首次登录口令在 controller/data/operator-password.txt。请先选形象、核实商品资料并彩排。"
        "在弹幕接入页开启自动回答，在助手扫码登录本场账号并核对直播消息状态。模型服务需重新配置。"
        "发行包带有数字人素材，请只在授权范围内使用和保存。\n"
    ).encode("utf-8")
    return files


def build(project, runtime, out, seven, *, plan=False):
    roots = [project] + ([runtime] if runtime else [])
    if any(base.parent == base or out.is_relative_to(base) for base in roots):
        raise ValueError("输入必须是独立的项目目录，输出须在所有输入目录之外")
    files = manifest(project, runtime)
    if plan:
        print("\n".join(sorted(files)))
        print(f"预览共 {len(files)} 个文件，未写入压缩包")
        return
    if not seven.is_file():
        raise ValueError("未找到 7-Zip")
    out.mkdir(exist_ok=True, parents=True)
    kind = "Full" if runtime else "Sources"
    target = out / f'DigiLive-{kind}-{datetime.now().strftime("%Y%m%d-%H%M%S-%f")}.7z'
    if target.exists():
        raise FileExistsError(target)
    with tempfile.TemporaryDirectory(prefix="digilive-release-", dir=out) as work:
        scratch = Path(work)
        archive = scratch / "release.7z"
        groups = {}
        for name, file in files.items():
            if isinstance(file, bytes) or not file.as_posix().endswith("/" + name):
                dst = scratch / "generated" / name
                dst.parent.mkdir(exist_ok=True, parents=True)
                dst.write_bytes(file if isinstance(file, bytes) else file.read_bytes())
                base = scratch / "generated"
            else:
                base = file.parents[len(Path(name).parts)-1]
            groups.setdefault(base, []).append(name)
        for index, (base, names) in enumerate(groups.items()):
            listing = scratch / f"files-{index}.txt"
            listing.write_text("\n".join(sorted(names)) + "\n", encoding="utf-8")
            subprocess.run([str(seven), "a", "-t7z", "-mx=1", "-ms=off", "-scsUTF-8", "-spd",
                            str(archive), "@" + str(listing)], cwd=base, check=True, stdout=subprocess.DEVNULL)
        subprocess.run([str(seven), "t", str(archive)], check=True, stdout=subprocess.DEVNULL)
        result = subprocess.run([str(seven), "l", "-slt", "-ba", "-sccUTF-8", str(archive)],
                                check=True, capture_output=True, encoding="utf-8")
        actual = [line[7:].replace("\\", "/") for line in result.stdout.splitlines() if line.startswith("Path = ")]
        if sorted(actual) != sorted(files):
            raise ValueError("压缩包与计划清单不一致，未发布")
        archive.rename(target)
    print(f"已校验 {len(files)} 个文件，输出 {target}")
    return target


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    for key in ("runtime", "out", "seven"):
        cli.add_argument("--" + key, type=Path, required=True)
    cli.add_argument("--sources-only", action="store_true")
    cli.add_argument("--plan", action="store_true")
    args = cli.parse_args()
    build(ROOT, None if args.sources_only else args.runtime.resolve(strict=True),
          args.out.resolve(), args.seven.resolve(), plan=args.plan)
