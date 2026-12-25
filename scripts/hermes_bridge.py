#!/usr/bin/env python3
"""Loopback bridge from SMROS VirtIO TCP to a Chat Completions endpoint."""

import json
import os
import re
import socketserver
import sys
import time
from http.client import HTTPException
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

ADDRESS = ("127.0.0.1", 7071)
MAX_CALLS = 4
MAX_BODY = 256 * 1024
TOOLS = {
    "meminfo": "Read current SMROS guest physical memory in KiB: total, allocated and free.",
    "uptime": "Read SMROS guest uptime in seconds since boot.",
    "cpuinfo": "Read the guest CPU architecture and number of online CPUs.",
    "fxfs": "Read guest FxFS mount state, file and directory counts and block size in bytes.",
}
SYSTEM = (
    "You are Hermes on SMROS. For live guest information use the supplied read-only "
    "tools. Never invent measurements. Report the exact numbers and units returned. "
    "For general questions answer directly without tools. You cannot execute arbitrary "
    "commands. Reply concisely in the user's language."
)


class BridgeError(Exception):
    """Only constant, public error codes may cross the guest boundary."""


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def valid_model(name):
    return re.fullmatch(r"[A-Za-z0-9._:/-]{1,128}", name) is not None


class Provider:
    def __init__(self, base, model, key=""):
        url = urlsplit(base)
        local = url.hostname in ("127.0.0.1", "localhost", "::1")
        if (not url.hostname or url.username is not None or url.query or url.fragment
                or not (url.scheme == "https" or (url.scheme == "http" and local))):
            raise ValueError("Use HTTPS or a loopback HTTP endpoint without credentials or query")
        if not valid_model(model):
            raise ValueError("Invalid SMROS_LLM_MODEL")
        self.url = base.rstrip("/") + "/chat/completions"
        self.model = model
        self.headers = {"Content-Type": "application/json"}
        if key:
            self.headers["Authorization"] = "Bearer " + key
        self.opener = build_opener(NoRedirect(), *([ProxyHandler({})] if local else []))

    def complete(self, messages, timeout):
        body = {
            "model": self.model, "messages": messages, "stream": False,
            "max_tokens": 512, "temperature": 0,
            "tools": [{"type": "function", "function": {
                "name": name, "description": description,
                "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
            }} for name, description in TOOLS.items()],
        }
        req = Request(self.url, json.dumps(body).encode(), self.headers, method="POST")
        try:
            with self.opener.open(req, timeout=timeout) as response:
                data = response.read(MAX_BODY + 1)
            if len(data) > MAX_BODY:
                raise BridgeError("oversize")
            choice = json.loads(data)["choices"][0]
            if choice.get("finish_reason") in ("length", "content_filter"):
                raise BridgeError("incomplete")
            message = choice["message"]
            if not isinstance(message, dict) or message.get("role") != "assistant":
                raise BridgeError("invalid-response")
            return message
        except HTTPError as exc:
            exc.close()
            raise BridgeError(f"http-{exc.code}") from None
        except (OSError, HTTPException):
            raise BridgeError("provider-unavailable") from None
        except (ValueError, TypeError, KeyError, IndexError, AttributeError, RecursionError):
            raise BridgeError("invalid-response") from None


def validate_call(call):
    if not isinstance(call, dict) or call.get("type") != "function":
        raise BridgeError("denied")
    fn = call.get("function")
    if not isinstance(fn, dict) or not isinstance(fn.get("name"), str) or fn["name"] not in TOOLS:
        raise BridgeError("denied")
    try:
        args = json.loads(fn.get("arguments"))
    except (ValueError, TypeError, RecursionError):
        raise BridgeError("denied") from None
    if args != {} or not isinstance(call.get("id"), str) or not call["id"]:
        raise BridgeError("denied")
    return fn["name"]


def answer(provider, prompt, invoke):
    messages = [{"role": "system", "content": SYSTEM}, {"role": "user", "content": prompt}]
    seen = set()
    deadline = time.monotonic() + 90
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise BridgeError("timeout")
        message = provider.complete(messages, remaining)
        calls = message.get("tool_calls")
        if calls is None or calls == []:
            text = message.get("content")
            if not isinstance(text, str) or not text.strip():
                raise BridgeError("invalid-response")
            # One UTF-8 line. Never interpret tool-like text in assistant content.
            text = " ".join("".join(c if c.isprintable() else " " for c in text).split())
            if not text:
                raise BridgeError("invalid-response")
            if len(text.encode()) > 3500:
                text = text.encode()[:3496].decode("utf-8", "ignore") + " ..."
            return text
        if not isinstance(calls, list) or len(calls) + len(seen) > MAX_CALLS:
            raise BridgeError("limit")
        # Reject the whole batch before calling any tool. One snapshot per tool.
        names = [validate_call(c) for c in calls]
        if len(set(names)) != len(names) or seen.intersection(names):
            raise BridgeError("limit")
        seen.update(names)
        messages.append({"role": "assistant", "content": message.get("content"), "tool_calls": calls})
        for name, call in zip(names, calls):
            messages.append({"role": "tool", "tool_call_id": call["id"], "content": invoke(name)})


class Guest(socketserver.StreamRequestHandler):
    timeout = 10

    def read_line(self, prefix):
        data = self.rfile.readline(1025)
        if len(data) > 1024 or not data.endswith(b"\n") or not data.startswith(prefix):
            raise BridgeError("protocol")
        try:
            value = data[len(prefix):-1].decode()
        except UnicodeError:
            raise BridgeError("protocol") from None
        if not value.strip() or not value.isprintable():
            raise BridgeError("protocol")
        return value

    def invoke(self, name):
        self.wfile.write(f"CALL {name}\n".encode())
        return self.read_line(b"RESULT ")

    def handle(self):
        try:
            prompt = self.read_line(b"ASK1 ")
            provider = self.server.provider
            text = answer(provider, prompt, self.invoke)
            self.wfile.write(f"OK {provider.model} {text}\n".encode())
        except BridgeError as exc:
            self.wfile.write(f"ERR {exc}\n".encode())


class Bridge(socketserver.TCPServer):
    allow_reuse_address = True

    def __init__(self, provider, address=ADDRESS):
        self.provider = provider
        super().__init__(address, Guest)

    def handle_error(self, request, client_address):
        # Never include prompts, provider bodies or credentials in logs.
        print("Hermes guest connection failed", file=sys.stderr)


def main():
    provider = Provider(os.getenv("SMROS_LLM_BASE_URL", "http://127.0.0.1:11434/v1"),
                        os.getenv("SMROS_LLM_MODEL", "qwen3:1.7b"),
                        os.getenv("SMROS_LLM_API_KEY", ""))
    with Bridge(provider) as server:
        print(f"Hermes listening on {ADDRESS[0]}:{ADDRESS[1]} for {provider.model}", flush=True)
        server.serve_forever()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
    except (OSError, ValueError) as exc:
        sys.exit(str(exc))
