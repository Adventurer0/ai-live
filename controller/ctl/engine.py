"""LiveTalking 引擎客户端：只用已核实的 /human /humanaudio /is_speaking /interrupt_talk /offer。"""
import json
import urllib.error
import urllib.request
import uuid


class EngineError(Exception):
    pass


class Engine:
    def __init__(self, base="http://127.0.0.1:8010", timeout=10):
        self.base = base.rstrip("/")
        self.timeout = timeout

    def _post(self, path, payload, host=None):
        url = self.base + path
        headers = {"Content-Type": "application/json"}
        if host:
            headers["Host"] = host
        req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"),
                                     headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                body = r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            raise EngineError(f"{path} HTTP {e.code}")
        except Exception as e:  # 连接失败、超时
            raise EngineError(f"{path} 不可达：{e}")
        try:
            data = json.loads(body)
        except ValueError:
            raise EngineError(f"{path} 返回非 JSON")
        if isinstance(data, dict) and data.get("code") not in (None, 0):
            raise EngineError(f"{path} 失败：{data.get('msg') or data}")
        return data

    def sessions(self):
        """引擎当前活动会话；用于发现浏览器关闭后残留的登记。"""
        req = urllib.request.Request(self.base + "/api/admin/sessions",
                                     headers={"Host": self.base.split("://", 1)[1]})
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                data = json.loads(r.read().decode("utf-8", "replace"))
        except urllib.error.HTTPError as e:
            raise EngineError(f"/api/admin/sessions HTTP {e.code}")
        except Exception as e:
            raise EngineError(f"/api/admin/sessions 不可达：{e}")
        items = (data.get("data") or {}).get("sessions") if isinstance(data, dict) else None
        if items is None:
            raise EngineError("/api/admin/sessions 返回格式不符")
        return [str(item.get("sessionid")) for item in items]

    def session_info(self):
        """引擎会话明细（含 transport）：virtualcam 直出时靠 transport 识别无浏览器会话。"""
        req = urllib.request.Request(self.base + "/api/admin/sessions",
                                     headers={"Host": self.base.split("://", 1)[1]})
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                data = json.loads(r.read().decode("utf-8", "replace"))
        except urllib.error.HTTPError as e:
            raise EngineError(f"/api/admin/sessions HTTP {e.code}")
        except Exception as e:
            raise EngineError(f"/api/admin/sessions 不可达：{e}")
        items = (data.get("data") or {}).get("sessions") if isinstance(data, dict) else None
        if items is None:
            raise EngineError("/api/admin/sessions 返回格式不符")
        return [item for item in items if isinstance(item, dict)]

    def ping(self):
        """不依赖 stage 会话的真实可达性探测。"""
        req = urllib.request.Request(self.base + "/", headers={"Host": self.base.split("://", 1)[1]})
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return 200 <= r.status < 500
        except urllib.error.HTTPError as e:
            return 200 <= e.code < 500
        except Exception as e:
            raise EngineError(f"引擎不可达：{e}")

    def human(self, sessionid, text, voice=None, interrupt=False):
        payload = {"sessionid": str(sessionid), "type": "echo", "interrupt": bool(interrupt), "text": text}
        if voice:
            payload["tts"] = {"ref_file": voice}
        return self._post("/human", payload)

    def speaking(self, sessionid):
        data = self._post("/is_speaking", {"sessionid": str(sessionid)})
        d = data.get("data", data)
        if isinstance(d, bool):
            return d
        if isinstance(d, dict):
            return bool(d.get("speaking"))
        return bool(d)

    def speak_audio(self, sessionid, wav_bytes, timeout=60, text=None):
        """把 16k/mono/16bit PCM WAV 交给引擎驱动数字人（外部 TTS 用）。

        text 是可选的旁路字段：引擎只按音频说话，不看它；带上是为了让
        /humanaudio 请求可追溯（测试替身、日志排查都需要知道"这句是什么"）。
        """
        boundary = "----digilive" + uuid.uuid4().hex
        b = boundary.encode()
        parts = [
            b"--", b, b"\r\nContent-Disposition: form-data; name=\"sessionid\"\r\n\r\n",
            str(sessionid).encode(), b"\r\n",
        ]
        if text:
            parts += [
                b"--", b, b"\r\nContent-Disposition: form-data; name=\"text\"\r\n\r\n",
                str(text).encode("utf-8"), b"\r\n",
            ]
        parts += [
            b"--", b, b"\r\nContent-Disposition: form-data; name=\"file\"; filename=\"speech.wav\"\r\n",
            b"Content-Type: audio/wav\r\n\r\n", wav_bytes, b"\r\n",
            b"--", b, b"--\r\n",
        ]
        body = b"".join(parts)
        req = urllib.request.Request(self.base + "/humanaudio", data=body, method="POST",
                                     headers={"Content-Type": f"multipart/form-data; boundary={boundary}",
                                              "Host": self.base.split("://", 1)[1]})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                data = json.loads(r.read().decode("utf-8", "replace"))
        except urllib.error.HTTPError as e:
            raise EngineError(f"/humanaudio HTTP {e.code}")
        except Exception as e:
            raise EngineError(f"/humanaudio 不可达：{e}")
        if isinstance(data, dict) and data.get("code") not in (None, 0):
            raise EngineError(f"/humanaudio 失败：{data.get('msg') or data}")
        return data

    def interrupt(self, sessionid):
        return self._post("/interrupt_talk", {"sessionid": str(sessionid)})

    def offer(self, sdp, avatar="wav2lip256_avatar1"):
        """服务端代理 WebRTC 协商，避免浏览器跨源被引擎的 Host/Origin 校验拒绝。"""
        payload = {"sdp": sdp, "type": "offer", "avatar": avatar}
        data = self._post("/offer", payload, host=self.base.split("://", 1)[1])
        return data
