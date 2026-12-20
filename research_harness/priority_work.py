"""Priority dispatch for the deployment background queue.

A task may post a continuation before returning. Interactive work can then
run before the next page of a document scan.
"""
from itertools import count
from queue import PriorityQueue
from threading import Lock, Thread
import traceback


class PriorityWorkQueue:
    def __init__(self, workers=1):
        self._queue = PriorityQueue()
        self._sequence = count()
        self._lock = Lock()
        self._closed = False
        self._threads = [Thread(target=self._run, daemon=True, name=f"guest-work-{index}")
                         for index in range(workers)]
        for thread in self._threads:
            thread.start()

    def submit(self, call, *args, priority=0):
        with self._lock:
            if self._closed:
                raise RuntimeError("Background queue is closed")
            self._queue.put((priority, next(self._sequence), call, args))

    def _run(self):
        while True:
            _, _, call, args = self._queue.get()
            try:
                if call is None:
                    return
                call(*args)
            except Exception:
                traceback.print_exc()
            finally:
                self._queue.task_done()

    def shutdown(self):
        with self._lock:
            if self._closed:
                return
            self._closed = True
            for _ in self._threads:
                self._queue.put((float("inf"), next(self._sequence), None, ()))
        for thread in self._threads:
            thread.join()
