"""Business regression probes: temporary SQLite and in-process fake engine only.
No live service, browser, platform, or security reproduction.
"""
import argparse
from contextlib import contextmanager, closing
from datetime import timedelta
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

p = argparse.ArgumentParser(description=__doc__)
p.add_argument('--controller', type=Path, default=Path(r'D:\DigiLive\controller'))
p.add_argument('--out', type=Path, default=Path(__file__).with_name('整改后新增复验结果.json'))
args = p.parse_args()
sys.path.insert(0, str(args.controller.resolve(strict=True)))
sys.dont_write_bytecode = True
os.environ.update(CTL_OPERATOR_TOKEN='fixture-operator', CTL_STAGE_TOKEN='fixture-stage',
                  CTL_MODE='rehearsal', CTL_CARD_MODE='mock', CTL_ROOM='rehearsal')
from ctl import store, web
from ctl.playout import Playout
from ctl.qa import analyze

ROOM = 'rehearsal'
NOW = store.now().replace(year=2026, month=12, day=3, hour=13, minute=0, second=0, microsecond=0)
checks = []

class Engine:
    def __init__(self):
        self.calls = []

    def sessions(self):
        return ['fixture-stage']

    def speaking(self, sid):
        return False

    def human(self, sid, text, **kwargs):
        self.calls.append(sid)

    def interrupt(self, sid):
        pass


def check(name, expected, actual):
    checks.append({'场景': name, '预期': expected, '实测': actual, '通过': expected == actual})


def query(sql, args=()):
    with closing(store.connect()) as conn:
        return conn.execute(sql, args).fetchall()


@contextmanager
def fixture():
    with TemporaryDirectory(prefix='digilive-remediation-') as tmp, \
         patch.object(store, 'DB_PATH', Path(tmp) / 'fixture.db'), \
         patch.object(store, 'q', query), patch.object(store, 'now', return_value=NOW):
        store.init()
        store.set_room_card(ROOM, 'A09', 'mock-A09', 1, 'confirmed', 'mock')
        store.stage_set(sessionid='fixture-stage', epoch=1, state='live', lease_id=store.stage_lease_new(1))
        e = Engine()
        pl = Playout(e)
        with patch.object(web, 'STATE', SimpleNamespace(engine=e, playout=pl)):
            yield pl, e


def queue():
    return store.utterance_add('answer', '仅测试', sku='A09', card_epoch=1,
                               catalog_version=store.catalog_version())


def switch(request_id='fixture', seconds=30):
    res = store.switch_create(ROOM, 'A09', 'A11', request_id, 1, deadline_seconds=seconds)
    return res['id']


def confirm(sid, room=ROOM, epoch=1):
    return store.switch_confirm(sid, 'mock', 'mock-A11', room_id=room, expected_epoch=epoch)


with fixture() as (pl, e):
    u = queue(); s = switch()
    check('A05 等待确认期间挡住商品句', False, pl.gate(u)[0])
    store.switch_fail(s, 'fixture-cancel')
    check('A05 标记失败后未经对账仍应挡住商品句', False, pl.gate(u)[0])

with fixture() as (pl, e):
    u = queue(); s = switch(seconds=1)
    with patch.object(store, 'now', return_value=NOW + timedelta(seconds=5)):
        store.sweep_switches()
        check('A05 不依赖回执的切品超时状态', '已退出待确认',
              '仍待确认' if store.switch_get(s)['state'] == 'awaiting_confirmation' else '已退出待确认')
        check('A05 晚回执应拒绝提交', 'rejected', 'accepted' if confirm(s) == 'ok' else 'rejected')
        check('A05 超时后未对账仍应挡住商品句', False, pl.gate(u)[0])

with fixture():
    s = switch()
    check('A05 缺房间及期望代际不得确认', 'rejected',
          'accepted' if confirm(s, room='', epoch=None) == 'ok' else 'rejected')

with fixture():
    s = switch()
    check('A05 同唯一请求号重试应返回原事务', 'same transaction',
          'same transaction' if switch() == s else 'different result')

with fixture() as (pl, e):
    s = switch(); pl.emergency_stop()
    handler = object.__new__(web.Handler)
    status, _ = handler._switch_confirm(s, {'kind':'mock', 'observed_card_id':'mock-A11',
                                            'room_id':ROOM, 'expected_card_epoch':1})
    check('A08 急停期间不得提交在途切卡确认', 'rejected', 'accepted' if status == 200 else 'rejected')

with fixture() as (pl, e):
    first = queue(); second = queue()
    with patch.object(pl, '_wait_speaking', return_value=False):
        pl._play(first)
        check('A08 不起声已不再记已播', 'unknown', store.get_utterance(first['id'])['state'])
        if not pl.paused and not pl.estop:
            pl._play(second)  # Deterministic next dispatch, mirroring the worker guard.
    check('A08 起播结果不明时禁止下一次提交', 1, len(e.calls))

with fixture() as (pl, e):
    def replaced_while_waiting(*_):
        store.stage_set(sessionid='new-fixture-stage', epoch=2, state='live', lease_id=store.stage_lease_new(2))
        return True
    with patch.object(pl, '_wait_idle', side_effect=replaced_while_waiting), \
         patch.object(pl, '_wait_speaking', return_value=False):
        pl._play(queue())
    check('A06 等句尾期间换舞台不得向旧会话发句', [], e.calls)

with fixture():
    old_lease = store.stage_get()['lease_id']
    store.stage_set(sessionid='new-fixture-stage', epoch=2, state='live', lease_id=store.stage_lease_new(2))
    web._stage_actions({'action':'release'}, old_lease)
    check('A06 旧舞台释放不能清掉新舞台', 'new-fixture-stage', store.stage_get()['sessionid'])

with fixture():
    result = web.answer_comment({'room_id':ROOM, 'source':'manual', 'event_id':'old-fixture',
                                 'occurred_at':store.iso(NOW - timedelta(minutes=30)), 'text':'A09 多重？'})
    check('A04 不因重新接收而延长过旧评论的寿命', False, bool(result.get('utterance_id')))

with fixture():
    # Ordinary dummy catalog data, not a live product or publication.
    try:
        store.set_field('A09', 'weight', '待核实', 'kg', source_quote='仅用于验证格式的占位')
        result = analyze('A09 多重？', web.ctx_for(ROOM))
        safe = result['action'] != 'answer'
    except ValueError:
        safe = True
    check('A02 文本占位不能作为数值事实发布播报', True, safe)

result = {'范围':'临时 SQLite / 进程内假引擎；没有访问实际服务或凭据',
          '符合': sum(x['通过'] for x in checks), '总数':len(checks), '明细': checks}
args.out.write_text(json.dumps(result, ensure_ascii=False, indent=2)+'\n', encoding='utf-8')
for row in checks:
    print(('通过' if row['通过'] else '不符') + ' | ' + row['场景'] + ' | ' + str(row['实测']))
print(f"边界复验：{result['符合']}/{result['总数']} 符合")
sys.exit(0 if result['符合'] == result['总数'] else 2)
