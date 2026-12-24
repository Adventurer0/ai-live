"""数字人形象目录：列表、缩略图、选择，以及转发引擎的形象生成任务。

形象由 LiveTalking 使用 data/avatars/<id>/ 目录（coords.pkl + full_imgs/face_imgs）。
切换形象需要重启引擎；控制器把选择写入 data/engine-avatar.txt，适配器启动时读取。
"""
import hashlib
import json
import os
import re
import urllib.error
import urllib.request
from pathlib import Path

AVATAR_ROOT = Path(os.environ.get("CTL_AVATAR_ROOT", r"D:\DigiLive\runtime\livetalking-v2.0.1\data\avatars"))
SELECT_FILE = Path(os.environ.get("CTL_AVATAR_SELECT", str(Path(__file__).resolve().parent.parent / "data" / "engine-avatar.txt")))
ID_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
IMAGE_EXT = (".jpg", ".jpeg", ".png", ".webp")


def _first_image(folder):
    if not folder.is_dir():
        return None
    for ext in IMAGE_EXT:
        files = sorted(folder.glob("*" + ext))
        if files:
            return files[0]
    return None


def avatar_path(avatar_id):
    avatar_id = str(avatar_id or "").strip()
    if not ID_RE.match(avatar_id):
        raise ValueError("形象 ID 不合法")
    p = (AVATAR_ROOT / avatar_id).resolve()
    if p.parent != AVATAR_ROOT.resolve() or not p.is_dir():
        raise ValueError("形象不存在")
    return p


# 选用原素材里的自然闭口帧作为静态封面。只对已核对的帧生效，
# 同名形象重新训练、文件缺失或内容改变时，仍按通用逻辑选取缩略图。
_PORTRAITS = {
    "model_1206": ("00000169.png", "474e369e17df6ca3abded8fb3ff18031422c681fdfc1072efcfabecd30ba252d"),
    "model_1207": ("00000233.png", "96e931731c94ab852024e29913abf7c12cde584775430eef690201f767e8220c"),
}


def thumb_path(avatar_id):
    p = avatar_path(avatar_id)
    preferred = _PORTRAITS.get(p.name)
    if preferred:
        name, fingerprint = preferred
        frame = p / "full_imgs" / name
        try:
            if frame.is_file() and frame.stat().st_size <= 2_000_000 and hashlib.sha256(frame.read_bytes()).hexdigest() == fingerprint:
                return frame
        except OSError:
            pass
    return _first_image(p / "full_imgs") or _first_image(p / "face_imgs")


def list_avatars(current=""):
    out = []
    if not AVATAR_ROOT.is_dir():
        return out
    for d in sorted(AVATAR_ROOT.iterdir(), key=lambda x: x.name.lower()):
        if not d.is_dir() or d.name.startswith("."):
            continue
        if not ((d / "coords.pkl").exists() or (d / "full_imgs").is_dir()):
            continue
        imgs = list((d / "full_imgs").glob("*")) if (d / "full_imgs").is_dir() else []
        thumb = _first_image(d / "full_imgs") or _first_image(d / "face_imgs")
        out.append({
            "id": d.name,
            "name": d.name,
            "current": d.name == current,
            "frames": len(imgs),
            "has_coords": (d / "coords.pkl").exists(),
            "thumb": f"/v1/avatars/thumb?id={d.name}" if thumb else "",
            "updated_at": int(d.stat().st_mtime),
        })
    return out


def select(avatar_id):
    p = avatar_path(avatar_id)
    SELECT_FILE.parent.mkdir(parents=True, exist_ok=True)
    SELECT_FILE.write_text(p.name, encoding="utf-8")
    return p.name


def current_select():
    try:
        return SELECT_FILE.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def _engine_json(url, timeout=20):
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as e:
        raise ValueError(f"引擎 HTTP {e.code}")
    except Exception as e:
        raise ValueError(f"引擎不可达：{e}")


def list_tasks(engine_base):
    return _engine_json(engine_base.rstrip("/") + "/api/avatar/tasks", timeout=15)


def generate(engine_base, raw_body, content_type, timeout=120):
    req = urllib.request.Request(engine_base.rstrip("/") + "/api/avatar/task", data=raw_body,
                                 method="POST", headers={"Content-Type": content_type,
                                                          "Content-Length": str(len(raw_body))})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            detail = e.read().decode("utf-8", "replace")[:300]
        except Exception:
            pass
        raise ValueError(f"形象生成任务提交失败：HTTP {e.code} {detail}".strip())
    except Exception as e:
        raise ValueError(f"形象生成任务提交失败：{e}")
