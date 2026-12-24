"""安装版在导入控制器前固定本机路径，不读取开发版或旧直播后台的凭据。"""
import os
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[2]
AVATARS = ROOT / "runtime/livetalking-v2.0.1/data/avatars"


def configure(external=False):
    if not (ROOT / "DigiLive.install").is_file():
        raise RuntimeError("请从安装目录运行 DigiLive.exe")
    for key in tuple(os.environ):
        if key.upper().startswith(("CTL_", "DIGILIVE_", "NODE_")):
            del os.environ[key]
    data = ROOT / "controller/data"
    data.mkdir(parents=True, exist_ok=True)
    (ROOT / "logs").mkdir(exist_ok=True)
    # 旧配置导入器只接受文件，目录值让安装版明确跳过旧后台。
    os.environ.update(CTL_ENGINE_EXE=str(ROOT / "tools/LocalEngine.exe"), CTL_AVATAR_ROOT=str(AVATARS),
                      CTL_LEGACY_DB=str(data), DIGILIVE_AV_LOG=str(ROOT / "logs/av-sync.log"),
                      DIGILIVE_NODE=str(ROOT / "build/local-runtime/node/node.exe"),
                      DIGILIVE_PYTHON=sys.executable, DIGILIVE_FFMPEG=str(ROOT / "controller/tools/ffmpeg.exe"))
    from . import store
    # 独立工作台默认只使用本机音频。只有操作者从专用入口启动才接入已有引擎。
    if (ROOT / "DigiLive.standard").is_file():
        (data / "DigiLive.standard-profile").touch(exist_ok=True)
        os.environ["DIGILIVE_WORKBENCH_OUTPUT"] = "external" if external else "audio"
        store.DEFAULT_CONFIG["avatar_id"] = ""
        store.DEFAULT_CONFIG["llm"]["mode"] = "auto"
        store.DEFAULT_CONFIG["break_in"].update(soft=False, wait_ready=True)
        store.DEFAULT_CONFIG["interaction"]["scope"] = "product"
        return
    (data / "DigiLive.profile").touch(exist_ok=True)
    store.DEFAULT_CONFIG["avatar_id"] = "model_1206"
    selected = data / "engine-avatar.txt"
    if not selected.exists():
        saved = "model_1206"
        if store.DB_PATH.is_file() and store.q1("SELECT 1 FROM sqlite_master WHERE type='table' AND name='meta'"):
            saved = str(store.config()["avatar_id"])
        if not re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.-]{0,63}", saved) or not (AVATARS / saved / "coords.pkl").is_file():
            saved = "model_1206"
        with selected.open("x", encoding="utf-8") as out:
            out.write(saved)
    store.DEFAULT_CONFIG["avatar_id"] = selected.read_text(encoding="utf-8").strip()
    store.DEFAULT_CONFIG["llm"]["mode"] = "auto"
    store.DEFAULT_CONFIG["break_in"].update(soft=False, wait_ready=True)
    store.DEFAULT_CONFIG["interaction"]["scope"] = "all"


if __name__ == "__main__":
    configure(external=sys.argv[1:] == ["--external"])
    from .desktop import main
    main()
