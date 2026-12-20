"""Limit only the Windows server process. Imports never change the caller's affinity."""
import os
import sys
from threading import Thread
import time

from .windows_cpu import Desktop, WindowsHost

_IDLE_SECONDS = 15
_controller = None


def _subset(inherited, system, percent):
    """Keep at least one logical processor, never widen an inherited restriction."""
    limit = max(1, system.bit_count() * percent // 100)
    mask = inherited & system
    while mask.bit_count() > limit:
        mask &= mask - 1
    return mask


def _bounded(name, maximum):
    try:
        value = int(os.environ.get(name, ""))
    except ValueError:
        return maximum
    return min(maximum, value) if value > 0 else maximum


def _other_load(previous, current):
    """Subtract Akasha's own work so an indexing job cannot keep toggling its own budget."""
    idle, total, own = (new - old for old, new in zip(previous, current))
    if total <= 0 or not 0 <= idle <= total or not 0 <= own <= total:
        return 1.
    return max(0., (total - idle - own) / total)


class _Controller:
    def __init__(self, host, desktop, limited, inherited, workers, maximum):
        self.host, self.desktop = host, desktop
        self.limited, self.inherited = limited, inherited
        self.workers, self.maximum = workers, maximum
        self.boosted = False
        self.since = self.previous = None

    def poll(self, now):
        current, _ = self.host.masks()
        if current != (self.inherited if self.boosted else self.limited):
            # A user or the host changed affinity. Do not override it.
            self.boosted = False
            return False
        sample = self.host.times()
        load = _other_load(self.previous, sample) if self.previous is not None else 1.
        self.previous = sample
        if load < (.15 if self.boosted else .10) and self.desktop.quiet():
            if self.since is None:
                self.since = now
        else:
            self.since = None
        boost = self.since is not None and now - self.since >= _IDLE_SECONDS
        if boost != self.boosted:
            self.host.set_mask(self.inherited if boost else self.limited)
            self.boosted = boost
        return True

    def _restore_limit(self):
        if not self.boosted:
            return
        self.boosted = False
        while True:
            try:
                if self.host.masks()[0] == self.inherited:
                    self.host.set_mask(self.limited)
                return
            except OSError:
                time.sleep(1)

    def watch(self):
        try:
            while self.poll(time.monotonic()):
                time.sleep(1)
        except Exception as error:
            self._restore_limit()
            print(f"Akasha CPU: automatic adjustment unavailable ({type(error).__name__})",
                  file=sys.stderr, flush=True)


def threads():
    """Current inference budget. Previously supplied host limits always win."""
    if _controller and _controller.boosted:
        return _controller.maximum
    return quiet_threads()


def quiet_threads():
    return _controller.workers if _controller else _bounded("OMP_NUM_THREADS", 4)


def configure():
    global _controller
    if sys.platform != "win32" or _controller is not None:
        return
    from . import kure_openvino
    dedicated = kure_openvino.single_window()
    automatic = not dedicated and "AKASHA_CPU_PERCENT" not in os.environ
    try:
        percent = int(os.environ.get("AKASHA_CPU_PERCENT", "75" if dedicated else "25"))
        if not 1 <= percent <= 100:
            raise ValueError
    except ValueError:
        raise SystemExit("AKASHA_CPU_PERCENT는 1~100 사이의 정수로 지정하세요.") from None

    try:
        host = WindowsHost()
        inherited, system = host.masks()
        limited = _subset(inherited, system, percent)
        if limited != inherited:
            host.set_mask(limited)
        try:
            host.lower_priority()
        except OSError:
            print("Akasha CPU: could not lower scheduling priority", file=sys.stderr)
        cores = limited.bit_count()
        status = f"{cores}/{system.bit_count()} logical processors"
        automatic = automatic and limited != inherited
    except OSError as exc:
        automatic = False
        cores = 2
        status = f"affinity unavailable ({exc})"
    workers = min(4, max(1, cores - 1))
    if automatic:
        maximum = _bounded("OMP_NUM_THREADS", inherited.bit_count())
    for name in ("OMP_NUM_THREADS", "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS",
                 "NUMEXPR_NUM_THREADS", "RAYON_NUM_THREADS"):
        os.environ[name] = str(_bounded(name, workers))
    os.environ["TOKENIZERS_PARALLELISM"] = "false"
    if automatic:
        try:
            _controller = _Controller(host, Desktop(), limited, inherited, quiet_threads(), maximum)
            Thread(target=_controller.watch, daemon=True, name="akasha-cpu").start()
            status += f", idle up to {inherited.bit_count()} processors/{maximum} threads"
        except (AttributeError, OSError, RuntimeError):
            _controller = None
            status += ", automatic adjustment unavailable"
    print(f"Akasha CPU: {status}, inference threads={threads()}", file=sys.stderr, flush=True)
