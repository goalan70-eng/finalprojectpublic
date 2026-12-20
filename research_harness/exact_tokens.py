"""Optional, pinned vocabulary-only counting in a private local worker."""

from contextlib import contextmanager
from hashlib import file_digest
from importlib.metadata import PackageNotFoundError, distribution
import json
import os
from pathlib import Path
from queue import Empty, Queue
import subprocess
import sys
from sysconfig import get_path
from threading import Lock, Thread


MODEL = "qwen3:4b-instruct"
MODEL_DIGEST = "0edcdef34593eac1aa2be9c7d06c432dcf81945adca5eca2f27662c18f168ba0"
GGUF_DIGEST = "85e4a5b7b8ef0e48af0e8658f5aaab9c2324c76c1641493f4d1e25fce54b18b9"
BINDING_VERSION = "0.3.18"
CPU_LIBRARIES = {
    "ggml-base.dll": "e126842219026c0cd13400642698ebb8247e941d8062887344e3339c88c39b70",
    "ggml-cpu.dll": "f3edbad599ec210f402fe6a30e08c2ef243732bbc995f0073d5190fb652457c4",
    "ggml.dll": "f5bb5d1d785e2ea9c72486e4efe9baa184638b8a996ed5ae6604b022eff9e28a",
    "llama.dll": "4f83ef7543611541f93290c867b032c3dac35c0a054c7f6f0c1d5e1e2961f18e",
    "mtmd.dll": "1ec0be9a645258ea403658f2e1ef8016762964e4eb427f768439062e8faf391e",
}


class ExactTokenError(Exception):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


def _hash(path):
    with path.open("rb") as source:
        return file_digest(source, "sha256").hexdigest()


def _stamp(path):
    stat = path.stat()
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


@contextmanager
def vocabulary(path):
    """Open the measured GGUF as vocabulary only, without an inference context."""
    try:
        installed = distribution("llama-cpp-python")
    except PackageNotFoundError as error:
        raise ExactTokenError("tokenizer_missing") from error
    if installed.version != BINDING_VERSION:
        raise ExactTokenError("binding_identity_mismatch")
    lib = installed.locate_file("llama_cpp/lib")
    if ({p.name for p in lib.glob("*.dll")} != CPU_LIBRARIES.keys()
            or any(_hash(lib / name) != digest for name, digest in CPU_LIBRARIES.items())):
        raise ExactTokenError("binding_identity_mismatch")
    if _hash(path) != GGUF_DIGEST:
        raise ExactTokenError("gguf_identity_mismatch")

    from llama_cpp import llama_cpp as api

    api.llama_backend_init()
    model = None
    try:
        params = api.llama_model_default_params()
        params.vocab_only = True
        params.n_gpu_layers = 0
        model = api.llama_model_load_from_file(os.fsencode(path), params)
        if not model or not (vocab := api.llama_model_get_vocab(model)):
            raise ExactTokenError("initialization_failed")

        def token_ids(text):
            encoded = text.encode("utf-8")
            if not encoded:
                return []
            output = (api.llama_token * len(encoded))()
            size = api.llama_tokenize(vocab, encoded, len(encoded), output, len(output), False, False)
            if not 0 <= size <= len(output):
                raise ExactTokenError("count_failed")
            return output[:size]

        yield token_ids
    finally:
        if model:
            api.llama_model_free(model)
        api.llama_backend_free()


def _worker(path):
    try:
        with vocabulary(path) as ids:
            print(json.dumps({"ready": True, "pid": os.getpid()}), flush=True)
            for line in sys.stdin:
                try:
                    print(json.dumps({"count": len(ids(json.loads(line)))}), flush=True)
                except Exception:
                    print(json.dumps({"error": "count_failed"}), flush=True)
                    break
    except ExactTokenError as error:
        print(json.dumps({"error": error.code}), flush=True)
    except Exception:
        print(json.dumps({"error": "initialization_failed"}), flush=True)


class ExactTokenizer:
    """One serialized worker per server. Native initialization errors stay outside HTTP."""

    def __init__(self, path):
        self.path = path
        self.lock = Lock()
        self.process = self.pipe_thread = self.requests = self.replies = self.stamp = self.disabled = None

    def _receive(self, timeout, failure):
        try:
            line = self.replies.get(timeout=timeout)
            reply = json.loads(line) if line else {}
            if not isinstance(reply, dict) or not reply:
                raise ExactTokenError(failure)
        except (Empty, ValueError) as error:
            raise ExactTokenError(failure) from error
        if "error" in reply:
            raise ExactTokenError(reply["error"])
        return reply

    def _start(self):
        self.stamp = _stamp(self.path)
        env = {key: value for key, value in os.environ.items()
               if key.upper() not in {"LLAMA_CPP_LIB_PATH", "GGML_BACKEND_PATH", "GGML_BACKEND_DIR"}}
        # The Windows venv launcher can otherwise introduce a second process behind the PID we own.
        self.process = subprocess.Popen(
            [sys._base_executable, "-I", "-S", "-B", "-X", "utf8", str(Path(__file__).resolve()),
             str(self.path.resolve()), get_path("purelib")],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, encoding="utf-8", env=env, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        process = self.process
        replies = self.replies = Queue()
        requests = self.requests = Queue()

        def exchange_lines():
            try:
                replies.put(process.stdout.readline())
                for line in iter(requests.get, None):
                    process.stdin.write(line)
                    process.stdin.flush()
                    reply = process.stdout.readline()
                    replies.put(reply)
                    if not reply:
                        break
            except OSError:
                pass
            finally:
                try:
                    process.stdin.close()
                except OSError:
                    pass
                replies.put(None)

        self.pipe_thread = Thread(target=exchange_lines, daemon=True)
        self.pipe_thread.start()
        ready = self._receive(45, "initialization_failed")
        if ready.get("ready") is not True or ready.get("pid") != self.process.pid:
            raise ExactTokenError("initialization_failed")

    def _count(self, text):
        self.requests.put(json.dumps(text) + "\n")
        result = self._receive(5, "count_failed").get("count")
        if type(result) is not int or not 0 <= result <= len(text.encode("utf-8")):
            raise ExactTokenError("count_failed")
        return result

    def _shutdown(self):
        process, self.process = self.process, None
        if process is None:
            return
        if self.requests:
            self.requests.put(None)
        try:
            process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
        if self.pipe_thread:
            self.pipe_thread.join(timeout=2)
        process.stdout.close()
        self.pipe_thread = self.requests = self.replies = None

    def close(self):
        with self.lock:
            self._shutdown()
            self.disabled = "tokenizer_closed"

    @contextmanager
    def session(self, probe):
        verified = getattr(probe, "verified", None)
        if (getattr(probe, "model", None), getattr(probe, "digest", None)) != (MODEL, MODEL_DIGEST):
            raise ExactTokenError("model_identity_mismatch")
        if not callable(verified) or not verified():
            raise ExactTokenError("model_identity_unverified")
        with self.lock:
            if self.disabled:
                raise ExactTokenError(self.disabled)
            try:
                if self.process is None:
                    self._start()
                if _stamp(self.path) != self.stamp:
                    raise ExactTokenError("gguf_changed")
                yield self._count
                if _stamp(self.path) != self.stamp:
                    raise ExactTokenError("gguf_changed")
            except (ExactTokenError, OSError) as error:
                self.disabled = error.code if isinstance(error, ExactTokenError) else "asset_unavailable"
                self._shutdown()
                raise ExactTokenError(self.disabled) from error


if __name__ == "__main__":
    sys.path.insert(0, sys.argv[2])
    _worker(Path(sys.argv[1]))
