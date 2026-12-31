"""本地静音视频解码器。工作台窗口与引擎使用同一帧协议，素材路径不经过网络。"""
from __future__ import annotations

import mmap
import os
from pathlib import Path
import re
import struct
import subprocess
import threading
import time
import unicodedata
import uuid

from . import links, store

WIDTH, HEIGHT, FPS = 720, 1280, 25
# 64 字节头，后面为 BGR24。0..47 为画面握手，48..59 为声卡未完成写入时间和进程号。
# 写入画面时序号为奇数，读者复查序号后再显示。
OFFSET = 64
SIZE = OFFSET + WIDTH * HEIGHT * 3
NEUTRAL = bytes([51, 44, 36]) * WIDTH * HEIGHT
VIDEO_TYPES = {".mp4", ".m4v", ".mov", ".mkv", ".webm", ".avi"}
FFMPEG = Path(os.environ.get("DIGILIVE_FFMPEG", store.ROOT / "tools" / "ffmpeg.exe"))


def folder_path(value, *, exists=True):
    raw = str(value or "").strip().strip('"')
    if not raw:
        return None
    p = Path(raw)
    if (not p.is_absolute() or raw.startswith(("\\", "//")) and os.name == "nt" or
            "\0" in raw or len(raw) > 1024 or p == Path(p.anchor)):
        raise ValueError("请选择本机素材文件夹，不能选择磁盘根目录或网络路径")
    if os.name == "nt":
        import ctypes
        if ctypes.windll.kernel32.GetDriveTypeW(p.anchor) != 3:
            raise ValueError("请将素材放在本机固定磁盘上")
    try:
        if exists and (not p.is_dir() or str(p.resolve()).startswith("\\\\")):
            raise ValueError("找不到素材文件夹，请检查本机路径")
    except OSError as exc:
        raise ValueError("无法打开素材文件夹") from exc
    return p


def default_folder():
    return store.DB_PATH.parent.resolve() / "商品视频"


def valid_clip(value):
    '''只接受素材库根目录或一级子目录下的视频，拒绝绝对路径、盘符和上级目录。'''
    if (not isinstance(value, str) or not 1 <= len(value) <= 512 or value.count("/") > 1
            or any(part in ("", ".", "..") or part[0] == "." or part[-1] in " ."
                   or re.search(r'[\\:<>"|?*\x00-\x1f]', part) for part in value.split("/"))
            or Path(value).suffix.lower() not in VIDEO_TYPES):
        raise ValueError("请选择素材目录内的视频，最多支持一级子文件夹")
    return value


def playlists_for(value):
    if not isinstance(value, dict) or len(value) > 200:
        raise ValueError("请检查各商品的轮播列表")
    out = {}
    for sku, entries in value.items():
        if (not isinstance(sku, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", sku)
                or not isinstance(entries, list) or len(entries) > 100):
            raise ValueError("每件商品最多选择 100 个轮播视频")
        picks = [valid_clip(v) for v in entries]
        if len({_name(v) for v in picks}) != len(picks):
            raise ValueError("同一轮播列表里不能重复选择视频")
        out[sku] = picks
    return out


def video_library(folder):
    '''只列出用户所选目录中的本地影片名称，不读取视频内容。'''
    directory = folder_path(folder)
    if not directory:
        return []
    root = directory.resolve(strict=True)
    clips = []

    def add(p):
        if p.suffix.lower() in VIDEO_TYPES and _local(p, root) and p.is_file():
            clips.append(valid_clip(p.relative_to(directory).as_posix()))
            if len(clips) > 1500:
                raise ValueError("素材超过 1500 个，请选择范围更小的文件夹")

    for p in directory.iterdir():
        if p.name.startswith(".") or not _local(p, root):
            continue
        if p.is_dir():
            for child in p.iterdir():
                if not child.name.startswith("."):
                    add(child)
        else:
            add(p)
    return sorted(clips, key=lambda v: (_name(str(Path(v).parent)), _order(Path(v))))


def validate_video(video):
    if (os.environ.get("DIGILIVE_WORKBENCH_OUTPUT") in ("audio", "external")
            and isinstance(video, dict) and video.get("mode") == "mix"):
        raise ValueError("独立工作台支持单独背景窗口，人物合成需要配套引擎")
    if not isinstance(video, dict) or video.get("mode") not in ("window", "mix"):
        raise ValueError("请选择伴侣抠像或工作台合成")
    if str(video.get("folder") or "") == str(default_folder()):
        try:
            default_folder().mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise ValueError("无法创建默认素材目录，请选择其他本机文件夹") from exc
    root = folder_path(video.get("folder"))
    playlists = playlists_for(video.get("playlists", {}))
    if any(playlists.values()) and root is None:
        raise ValueError("请先选择轮播视频所在的素材目录")
    return dict(mode=video["mode"], folder=str(root or ""), enabled=video.get("enabled") is True,
                playlists=playlists,
                scale=links.bounded(video.get("scale"), 20, 100, "人物大小"),
                x=links.bounded(video.get("x"), 0, 100, "水平位置"),
                y=links.bounded(video.get("y"), 0, 100, "垂直位置"))


def _name(value):
    return unicodedata.normalize("NFKC", value).strip().casefold()


def _order(p):
    return tuple((0, int(v)) if v.isdecimal() else (1, v)
                 for v in re.split(r"(\d+)", _name(p.name))) + ((2, str(p)),)


def _local(p, root):
    try:
        return not p.is_symlink() and not (hasattr(p, "is_junction") and p.is_junction()) and (
            p.resolve(strict=True).is_relative_to(root))
    except (OSError, RuntimeError):
        return False


def scan(folder, products, playlists=None):
    """根目录只认商品全名和数字尾号。同名子文件夹内允许任意片名，不做子串猜测。"""
    files = {sku: [] for sku in products}
    if not folder:
        return files
    directory = folder_path(folder)
    root = directory.resolve(strict=True)
    names = {_name(p["name"]): sku for sku, p in products.items()}
    if len(names) != len(products):
        raise ValueError("存在同名商品，请区分商品名称后重新匹配")
    for p in directory.iterdir():
        if not _local(p, root):
            continue
        if p.is_dir():
            sku = names.get(_name(p.name))
            if sku:
                files[sku].extend(child for child in p.iterdir()
                                  if child.suffix.lower() in VIDEO_TYPES and _local(child, root) and child.is_file())
        elif p.suffix.lower() in VIDEO_TYPES and p.is_file():
            key = _name(p.stem)
            sku = names.get(key) or names.get(re.sub(r"[_ -]+\d+$", "", key))
            if sku:
                files[sku].append(p)
    files = {sku: sorted(paths, key=_order) for sku, paths in files.items()}
    # 缺片时跳过，不自动借用同名文件或其他商品的视频。显式空列表代表中性底。
    for sku, playlist in playlists_for(playlists or {}).items():
        if sku not in files:
            continue
        files[sku] = []
        for rel in playlist:
            path = directory / rel
            if _local(path.parent, root) and _local(path, root) and path.is_file():
                files[sku].append(path)
    return files


def decoder_args(path, single):
    # 限制为本地容器，不跟随播放列表或网络协议，完全不提取音轨和字幕。
    return [str(FFMPEG), "-nostdin", "-hide_banner", "-loglevel", "error", "-threads", "2",
            "-filter_threads", "1", "-protocol_whitelist", "file,pipe", "-format_whitelist", "mov,matroska,avi",
            *(["-stream_loop", "-1"] if single else []), "-i", str(path),
            "-map", "0:v:0", "-an", "-sn", "-dn", "-vf",
            f"fps={FPS},scale={WIDTH}:{HEIGHT}:force_original_aspect_ratio=increase:force_divisible_by=2,"
            f"crop={WIDTH}:{HEIGHT},setsar=1", "-threads", "1", "-pix_fmt", "bgr24", "-f", "rawvideo", "pipe:1"]


class Background:
    """按商品切换。解码留在专门线程，坏片跳过，断流和无片切到中性色。"""
    def __init__(self, notify=None, *, tag=None):
        self.lock = threading.RLock()
        self.wake = threading.Event()
        self.notify = notify
        self.tag = tag or ("DigiLiveFrames" + uuid.uuid4().hex)
        self.buffer = mmap.mmap(-1, SIZE, **({"tagname": self.tag} if os.name == "nt" else {}))
        self.gen = self.seq = self.first_seq = 0
        self.cfg = dict(links.DEFAULT["video"])
        self.files, self.bad, self.sku = {}, set(), ""
        self.phase, self.clip, self.error = "off", "", ""
        self.proc, self.stopped = None, False
        self.thread = threading.Thread(target=self._run, name="product-video", daemon=True)
        self.thread.start()

    def audio_stalled(self, engine_pid):
        """只接受当前托管的引擎回报。未接入该补丁的引擎保留原行为。"""
        if not engine_pid or self.stopped:
            return False
        with self.lock:
            if self.stopped:
                return False
            since, pid = struct.unpack_from("<QI", self.buffer, 48)
        return pid == engine_pid and since > 0 and time.monotonic_ns() - since >= 3_000_000_000

    def _publish(self, frame):
        self.seq = (self.seq + 2) & 0x7fffffff or 2
        v = self.cfg
        mode = (1 if v["mode"] == "window" else 2) if v["enabled"] else 0
        struct.pack_into("<6I", self.buffer, 0, self.seq - 1, mode, v["scale"], v["x"], v["y"], self.gen)
        if frame is not None:
            self.buffer[OFFSET:] = frame
        struct.pack_into("<Q", self.buffer, 32, int(time.time() * 1000))
        struct.pack_into("<I", self.buffer, 0, self.seq)

    def _change(self):
        self.gen += 1
        self.bad.clear()
        self.phase = ("loading" if self.files.get(self.sku) else "neutral") if self.cfg["enabled"] else "off"
        self.clip = ""
        self._publish(NEUTRAL)
        self.first_seq = self.seq
        if self.proc and self.proc.poll() is None:
            try:
                self.proc.kill()
            except OSError:
                pass
        self.wake.set()

    def configure(self, video, products):
        error = ""
        try:
            files = scan(video["folder"], products, video.get("playlists"))
        except (OSError, ValueError, RuntimeError):
            files = {}
            error = "素材目录不可用，已切换到中性底"
        with self.lock:
            self.files, self.cfg, self.error = files, dict(video), error
            self._change()
        self.show()

    def show(self):
        if self.notify:
            self.notify(self.tag if self.cfg["enabled"] and self.cfg["mode"] == "window" else "")

    def select(self, sku):
        with self.lock:
            if (sku or "") != self.sku:
                self.sku = sku or ""
                if self.cfg["enabled"]:
                    self._change()
            return self.gen

    def status(self, *, detail=False):
        with self.lock:
            ack = struct.unpack_from("<I", self.buffer, 24)[0]
            stamp = struct.unpack_from("<Q", self.buffer, 40)[0]
            age = time.time() - stamp / 1000
            painted = struct.unpack_from("<I", self.buffer, 28)[0]
            seen = self.gen == ack and painted >= self.first_seq and -.5 <= age < 2.5
            data = dict(sku=self.sku, phase=self.phase, clip=self.clip, bad=len(self.bad),
                        output=seen, error=self.error, mode=self.cfg["mode"], generation=self.gen,
                        ready=seen and self.phase in ("playing", "neutral"))
            if detail:
                data["files"] = {k: [p.relative_to(self.cfg["folder"]).as_posix() if self.cfg.get("folder") else p.name
                                     for p in paths] for k, paths in self.files.items()}
            return data

    def _decode(self, gen, path, single):
        with self.lock:
            if self.stopped or gen != self.gen:
                return False
            root = folder_path(self.cfg["folder"]).resolve(strict=True)
            if not _local(path, root) or not path.is_file():
                return False
            self.proc = p = subprocess.Popen(decoder_args(path, single), stdout=subprocess.PIPE,
                stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        deadline = time.monotonic()
        frames = 0
        try:
            while not self.stopped and gen == self.gen:
                frame = p.stdout.read(SIZE - OFFSET)
                if len(frame) != SIZE - OFFSET:
                    break
                if self.wake.wait(max(0, deadline - time.monotonic())):
                    break
                with self.lock:
                    if self.stopped or gen != self.gen:
                        break
                    self._publish(frame)
                    if self.phase != "playing":
                        self.first_seq = self.seq
                    self.phase, self.clip = "playing", path.name
                frames += 1
                deadline = max(deadline + 1 / FPS, time.monotonic())
            return frames > 0 and (p.poll() is None or p.returncode == 0)
        finally:
            if p.poll() is None:
                p.kill()
            p.stdout.close()
            p.wait(timeout=2)
            with self.lock:
                self.proc = None

    def _run(self):
        pos, last = 0, -1
        while True:
            with self.lock:
                if self.stopped:
                    return
                gen = self.gen
                self.wake.clear()
                if gen != last:
                    pos, last = 0, gen
                paths = [p for p in self.files.get(self.sku, ()) if p not in self.bad] if self.cfg["enabled"] else []
                if not paths and self.cfg["enabled"]:
                    was_video = self.phase == "playing"
                    self.phase, self.clip = "neutral", ""
                    self._publish(NEUTRAL if was_video else None)
                    if was_video:
                        self.first_seq = self.seq
            if not paths:
                self.wake.wait(.5)
                continue
            path = paths[pos % len(paths)]
            try:
                ok = self._decode(gen, path, len(paths) == 1)
            except (ValueError, RuntimeError, OSError, subprocess.SubprocessError):
                ok = False
            if ok:
                pos += 1
            else:
                with self.lock:
                    if gen == self.gen:
                        self.bad.add(path)

    def watchdog(self):
        """卡死的解码器不能让旧商品一直留在画面上。"""
        with self.lock:
            t = struct.unpack_from("<Q", self.buffer, 32)[0]
            if self.cfg["enabled"] and self.proc and time.time() * 1000 - t > 4000:
                self._publish(NEUTRAL)
                self.first_seq = self.seq
                self.phase, self.clip = "neutral", ""
                try:
                    self.proc.kill()
                except OSError:
                    pass

    def stop(self):
        with self.lock:
            self.stopped = True
            self.cfg["enabled"] = False
            self._change()
        self.thread.join(3)
        if not self.thread.is_alive():
            self.buffer.close()
