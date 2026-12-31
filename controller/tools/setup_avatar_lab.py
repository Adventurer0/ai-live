"""Install the optional, isolated Windows avatar trial environment. Never packages weights."""
import argparse
import hashlib
import os
from pathlib import Path
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

BASE = Path(__file__).resolve().parents[2] / "build" / "avatar-lab"
SOURCES = {
    "feather": ("anliyuan/FeatherTalk", "7a8bb0439eb5da5e10601168df329a7052b7edf3"),
    "ultra": ("anliyuan/Ultralight-Digital-Human", "5aa8b5a8aae4b003b7de5750abeac5343a7b38e0"),
    "muse": ("TMElyralab/MuseTalk", "69963839c0cdb66f63a6530c98a329dc3015138b"),
}
WEIGHTS = {
    "unet": ("TMElyralab/MuseTalk", "b32b9e5e6dcb70f4c9206ca35d094a6e9eec5975", {
        "musetalkV15/musetalk.json": "b822db87e503a283fbbee73617f89dcd294cb91c",
        "musetalkV15/unet.pth": "7ebf6c98c181e20838e4c0054e96e944ac60d5d692cc01db42839fe11b787007"}),
    "vae": ("stabilityai/sd-vae-ft-mse", "31f26fdeee1355a5c34592e401dd41e45d25a493", {
        "config.json": "0db26717579be63eb0ddbf15b43faa43700dfe5a",
        "diffusion_pytorch_model.safetensors": "a1d993488569e928462932c8c38a0760b874d166399b14414135bd9c42df5815"}),
    "whisper": ("openai/whisper-tiny", "169d4a4341b33bc18d8881c4b69c2e104e1cc0af", {
        "config.json": "417aa9de49a132dd3eb6a56d3be2718b15f08917",
        "model.safetensors": "7ebd0e69e78190ffe1438491fa05cc1f5c1aa3a4c4db3bc1723adbb551ea2395",
        "preprocessor_config.json": "c2048dfa9fd94a052e62e908d2c4dfb18534b4d2"}),
}


def valid(path, digest):
    if not path.is_file():
        return False
    if len(digest) == 40:
        data = path.read_bytes()
        return hashlib.sha1(f"blob {len(data)}\0".encode() + data).hexdigest() == digest
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest() == digest


def download(folder):
    repo, rev, files = WEIGHTS[folder]
    for name, digest in files.items():
        path = BASE / "weights" / folder / Path(name).name
        if valid(path, digest):
            continue
        path.parent.mkdir(exist_ok=True, parents=True)
        temp = path.with_suffix(path.suffix + ".part")
        url = f"https://huggingface.co/{repo}/resolve/{rev}/{name}"
        print("下载", repo, name, flush=True)
        subprocess.run(["curl.exe", "--proto", "=https", "-fsSL", "--retry", "3",
                        "--connect-timeout", "30", "-C", "-", "-o", str(temp), url], check=True)
        if not valid(temp, digest):
            raise RuntimeError(f"下载校验失败，请检查 {temp}")
        temp.replace(path)
        print("校验通过", name, flush=True)


def setup():
    BASE.mkdir(exist_ok=True, parents=True)
    for folder, (repo, rev) in SOURCES.items():
        target = BASE / folder
        if not target.exists():
            subprocess.run(["git", "init", "-q", str(target)], check=True)
            subprocess.run(["git", "-C", str(target), "fetch", "--depth=1",
                            "https://github.com/" + repo + ".git", rev], check=True)
            subprocess.run(["git", "-C", str(target), "checkout", "-q", "--detach", rev], check=True)
        if subprocess.check_output(["git", "-C", str(target), "rev-parse", "HEAD"]).decode().strip() != rev:
            raise RuntimeError(f"版本不匹配，请检查 {target}")
    py = BASE / "env/Scripts/python.exe"
    if not py.exists():
        subprocess.run(["uv", "venv", str(BASE / "env"), "--python", "3.12"], check=True)
    install = ["uv", "pip", "install", "--python", str(py)]
    subprocess.run(install + ["--index", "https://download.pytorch.org/whl/cu128",
                               "torch==2.9.1+cu128", "torchvision==0.24.1+cu128", "torchaudio==2.9.1+cu128",
                               "numpy==1.26.4", "pillow==11.3.0"], check=True)
    subprocess.run(install + ["numpy==1.26.4", "opencv-python-headless==4.11.0.86",
                               "soundfile==0.13.1", "tqdm", "einops==0.8.1", "diffusers==0.30.2",
                               "transformers==4.45.2", "accelerate==1.2.1", "huggingface_hub==0.30.2",
                               "safetensors", "scipy==1.15.3"], check=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--only", choices=["code", "weights"])
    opts = parser.parse_args()
    os.environ.setdefault("UV_HTTP_TIMEOUT", "600")
    os.environ.setdefault("UV_CACHE_DIR", str(BASE / "uv-cache"))
    if opts.only != "weights":
        setup()
    if opts.only != "code":
        with ThreadPoolExecutor(3) as pool:
            list(pool.map(download, WEIGHTS))
