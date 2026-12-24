"""短时间复用直播问答的 HTTPS 连接。只复用空闲连接，不存请求、密钥或正文。"""
import http.client
import io
import ipaddress
import select
import threading
import time
import urllib.error
import urllib.parse
import urllib.request


def _local(host):
    if not host:
        return False
    if host.lower().rstrip(".") == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


class DesktopProxies(urllib.request.ProxyHandler):
    """只跳过本机回环地址，保留系统/用户对其他地址的代理选择。"""
    def proxy_open(self, req, proxy, scheme):
        if _local(urllib.parse.urlsplit(req.full_url).hostname):
            return None
        return super().proxy_open(req, proxy, scheme)


def configure_desktop():
    # Windows 下单独写 NO_PROXY 也足以使 getproxies() 不再读取系统设置。
    # 只在本机控制器进程安装此处理器，不改环境变量、系统代理或视频号助手。
    urllib.request.install_opener(urllib.request.build_opener(DesktopProxies()))


def _route(url):
    dest = urllib.parse.urlsplit(url)
    if (dest.scheme != "https" or not dest.hostname or dest.username is not None or
            dest.fragment or not dest.hostname.isascii() or ":" in dest.hostname):
        return None
    proxy = urllib.request.getproxies().get("https")
    via = None
    if proxy and not _local(dest.hostname) and not urllib.request.proxy_bypass(dest.netloc):
        # 只优化标准直连及本机不带认证的 HTTP 代理。其他设置沿用 urllib 原路径。
        route = urllib.parse.urlsplit(proxy)
        if (route.scheme != "http" or route.hostname not in ("127.0.0.1", "localhost", "::1")
                or route.username is not None or route.path not in ("", "/") or route.query or route.fragment):
            return None
        via = (route.hostname, route.port or 80)
    target = (dest.hostname, dest.port or 443)
    relative = urllib.parse.urlunsplit(("", "", dest.path or "/", dest.query, ""))
    return (target, via), relative


class LiveConnections:
    def __init__(self, limit=2, ttl=40):
        self.lock = threading.Lock()
        self.limit, self.ttl = limit, ttl
        self.available = []
        self.revision = 0

    def close(self):
        with self.lock:
            self.revision += 1
            idle, self.available = self.available, []
        for _, _, conn in idle:
            conn.close()

    def _acquire(self, key, timeout):
        with self.lock:
            while self.available:
                route, saved, conn = self.available.pop()
                sock = conn.sock
                if route == key and time.monotonic() - saved < self.ttl and sock is not None:
                    try:
                        # 对端主动关闭或尚有未读数据时换新连接，避免重复提交已发送的问题。
                        if not sock.pending() and not select.select([sock], [], [], 0)[0]:
                            conn.timeout = timeout
                            sock.settimeout(timeout)
                            return conn
                    except (OSError, ValueError):
                        pass
                conn.close()
        target, via = key
        conn = http.client.HTTPSConnection(*(via or target), timeout=timeout)
        if via:
            conn.set_tunnel(*target)
        return conn

    def post(self, url, body, headers, timeout):
        path = _route(url)
        if path is None:
            # 只有在尚未发起请求时允许调用方走通用传输。
            return None
        key, relative = path
        revision = self.revision
        conn = self._acquire(key, timeout)
        try:
            conn.request("POST", relative, body, {**headers, "Connection": "keep-alive"})
            with conn.getresponse() as response:
                if not 200 <= response.status < 300:
                    raise urllib.error.HTTPError(url, response.status, response.reason, response.headers,
                                                 io.BytesIO(response.read(2048)))
                data = response.read(1024 * 1024 + 1)
                if len(data) > 1024 * 1024:
                    raise ValueError("模型响应过大")
                reusable = not response.will_close and response.isclosed() and conn.sock is not None
            if reusable:
                with self.lock:
                    if revision == self.revision and len(self.available) < self.limit:
                        self.available.append((key, time.monotonic(), conn))
                        conn = None
            return data
        finally:
            if conn is not None:
                conn.close()


CHAT = LiveConnections()
