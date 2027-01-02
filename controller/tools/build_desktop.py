"""生成本机桌面入口。只使用固定版本 SDK，将运行文件留在本机缓存目录。"""
import argparse
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import urllib.request
import zipfile

VERSION = "1.0.2903.40"
PACKAGE = f"microsoft.web.webview2.{VERSION}.nupkg"
URL = f"https://api.nuget.org/v3-flatcontainer/microsoft.web.webview2/{VERSION}/{PACKAGE}"
DIGEST = "ef128016dd1e51c59178c827ed5b8aa3322c57afa8675d930f8109505542ad74"
FILES = ["lib/net462/Microsoft.Web.WebView2.Core.dll", "lib/net462/Microsoft.Web.WebView2.WinForms.dll",
         "runtimes/win-x64/native/WebView2Loader.dll", "LICENSE.txt", "NOTICE.txt"]
BASE = Path(__file__).resolve().parents[1]
CACHE = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "DigiLive" / "sdk"
CSC = Path(os.environ.get("WINDIR", "C:/Windows")) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"


def package(local=None):
    target = CACHE / PACKAGE
    CACHE.mkdir(parents=True, exist_ok=True)
    if target.is_file() and hashlib.sha256(target.read_bytes()).hexdigest() == DIGEST:
        return target
    with tempfile.TemporaryDirectory(dir=CACHE) as tmp:
        payload = Path(tmp) / PACKAGE
        if local:
            shutil.copyfile(local, payload)
        else:
            with urllib.request.urlopen(URL, timeout=45) as response, payload.open("wb") as out:
                shutil.copyfileobj(response, out)
        if hashlib.sha256(payload.read_bytes()).hexdigest() != DIGEST:
            raise ValueError("WebView2 SDK 校验失败，未使用此包")
        os.replace(payload, target)
    return target


def build(local=None):
    src = BASE / "desktop" / "Studio.cs"
    channels = src.with_name("Channels.cs")
    background = src.with_name("Background.cs")
    cast = src.with_name("DualCast.cs")
    douyin = src.with_name("Douyin.cs")
    merchant = src.with_name("DouyinShop.js")
    comments = src.with_name("Douyin.js")
    shop = src.with_name("Shop.js")
    manifest = src.with_suffix(".manifest")
    icon = src.with_name("DigiLive.ico")
    digest = hashlib.sha256(src.read_bytes() + channels.read_bytes() + background.read_bytes() + cast.read_bytes() + shop.read_bytes()
                            + douyin.read_bytes() + merchant.read_bytes() + comments.read_bytes() + manifest.read_bytes() + icon.read_bytes() + DIGEST.encode()).hexdigest()[:14]
    dest = BASE.parent / "build" / ("studio-" + digest)
    exe = dest / "DigiLive.exe"
    if all((dest / Path(f).name).is_file() for f in FILES) and exe.is_file():
        return exe
    if not CSC.is_file():
        raise RuntimeError("请安装支持 .NET Framework 4.8 的 64 位 Windows 环境")
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
        root = Path(tmp)
        with zipfile.ZipFile(package(local)) as sdk:
            for entry in FILES:
                (root / Path(entry).name).write_bytes(sdk.read(entry))
        args = [str(CSC), "/nologo", "/target:winexe", "/platform:x64", "/optimize+",
                "/utf8output", "/codepage:65001", "/out:DigiLive.exe", "/win32manifest:" + str(manifest),
                "/win32icon:" + str(icon),
                "/r:System.Windows.Forms.dll", "/r:System.Drawing.dll", "/r:System.dll", "/r:System.Web.Extensions.dll",
                "/r:" + Path(FILES[0]).name, "/r:" + Path(FILES[1]).name, "/resource:" + str(shop) + ",DigiLive.Shop.js",
                "/resource:" + str(merchant) + ",DigiLive.DouyinShop.js",
                "/resource:" + str(comments) + ",DigiLive.Douyin.js",
                str(src), str(channels), str(background), str(cast), str(douyin)]
        result = subprocess.run(args, cwd=tmp, capture_output=True)
        if result.returncode:
            raise RuntimeError(result.stdout.decode("utf-8", "replace") + result.stderr.decode("utf-8", "replace"))
        dest.mkdir(exist_ok=True)
        for path in [*(root / Path(f).name for f in FILES), root / "DigiLive.exe"]:
            target = dest / path.name
            if not target.exists() or path.read_bytes() != target.read_bytes():
                os.replace(path, target)
    return exe


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--package", type=Path, help="使用离线 WebView2 SDK 包")
    print(build(ap.parse_args().package))
