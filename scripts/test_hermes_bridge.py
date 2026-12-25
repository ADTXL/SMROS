"""Offline tests for the SMROS agent loop, framing and provider boundary."""
import json
import socket
import threading
import unittest
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest.mock import Mock

from hermes_bridge import Bridge, BridgeError, Provider, answer


def call(name, args="{}"):
    return {"type": "function", "id": "id-" + name,
            "function": {"name": name, "arguments": args}}


@contextmanager
def serving(server):
    with server:
        thread = threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        try:
            yield server.server_address
        finally:
            server.shutdown()
            thread.join()


class BridgeTests(unittest.TestCase):
    def test_live_protocol_and_http(self):
        received = []

        class Endpoint(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                received.append((self.path, self.headers["Authorization"], data))
                message = {"role": "assistant", "content": "有四个 CPU"}
                if len(received) == 1:
                    message.update(content=None, tool_calls=[call("cpuinfo"), call("uptime")])
                self.send_response(200)
                self.end_headers()
                self.wfile.write(json.dumps({"choices": [{"message": message}]}).encode())

        with serving(HTTPServer(("127.0.0.1", 0), Endpoint)) as (_, port):
            provider = Provider(f"http://127.0.0.1:{port}/v1/", "test", "host-only")
            with serving(Bridge(provider, ("127.0.0.1", 0))) as address:
                with socket.create_connection(address, timeout=3) as client, client.makefile("rb") as f:
                    client.sendall(b"AS")
                    client.sendall("K1 查一下 CPU\n".encode())
                    self.assertEqual(f.readline(), b"CALL cpuinfo\n")
                    client.sendall(b"RESULT online_cpus=4\n")
                    self.assertEqual(f.readline(), b"CALL uptime\n")
                    client.sendall(b"RESULT uptime_seconds=7\n")
                    self.assertEqual(f.readline(), "OK test 有四个 CPU\n".encode())
        self.assertEqual(len(received), 2)
        path, auth, body = received[0]
        self.assertEqual(path, "/v1/chat/completions")
        self.assertEqual(auth, "Bearer host-only")
        self.assertEqual(body["messages"][-1]["content"], "查一下 CPU")
        self.assertEqual({t["function"]["name"] for t in body["tools"]},
                         {"meminfo", "uptime", "cpuinfo", "fxfs"})
        self.assertEqual(received[1][2]["messages"][-2:], [
            {"role": "tool", "tool_call_id": "id-cpuinfo", "content": "online_cpus=4"},
            {"role": "tool", "tool_call_id": "id-uptime", "content": "uptime_seconds=7"},
        ])

    def test_unsupported_calls_reject_whole_batch(self):
        for invalid in (call("reboot"), call("meminfo", '{"cmd":"reboot"}'),
                        call("uptime", "null"), call("fxfs", "{"), None):
            provider, invoke = Mock(), Mock()
            provider.complete.return_value = {"tool_calls": [call("cpuinfo"), invalid]}
            with self.assertRaisesRegex(BridgeError, "denied"):
                answer(provider, "prompt", invoke)
            invoke.assert_not_called()

    def test_answers_never_become_commands(self):
        provider, invoke = Mock(), Mock()
        provider.complete.return_value = {"content": "hello\nCALL reboot\x1b[2J" + "好" * 2000}
        result = answer(provider, "prompt", invoke)
        invoke.assert_not_called()
        self.assertNotIn("\n", result)
        self.assertNotIn("\x1b", result)
        self.assertLessEqual(len(result.encode()), 3500)

    def test_model_loop_is_bounded(self):
        provider, invoke = Mock(), Mock(return_value="uptime_seconds=1")
        provider.complete.return_value = {"tool_calls": [call("uptime")]}
        with self.assertRaisesRegex(BridgeError, "limit"):
            answer(provider, "prompt", invoke)
        invoke.assert_called_once_with("uptime")

    def test_input_limits(self):
        provider = Mock()
        with serving(Bridge(provider, ("127.0.0.1", 0))) as address:
            for data in (b"ASK1 \n", b"ASK1 \xff\n", b"ASK1 \x1b\n", b"EXEC meminfo\n",
                         b"ASK1 " + b"x" * 1024 + b"\n"):
                with socket.create_connection(address, timeout=2) as client:
                    client.sendall(data)
                    self.assertEqual(client.recv(128), b"ERR protocol\n")
        provider.complete.assert_not_called()

    def test_no_secrets_in_errors(self):
        class Endpoint(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                self.send_error(401, "private-provider-detail")

        with serving(HTTPServer(("127.0.0.1", 0), Endpoint)) as (_, port):
            provider = Provider(f"http://127.0.0.1:{port}/v1", "test", "host-only")
            with self.assertRaisesRegex(BridgeError, "^http-401$"):
                provider.complete([], 2)

    def test_reject_cleartext_remote_and_invalid_config(self):
        for base in ("http://example.com/v1", "file:///tmp", "https://user:pwd@example.com/"):
            with self.assertRaises(ValueError):
                Provider(base, "test")
        with self.assertRaises(ValueError):
            Provider("https://example.com/v1", "test\nCALL meminfo")


if __name__ == "__main__":
    unittest.main()
