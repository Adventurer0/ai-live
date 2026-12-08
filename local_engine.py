"""Loopback-only adapter for the exact Windows package copied for this workstation.

Uses the bundled CPython/modules as provided. Does not patch or execute app.exe as a
Windows program, modify its archived code, change firewall policy, or load .env.
"""
import sys
import os
import marshal
import zlib

EXPECTED_APP_SIZE = 83140469
COOKIE_BYTES = 88
ITEM_BYTES = 18
MAGIC = b'MEI\x0c\x0b\x0a\x0b\x0e'


def uint(data, offset):
    return int.from_bytes(data[offset:offset+4], 'big')


def boot_archive():
    path = os.path.abspath('app.exe')
    with open(path, 'rb') as source:
        if os.fstat(source.fileno()).st_size != EXPECTED_APP_SIZE:
            raise RuntimeError('This adapter expects the supplied LiveTalking Windows build; restore app.exe before retrying.')
        # The signed/unsigned EXE may have padding at the archive tail.
        source.seek(-4096, os.SEEK_END)
        head = source.tell()
        tail = source.read()
        cookie = tail.rfind(MAGIC)
        if cookie < 0:
            raise RuntimeError('Bundle archive not found')
        length, toc, size, pyver = (uint(tail, cookie+n) for n in (8, 12, 16, 20))
        if pyver != 312:
            raise RuntimeError('Unexpected Python version in bundle')
        start = head + cookie + COOKIE_BYTES - length
        source.seek(start + toc)
        data = source.read(size)
        table = []
        i = 0
        while i < len(data):
            step, offset, stored, raw = (uint(data, i+n) for n in (0, 4, 8, 12))
            compressed, kind = data[i+16], data[i+17:i+18]
            if step < ITEM_BYTES or i + step > len(data) or offset + stored > toc:
                raise RuntimeError('Invalid package entry')
            name = data[i+ITEM_BYTES:i+step].split(b'\0', 1)[0].decode('utf-8')
            table.append((name, kind, offset, stored, raw, compressed))
            i += step
        sys.frozen = True
        sys._MEIPASS = os.path.abspath('_internal')
        sys.prefix = sys.exec_prefix = sys.base_prefix = sys.base_exec_prefix = sys._MEIPASS
        offset = next(entry[2] for entry in table if entry[0] == 'PYZ.pyz')
        sys._pyinstaller_pyz = f'{path}?{start + offset}'
        sys.path[:] = [os.path.join(sys._MEIPASS, 'base_library.zip'), sys._MEIPASS]

        def get(entry):
            _, _, offset, stored, raw, compressed = entry
            source.seek(start + offset)
            body = source.read(stored)
            if compressed:
                body = zlib.decompress(body)
            if len(body) != raw:
                raise RuntimeError('Incomplete package entry')
            return marshal.loads(body)

        for entry in table:
            name, kind = entry[:2]
            if kind == b'm' and (name == 'struct' or name.startswith('pyimod')):
                mod = type(sys)(name)
                mod.__file__ = os.path.join(sys._MEIPASS, name + '.pyc')
                sys.modules[name] = mod
                exec(get(entry), vars(mod))
        sys.modules['pyimod02_importers'].install()
        sys.modules['pyimod03_ctypes'].install()
        if os.name == 'nt':
            sys.modules['pyimod04_pywin32'].install()
        for entry in table:
            name, kind = entry[:2]
            if kind == b's' and name.startswith('pyi_rth_') and name != 'pyi_rth_multiprocessing':
                exec(get(entry), {'__name__': '__main__', '__file__': os.path.join(sys._MEIPASS, name + '.py')})
        return get(next(entry for entry in table if entry[:2] == ('app', b's')))


_dll_dir = os.add_dll_directory(os.path.abspath('_internal'))
# Keep in-memory JIT enabled. The bundled librosa decorators are handled below.
os.environ['NUMBA_DISABLE_JIT'] = '0'
code = boot_archive()

from aiohttp import web
import aiortc.rtcicetransport as ice_transport
import aioice.ice as ice
from functools import wraps
import numba


def no_disk_cache(decorator):
    @wraps(decorator)
    def apply(*args, **kwargs):
        kwargs['cache'] = False
        return decorator(*args, **kwargs)
    return apply


# A frozen build has no source path for librosa's normal on-disk JIT cache.
numba.jit = no_disk_cache(numba.jit)
numba.njit = no_disk_cache(numba.njit)
numba.guvectorize = no_disk_cache(numba.guvectorize)
numba.vectorize = no_disk_cache(numba.vectorize)
# Warm the audio feature path now, so a portable packaging error does not masquerade
# as a connected browser with a frozen video frame.
from numpy import zeros, float32
from avatars.wav2lip import audio as lip_audio
lip_audio.melspectrogram(zeros(3200, dtype=float32))


class LocalSite(web.TCPSite):
    def __init__(self, runner, host=None, port=None, *args, **kwargs):
        super().__init__(runner, '127.0.0.1', port, *args, **kwargs)


@web.middleware
async def local_http(request, handler):
    hosts = {'127.0.0.1:8010', 'localhost:8010'}
    origins = {'http://' + host for host in hosts}
    if (request.host.lower() not in hosts
            or (request.method not in {'GET', 'HEAD'} and request.headers.get('Sec-Fetch-Site') == 'cross-site')
            or request.headers.get('Origin', '') not in origins | {''}):
        raise web.HTTPForbidden(text='This preview only accepts same-machine requests.')
    return await handler(request)


class LocalRunner(web.AppRunner):
    def __init__(self, app, *args, **kwargs):
        app.middlewares.insert(0, local_http)
        super().__init__(app, *args, **kwargs)


web.AppRunner = LocalRunner
web.TCPSite = LocalSite
# No STUN/TURN or non-loopback ICE socket for the single-machine rehearsal.
ice_transport.connection_kwargs = lambda _servers: {}
ice.get_host_addresses = lambda use_ipv4, use_ipv6: ['127.0.0.1'] if use_ipv4 else []

# A small batch trades peak throughput for lower latency and lower memory on a 4 GB GPU.
mode = sys.argv[1:] or ['2']
if len(mode) != 1 or mode[0] not in {'1', '2', '4', '8'}:
    raise SystemExit('Usage: LocalEngine.exe [1|2|4|8]')
def _choice(path, default, pattern):
    try:
        with open(path, 'r', encoding='utf-8') as f:
            value = f.read().strip()
    except OSError:
        return default
    return value if value and pattern.match(value) else default

import re
_avatar = _choice(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                               'controller', 'data', 'engine-avatar.txt'),
                  'wav2lip256_avatar1', re.compile(r'^[A-Za-z0-9_.-]{1,64}$'))
_voice = _choice(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                              'controller', 'data', 'engine-voice.txt'),
                 'zh-CN-XiaoxiaoNeural', re.compile(r'^[A-Za-z0-9_.:-]{1,80}$'))
sys.argv[:] = ['LiveTalking', '--model', 'wav2lip', '--avatar_id', _avatar,
               '--batch_size', mode[0], '--tts', 'edgetts', '--REF_FILE', _voice,
               '--listenport', '8010', '--transport', 'webrtc', '--max_session', '1']
def install_current_edge_tts():
    """Load a current edge_tts (v2 Sec-MS-GEC token) in place of the frozen 7.2.8.

    The bundled 7.2.8 signs requests the way the service no longer accepts, so every
    realtime synthesis request fails with a websocket 403. The replacement is a plain
    Python package kept next to this adapter; it is loaded into sys.modules before the
    vendor app runs, so tts/edge.py imports it instead of the archived copy.
    """
    import importlib.util
    tools = os.path.dirname(os.path.abspath(__file__))
    pkg_dir = os.path.join(tools, 'edge_tts_742', 'edge_tts')
    init = os.path.join(pkg_dir, '__init__.py')
    if not os.path.isfile(init):
        return
    order = ('version', 'constants', 'exceptions', 'typing', 'srt', 'config',
             'text', 'protocol', 'drm', 'network', 'communicate', 'voices', 'submaker')
    spec = importlib.util.spec_from_file_location('edge_tts', init,
                                                  submodule_search_locations=[pkg_dir])
    package = importlib.util.module_from_spec(spec)
    sys.modules['edge_tts'] = package
    for name in order:
        sub = importlib.util.spec_from_file_location('edge_tts.' + name,
                                                     os.path.join(pkg_dir, name + '.py'))
        module = importlib.util.module_from_spec(sub)
        sys.modules['edge_tts.' + name] = module
        sub.loader.exec_module(module)
    spec.loader.exec_module(package)


install_current_edge_tts()

app = {'__name__': 'digilive_vendor_app', '__file__': os.path.abspath('app.py')}
exec(code, app)
app['main']()
