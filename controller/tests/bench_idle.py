"""离线计时。临时库模拟长时间开播后货架待核对、循环空等的调度开销。"""
from contextlib import nullcontext
from pathlib import Path
import os
import statistics
import sys
import tempfile
import time
from unittest.mock import patch


def main():
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    with tempfile.TemporaryDirectory() as temp:
        with patch.dict(os.environ, CTL_DATA=temp, CTL_DB=str(Path(temp)/"fixture.db")):
            from ctl import playout, store
            with patch.object(store,"DB_PATH",Path(temp)/"fixture.db"), patch.object(store,"LEGACY_DB",Path(temp)/"none"):
                store.init()
                store.set_room_card("rehearsal","SAMPLE","mock-SAMPLE",1,"confirmed","mock")
                player = playout.Playout(None)
                player.loop = True
                player.shelf_warning = lambda sku: "等待核对"
                for count in (0, 30000):
                    if count:
                        store.tx(lambda c: c.executemany(
                            "INSERT INTO utterance(id,kind,text,state,created_at) VALUES(?, 'script', ?, 'played', ?)",
                            ((str(i), "样例口播" * 20, store.iso()) for i in range(count))))
                    samples = []
                    with patch.object(store, "connect", wraps=store.connect) as opens:
                        with getattr(store,"worker_reads",nullcontext)():
                            for _ in range(80):
                                start = time.perf_counter()
                                if player._sync()["estop"] or player._claim_next():
                                    raise AssertionError("unexpected dispatch")
                                player._auto_fill()
                                samples.append((time.perf_counter()-start)*1000)
                    print(f"history={count} polls={len(samples)} opens={opens.call_count} "
                          f"median_ms={statistics.median(samples):.3f} p95_ms={sorted(samples)[75]:.3f}")


if __name__ == "__main__":
    main()
