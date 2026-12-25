"""Supervise a private llama.cpp instance and optionally an interactive QEMU."""
import os
from pathlib import Path
import secrets
import signal
import subprocess
import sys
import tempfile
import threading
import time
from urllib.request import ProxyHandler, build_opener

from hermes_bridge import Bridge, Provider

ROOT = Path(__file__).resolve().parents[1]
LLM = ROOT / ".tools/llm"
MODEL = "qwen3-1.7b"
URL = "http://127.0.0.1:18081"


def stop(process):
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


def run(guest):
    server = LLM / "bin/llama-server"
    weights = LLM / (MODEL + ".gguf")
    if not (server.is_file() and weights.is_file()):
        sys.exit("Run make hermes-setup first (Linux x86_64).")
    key = secrets.token_hex(32)
    provider = Provider(URL + "/v1", MODEL, key)
    env = os.environ.copy()
    env.pop("SMROS_LLM_API_KEY", None)
    log_path = ROOT / "target/hermes/llama.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with Bridge(provider) as bridge, tempfile.NamedTemporaryFile() as secret, log_path.open("w") as log:
        secret.write((key + "\n").encode())
        secret.flush()
        model = subprocess.Popen(
            [server, "-m", weights, "--alias", MODEL, "--host", "127.0.0.1",
             "--port", "18081", "--api-key-file", secret.name, "--jinja",
             "--reasoning", "off", "-c", "4096", "-t", "6", "-np", "1"],
            env=dict(env, LD_LIBRARY_PATH=str(server.parent)), stdin=subprocess.DEVNULL,
            stdout=log, stderr=subprocess.STDOUT,
        )
        try:
            opener = build_opener(ProxyHandler({}))
            for _ in range(200):
                if model.poll() is not None:
                    sys.exit(f"Model failed to start. See {log_path}")
                try:
                    with opener.open(URL + "/health", timeout=1) as response:
                        if response.status == 200:
                            break
                except OSError:
                    pass
                time.sleep(0.2)
            else:
                sys.exit(f"Model startup timed out. See {log_path}")
            print(f"Hermes ready on 127.0.0.1:7071 with local {MODEL}", flush=True)
            if not guest:
                bridge.serve_forever()
                return 0
            threading.Thread(target=bridge.serve_forever, daemon=True).start()
            vm = subprocess.Popen(guest, env=env)
            try:
                return vm.wait()
            finally:
                stop(vm)
        finally:
            stop(model)


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    try:
        sys.exit(run(sys.argv[1:]))
    except KeyboardInterrupt:
        pass
    except OSError as exc:
        sys.exit(str(exc))
