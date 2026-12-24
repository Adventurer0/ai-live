"""生成当前用户安装的 Win64 单文件安装程序，目录与旧控制器相互独立。"""
import argparse
import hashlib
from pathlib import Path, PureWindowsPath
import re
import subprocess
import tempfile

import build_desktop
import build_release as release
import prepare_runtime

ROOT = release.ROOT
WEB = "MicrosoftEdgeWebView2RuntimeInstallerX64.exe"
# 由微软签名并在打包前校验的 Evergreen x64 离线版。更换依赖时需重新校验、固定摘要。
DEPENDENCIES = {
    WEB: "3676000d661ef2532b384d985c4e508862f3f7c0426a9e7c66895c28d9f0c8ac",
    "Node-LICENSE.txt": "0d3371e921ea91519c5fb046f169eb2fb3ac3a9cee53d06a7e87604425dc491b",
    "GPL-3.0.txt": "3972dc9744f6499f0f9b2dbf76696f2ae7ad8af9b23dde66d6af86c9dfb36986",
}
LOCAL = "build/local-runtime/"
PY_FILES = re.compile(r"(?:python(?:3(?:12)?)?\.(?:dll|exe)|python312\._pth|vcruntime140(?:_1)?\.dll|"
                      r"LICENSE\.txt|DLLs/[^/]+\.(?:dll|pyd)|Lib/(?:[A-Za-z0-9_.-]+/)*[A-Za-z0-9_.-]+\.py)")
APP_FILES = {"controller/state/catalog.json", "controller/tools/ffmpeg.exe", "controller/tools/synth2.mjs",
             "controller/tools/gec.py", "controller/tools/offline_voice.ps1"}
AVATARS = {"model_1206", "model_1207", "test_avatar", "wav2lip256_avatar1"}


def digest(src):
    h = hashlib.sha256()
    if isinstance(src, bytes):
        h.update(src)
    else:
        with src.open("rb") as f:
            for block in iter(lambda: f.read(1024 * 1024), b""):
                h.update(block)
    return h.hexdigest()


def package_files(runtime, deps, version):
    for name, expected in DEPENDENCIES.items():
        if digest(release.checked(deps, name)) != expected:
            raise ValueError("安装依赖与本次核准版本不符 " + name)
    prepare_runtime.check(ROOT / LOCAL)
    app = build_desktop.build()
    standard = runtime is None
    base = release.manifest(ROOT, runtime, include_legacy=False)
    if standard:
        base["controller/tools/ffmpeg.exe"] = release.checked(ROOT, "controller/tools/ffmpeg.exe")
    files = {}
    avatars = release.LIVE + "/data/avatars/"
    for name, path in base.items():
        if not (name.startswith(("controller/ctl/", "controller/static/", "tools/", release.LIVE + "/"))
                or name in APP_FILES):
            continue
        if name.startswith(avatars) and name[len(avatars):].split("/")[0] not in AVATARS:
            continue
        files[name] = path
    if standard:
        if any(n.startswith(("tools/", "runtime/")) for n in files):
            raise ValueError("独立版不能打入数字人运行时")
        files["DigiLive.standard"] = b"Audio workspace\r\n"
    else:
        for avatar in AVATARS:
            prefix = avatars + avatar + "/"
            frames = [{n.rsplit("/", 1)[1].split(".")[0] for n in files if n.startswith(prefix + folder + "/")}
                      for folder in ("full_imgs", "face_imgs")]
            if not frames[0] or frames[0] != frames[1] or prefix + "coords.pkl" not in files:
                raise ValueError("形象文件不完整 " + avatar)
        yaml = release.LIVE + "/config.yaml"
        files[yaml] = files[yaml].replace(b"avatar_id: wav2lip256_avatar1", b"avatar_id: model_1206")
        if digest(files[release.LIVE + "/app.exe"]) != "b47ad77b6bc088847f0e67bf26d5a83218163d58cfaf3ed5b4fe3467b24599ae":
            raise ValueError("引擎与本版适配器不匹配")
    for rel in release.tree(ROOT, LOCAL + "python"):
        if not PY_FILES.fullmatch(rel[len(LOCAL + "python/"):]):
            raise ValueError("未批准的 Python 文件 " + rel)
        files[rel] = release.checked(ROOT, rel)
    node = LOCAL + "node/node.exe"
    files[node] = release.checked(ROOT, node)
    files["DigiLive.exe"] = release.checked(ROOT, app.relative_to(ROOT))
    for source in build_desktop.FILES:
        name = Path(source).name
        dest = name if name.endswith(".dll") else "licenses/WebView2-" + name
        files[dest] = release.checked(ROOT, (app.parent / name).relative_to(ROOT))
    files["licenses/Node-LICENSE.txt"] = deps / "Node-LICENSE.txt"
    files["licenses/FFmpeg-GPL-3.0.txt"] = deps / "GPL-3.0.txt"
    files["Exit.ico"] = release.checked(ROOT, "controller/desktop/Exit.ico")
    files["首次使用.txt"] = release.checked(ROOT, "controller/docs/独立工作台.txt" if standard else "controller/docs/首次使用.txt")
    files["商品点播与背景.txt"] = release.checked(ROOT, "controller/docs/商品点播与背景.txt")
    files["DigiLive.install"] = ("DigiLive Studio " + version + "\r\n").encode("ascii")
    return files


def item(name, source):
    dest = PureWindowsPath(name)
    if (dest.anchor or ".." in dest.parts or re.search(r'[\x00-\x1f"{}*?]', name + str(source))
            or ":" in name or any(part.endswith((".", " ")) for part in dest.parts)):
        raise ValueError("无效安装路径 " + name)
    folder = "{app}" if len(dest.parts) == 1 else "{app}\\" + str(dest.parent)
    return f'Source: "{source}"; DestDir: "{folder}"; DestName: "{dest.name}"; Flags: ignoreversion'


def build(runtime, deps, out, compiler, version):
    if not re.fullmatch(r"\d{4}\.\d{1,2}\.\d{1,2}\.\d{1,4}", version):
        raise ValueError("使用年.月.日.修订号")
    if any(root.parent == root or out.is_relative_to(root) for root in (ROOT, runtime, deps) if root):
        raise ValueError("输出目录须与项目、依赖和引擎分开")
    files = package_files(runtime, deps, version)
    if len({n.casefold() for n in files}) != len(files):
        raise ValueError("安装文件名冲突")
    out.mkdir(parents=True, exist_ok=True)
    standard = runtime is None
    stem = ("DigiLive-Standard-Setup-" if standard else "DigiLive-Setup-") + version + "-x64"
    target = out / (stem + ".exe")
    if target.exists():
        raise FileExistsError(target)
    with tempfile.TemporaryDirectory(prefix="compile-", dir=out) as tmp:
        scratch = Path(tmp)
        lines, sums = [], []
        for name, source in sorted(files.items()):
            if isinstance(source, bytes):
                path = scratch / "generated" / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(source)
                source = path
            lines.append(item(name, source))
            sums.append(digest(source) + "  " + name)
        listing = scratch / "payload.iss"
        listing.write_text("\n".join(lines) + "\n", encoding="utf-8-sig")
        print("已校验安装文件", len(lines), "个，开始编译", flush=True)
        subprocess.run([str(compiler), "-ni", "-q", "-o" + tmp, "-dBuildVersion=" + version,
                        *(["-dStandardBuild=1"] if standard else []),
                        "-dWebRuntime=" + str(deps / WEB), "-dPayload=" + str(listing),
                        str(ROOT / "controller/desktop/DigiLive.iss")], check=True)
        binary = scratch / target.name
        if not binary.is_file() or list(scratch.glob("*.bin")):
            raise ValueError("没有生成独立安装程序")
        stamps = [digest(binary) + "  " + target.name]
        for suffix, content in ((".files.sha256", sums), (".sha256", stamps)):
            (out / (stem + suffix)).write_text("\n".join(content) + "\n", encoding="utf-8")
        binary.rename(target)
    print("输出", target, target.stat().st_size, "字节")
    print(*stamps)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--runtime", type=Path, help="完整版所需的授权引擎目录")
    mode.add_argument("--standard", action="store_true", help="创建不含形象、权重和引擎的独立工作台")
    for key in ("deps", "compiler", "out"):
        parser.add_argument("--" + key, type=Path, required=True)
    parser.add_argument("--version", required=True)
    opts = parser.parse_args()
    build(None if opts.standard else opts.runtime.resolve(strict=True), opts.deps.resolve(strict=True), opts.out.resolve(),
          opts.compiler.resolve(strict=True), opts.version)
