"""Worker-thread errors must reach the console with their real cause.

The GUI thread used to log traceback.format_exc() after taking the exception
off the queue. No exception is live there, so the console only ever said
'RUNTIME ERROR in worker thread: NoneType: None' and the real fault (e.g. a
Lake Shore 340 Sensor B read failing) was lost.
"""
import os
import queue
import threading
import traceback

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PICA = os.path.join(REPO_ROOT, "pica")
BAD = "RUNTIME ERROR in worker thread: {traceback.format_exc()}"


def test_no_module_logs_format_exc_outside_the_except_block():
    offenders = []
    for root, _dirs, files in os.walk(PICA):
        for name in files:
            if name.endswith(".py"):
                path = os.path.join(root, name)
                with open(path, encoding="utf-8", errors="replace") as fh:
                    if BAD in fh.read():
                        offenders.append(os.path.relpath(path, REPO_ROOT))
    assert not offenders, offenders


def test_fixed_formatting_prints_the_cause_from_another_thread():
    q = queue.Queue()

    def worker():
        try:
            float("garbage reply")          # stand-in for a bad KRDG? B
        except Exception as e:
            q.put(e)

    t = threading.Thread(target=worker)
    t.start()
    t.join()
    data = q.get_nowait()
    old = traceback.format_exc()
    new = "".join(traceback.format_exception(
        type(data), data, data.__traceback__))
    assert "NoneType: None" in old
    assert "ValueError" in new and "garbage reply" in new
    assert "worker" in new                  # the worker's frame is kept


if __name__ == "__main__":
    test_no_module_logs_format_exc_outside_the_except_block()
    test_fixed_formatting_prints_the_cause_from_another_thread()
    print("ok")
