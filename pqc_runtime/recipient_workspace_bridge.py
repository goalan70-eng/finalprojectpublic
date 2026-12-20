"""Private stdio bridge from an Akasha Python backend to its ML-KEM codec."""

from contextlib import contextmanager, suppress
import json
from pathlib import Path
from queue import Empty, Queue
import subprocess
from threading import Thread

WORKER = Path(__file__).with_name("recipient-archive-worker.mjs")
MAX_MESSAGE_BYTES = 32 * 1024**2


class RecipientArchiveError(RuntimeError):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


def _exchange(worker, message, queue):
    try:
        worker.stdin.write(message)
        worker.stdin.flush()
    except OSError:
        queue.put({"error": "ARCHIVE_WORKER_FAILED"})
        return
    try:
        raw = worker.stdout.readline(MAX_MESSAGE_BYTES + 1)
        if not raw or len(raw) > MAX_MESSAGE_BYTES or not raw.endswith(b"\n"):
            queue.put({"error": "INVALID_WORKER_RESPONSE"})
            return
        reply = json.loads(raw)
        queue.put(reply if isinstance(reply, dict) else {"error": "INVALID_WORKER_RESPONSE"})
    except (OSError, ValueError):
        queue.put({"error": "INVALID_WORKER_RESPONSE"})


@contextmanager
def _operation(action, expected, options, *, node, timeout, passphrase=None):
    request = {"action": action, "options": options}
    if passphrase is not None:
        request["passphrase"] = passphrase
    message = (json.dumps(request, ensure_ascii=True) + "\n").encode("ascii")
    if len(message) > MAX_MESSAGE_BYTES:
        raise RecipientArchiveError("WORKER_REQUEST_TOO_LARGE")
    try:
        worker = subprocess.Popen([str(node), str(WORKER)], stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    except OSError:
        raise RecipientArchiveError("ARCHIVE_WORKER_UNAVAILABLE") from None
    with worker:
        result = Queue(maxsize=1)
        reader = Thread(target=_exchange, args=(worker, message, result), daemon=True)
        reader.start()
        completed = False
        try:
            try:
                reply = result.get(timeout=timeout)
            except Empty:
                worker.kill()
                raise RecipientArchiveError("ARCHIVE_WORKER_TIMEOUT") from None
            if "error" in reply:
                raise RecipientArchiveError(reply["error"])
            if reply.get("kind") != expected:
                raise RecipientArchiveError("INVALID_WORKER_RESPONSE")
            yield reply
            completed = True
        finally:
            # EOF acknowledges the result after the app has finished using the paths.
            with suppress(OSError):
                worker.stdin.close()
            try:
                worker.wait(timeout=15)
            except subprocess.TimeoutExpired:
                worker.kill()
                worker.wait()
            reader.join(timeout=2)
            if completed and worker.returncode != 0:
                raise RecipientArchiveError("ARCHIVE_WORKER_CLEANUP_FAILED")


def sealed_recipient_archive(*, bundle, recipient, staging_root, node="node", timeout=120):
    """Open a context giving one encrypted file for authorization recheck and awaited delivery."""
    options = {"bundle": bundle, "recipient": recipient, "stagingRoot": str(staging_root)}
    return _operation("seal", "sealed", options, node=node, timeout=timeout)


def open_recipient_archive(*, archive, recipient, staging_root, passphrase, node="node", timeout=120, limits=None):
    """Open a context giving authenticated files for an authorized database transaction."""
    if (not isinstance(passphrase, str) or not passphrase or len(passphrase.encode("utf-8")) > 768
            or any(char in passphrase for char in "\r\n\0")):
        raise RecipientArchiveError("RECIPIENT_CONFIGURATION")
    options = {"input": str(archive), "recipient": recipient, "stagingRoot": str(staging_root)}
    if limits is not None:
        options["limits"] = limits
    return _operation("open", "verified", options, node=node, timeout=timeout, passphrase=passphrase)
