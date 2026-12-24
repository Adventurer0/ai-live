"""给直播中需要等待的联网操作限定总时长。后台只计算结果，不能自行入队或播报。"""
from queue import Empty, Queue
import threading
import time


class ReplyTimeout(TimeoutError):
    pass


class ReplyBudget:
    def __init__(self, name, seconds, workers=2):
        self.name = name
        self.seconds = seconds
        self.slots = threading.BoundedSemaphore(workers)

    def call(self, func, *args, **kwargs):
        # HTTP 的 socket 超时仅限制单次等待，DNS、重定向或断续回包都可能超出它。
        # 只在当前调用内取结果。超时返回后，迟到的线程只能释放自己的名额。
        deadline = time.monotonic() + self.seconds
        if not self.slots.acquire(blocking=False):
            raise ReplyTimeout(self.name)
        result = Queue(maxsize=1)

        def run():
            try:
                if time.monotonic() >= deadline:
                    raise ReplyTimeout(self.name)
                value = func(*args, **kwargs)
            except Exception as error:
                result.put_nowait((False, error))
            else:
                result.put_nowait((True, value))
            finally:
                self.slots.release()

        try:
            threading.Thread(target=run, daemon=True, name=self.name).start()
        except RuntimeError as error:
            self.slots.release()
            raise ReplyTimeout(self.name) from error
        try:
            ok, value = result.get(timeout=max(0, deadline - time.monotonic()))
        except Empty:
            raise ReplyTimeout(self.name) from None
        if not ok:
            raise value
        return value


MODEL = ReplyBudget("live-model", 14)
VOICE = ReplyBudget("live-voice", 4)
