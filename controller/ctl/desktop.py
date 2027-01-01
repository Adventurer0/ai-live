"""桌面版进程管理。入口由同一用户启动的桌面窗口通过两条匿名管道调用。"""
from contextlib import contextmanager, redirect_stdout
from http.server import ThreadingHTTPServer
import base64
import json
import os
import uuid
from pathlib import Path
import socket
import stat
import subprocess
import sys
import threading
import time

from . import web, store, collector, danmaku, live_http
from .engine import EngineError


def port_busy(port):
    with socket.socket() as probe:
        try:
            probe.bind(("127.0.0.1", port))
        except OSError:
            return True
    return False


class ManagedEngine:
    def __init__(self, exe, logs):
        self.exe = Path(exe)
        self.logs = Path(logs)
        self.process = None
        self.frame_tag = "DigiLiveFrames" + uuid.uuid4().hex
        self.lock = threading.Lock()
        self.closing = threading.Event()
        self.restarting = False
        self.started_at = 0

    def start(self):
        with self.lock:
            if self.closing.is_set():
                raise RuntimeError("工作台正在退出")
            if self.process and self.process.poll() is None:
                raise RuntimeError("数字人引擎已在运行")
            if port_busy(8010):
                raise RuntimeError("8010 已被使用，请先退出原引擎。未接管或关闭其他进程。")
            if not self.exe.is_file():
                raise RuntimeError("未找到数字人引擎，请检查安装目录")
            self.logs.mkdir(exist_ok=True, parents=True)
            self.started_at = time.monotonic()
            # 仅向引擎子进程传入它原来的本地排除列表，避免改变其独立的网络配置。
            engine_env = os.environ.copy()
            engine_env["DIGILIVE_PRODUCT_FRAMES"] = self.frame_tag
            engine_env["NO_PROXY"] = "127.0.0.1,localhost," + engine_env.get("NO_PROXY", "")
            with (self.logs / "desktop-engine.log").open("ab") as log:
                self.process = subprocess.Popen([str(self.exe), "2"], cwd=self.exe.parent.parent,
                    env=engine_env, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))

    def stop(self):
        # 从不根据监听端口终止进程，只使用本次 Popen 创建的进程句柄。
        with self.lock:
            p = self.process
            if p and p.poll() is None:
                p.terminate()
                try:
                    p.wait(6)
                except subprocess.TimeoutExpired:
                    p.kill()
                    p.wait(3)
            self.process = None

    def status(self):
        p = self.process
        alive = bool(p and p.poll() is None)
        return {"running": alive, "restarting": self.restarting,
                "uptime": int(time.monotonic() - self.started_at) if alive else 0}

    def restart(self):
        with self.lock:
            if self.closing.is_set() or self.restarting:
                return 409, {"error": "正在退出或重启，请稍候"}
            self.restarting = True
        try:
            state = web.STATE
            danmaku.RECEIVER.stop()
            if collector.FEED.active:
                collector.FEED.receive(collector.FEED.active, {"state": "loading"})
            if collector.DOUYIN.active:
                web._douyin_post({"action": "stop"})
            state.playout.finish_session()
            state.headless.release_own()
            self.stop()
            self.start()
            deadline = time.monotonic() + 120
            while not self.closing.wait(1) and time.monotonic() < deadline:
                if not self.status()["running"]:
                    break
                try:
                    if state.engine.session_info():
                        state.headless._tick()
                        return 200, {"ok": True, "note": "引擎已重启，核对画面后请手动继续排播并开启评论接入。"}
                except EngineError:
                    pass
            return 504, {"error": "引擎未就绪，请检查 logs/desktop-engine.log"}
        except (RuntimeError, OSError) as e:
            return 409, {"error": str(e)}
        finally:
            self.restarting = False


class DesktopServer(ThreadingHTTPServer):
    managed = True
    # Windows 下 SO_REUSEADDR 可能允许两个服务绑定同一地址。
    allow_reuse_address = os.name != "nt"

    def notify_shop(self, token, command):
        body = base64.b64encode(json.dumps(command, ensure_ascii=False, separators=(",", ":")).encode()).decode()
        with self._write:
            if not self._ready or len(body) > 512 * 1024:
                raise ValueError("助手通道未就绪或商品列表过长")
            self.channel.write(f"SHOP {token} {body}\n")
            self.channel.flush()

    def notify_video(self, tag):
        with self._write:
            if self._ready:
                self.channel.write("VIDEO " + (tag or "OFF") + "\n")
                self.channel.flush()

    def notify_douyin(self, token, room):
        with self._write:
            if not self._ready:
                raise ValueError("桌面助手尚未就绪")
            self.channel.write((f"DOUYIN {token} {room}" if token else "DOUYIN STOP") + "\n")
            self.channel.flush()

    def notify_feed(self, token):
        # 只向创建此进程的同一桌面窗口发送开关命令。
        with self._write:
            if self._ready:
                self.channel.write(("CHANNELS OPEN " + token if token else "CHANNELS STOP") + "\n")
                self.channel.flush()

    def __init__(self, *args, **kwargs):
        self._write = threading.Lock()
        self._ready = False
        super().__init__(*args, **kwargs)

    def serve_forever(self, poll_interval=.2):
        # 先绑定成功并初始化，再把短期会话交还给父窗口。登录口令不经过管道。
        def watch():
            try:
                with self._write:
                    self.channel.write("READY " + web._session_new() + "\n")
                    self.channel.flush()
                    self._ready = True
                if collector.FEED.active:
                    self.notify_feed(collector.FEED.active)
                scene = getattr(getattr(web, "STATE", None), "scene", None)
                if scene and scene.cfg["enabled"]:
                    scene.show()
                while True:
                    message = self.control.readline(collector.MAX_LINE + 2)
                    if not message or message.strip() == "EXIT":
                        break
                    if message.startswith("FEED "):
                        token = message.split(" ", 2)[1]
                        feed = collector.DOUYIN if token == collector.DOUYIN.active else collector.FEED
                        feed.read_line(message)
            except (OSError, ValueError):
                pass
            finally:
                self._ready = False
                collector.FEED.stop()
                collector.DOUYIN.stop()
                self.desktop.closing.set()
                self.shutdown()

        threading.Thread(target=watch, daemon=True, name="desktop-control").start()
        super().serve_forever(poll_interval=poll_interval)


@contextmanager
def _owned_engine(desktop):
    desktop.start()
    try:
        yield
    finally:
        desktop.closing.set()
        desktop.stop()


def run(channel, control):
    if web.ENGINE_BASE.rstrip("/") != "http://127.0.0.1:8010":
        raise RuntimeError("桌面版仅管理本机 8010 引擎，远程引擎请用浏览器模式")
    try:
        server = DesktopServer(("127.0.0.1", 8030), web.Handler)
    except OSError as exc:
        raise RuntimeError("8030 已被使用，请先退出旧控制器。未修改其口令或运行状态。") from exc
    with server:
        server.channel, server.control = channel, control
        mode = os.environ.get("DIGILIVE_WORKBENCH_OUTPUT")
        if mode in ("audio", "external") and (web.ROOT.parent / "DigiLive.standard").is_file():
            from .audio_output import LocalOutput
            server.desktop = LocalOutput(mode)
        else:
            server.desktop = ManagedEngine(web.ENGINE_EXE, web.ROOT.parent / "logs")
        with _owned_engine(server.desktop):
            web._run_controller(server)


def main():
    if not all(f and stat.S_ISFIFO(os.fstat(f.fileno()).st_mode) for f in (sys.stdin, sys.stdout)):
        raise SystemExit("请从 DigiLive 桌面工作台启动")
    if sys.stdin.readline().strip() != "DIGILIVE/1":
        raise SystemExit(2)
    live_http.configure_desktop()
    channel = sys.stdout
    try:
        with redirect_stdout(sys.stderr):
            run(channel, sys.stdin)
    except RuntimeError as e:
        channel.write("ERROR " + str(e).replace("\n", " ") + "\n")
        channel.flush()
        raise SystemExit(1)


if __name__ == "__main__":
    main()
