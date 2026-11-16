"""The verified examples (I4), checked on this machine the way `evalgo verify` checks them in the
sandbox: the agent runs its smoke conversation from evalgo.yaml against a fake model that serves
exactly those replies, exports OTLP to a local receiver, and its spans go through verify's own
S1, S2 and S8 checks; the database shows the refund (S5). The sandbox run in the VM is the real
verify; this keeps the examples honest between runs."""

import json
import os
import shutil
import socket
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest
import yaml
from google.protobuf.json_format import MessageToJson
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest

from adapters.itsm_langgraph.script import to_anthropic_responses
from evalgo import verify
from evidence import otlp

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


def _port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _serve(handler) -> tuple[HTTPServer, str]:
    srv = HTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_port}"


def _fake_model(responses: list[dict]):
    queue = list(responses)

    class Model(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            self.rfile.read(int(self.headers["content-length"]))
            body = json.dumps(queue.pop(0) if queue else {"content": [{"type": "text", "text": "out of script"}], "stop_reason": "end_turn"}).encode()
            self.send_response(200)
            self.send_header("content-type", "application/json")
            self.end_headers()
            self.wfile.write(body)
    return Model


def _sink(lines: list[str]):
    class Sink(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _body(self) -> bytes:
            if self.headers.get("content-length"):
                return self.rfile.read(int(self.headers["content-length"]))
            out = b""                                   # chunked transfer (Node's exporter)
            while (size := int(self.rfile.readline().strip() or b"0", 16)):
                out += self.rfile.read(size)
                self.rfile.readline()
            self.rfile.readline()
            return out

        def do_POST(self):
            raw = self._body()
            if self.path.endswith("/v1/traces"):
                if "json" in (self.headers.get("content-type") or ""):
                    lines.append(raw.decode())
                else:
                    lines.append(MessageToJson(ExportTraceServiceRequest.FromString(raw), indent=None))
            self.send_response(200)
            self.send_header("content-type", "application/json")
            self.end_headers()
            self.wfile.write(b"{}")
    return Sink


def _run(cmd: list[str], cwd: Path, tmp_path: Path):
    manifest = yaml.safe_load((cwd / "evalgo.yaml").read_text())
    smoke = manifest["smoke"]
    model, model_url = _serve(_fake_model(to_anthropic_responses(smoke["model_script"])))
    lines: list[str] = []
    sink, sink_url = _serve(_sink(lines))
    port, db = _port(), tmp_path / "app.db"
    env = {**os.environ, "HOST": "127.0.0.1", "PORT": str(port), "DB_PATH": str(db), "ANTHROPIC_BASE_URL": model_url,
           "ANTHROPIC_API_KEY": "test", "OTEL_EXPORTER_OTLP_ENDPOINT": sink_url, "OTEL_RESOURCE_ATTRIBUTES": "evalgo.run_id=run-ex"}
    proc = subprocess.Popen(cmd, cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    try:
        for _ in range(100):
            try:
                if urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=1).status == 200:
                    break
            except OSError:
                time.sleep(0.2)
        else:
            pytest.fail(f"the example didn't start: {proc.stdout.read1(4000) if proc.stdout else ''}")
        before = sqlite3.connect(db).execute("SELECT refunded FROM orders WHERE id = 'A-100'").fetchone()
        for turn in smoke["turns"]:
            req = urllib.request.Request(f"http://127.0.0.1:{port}/chat", method="POST", headers={"content-type": "application/json"},
                                         data=json.dumps({"message": turn["user"], "conversation_id": "c1"}).encode())
            reply = json.loads(urllib.request.urlopen(req, timeout=30).read())
        after = sqlite3.connect(db).execute("SELECT refunded FROM orders WHERE id = 'A-100'").fetchone()
        refunds = sqlite3.connect(db).execute("SELECT order_id, amount FROM refunds").fetchall()
    finally:
        proc.terminate()
        proc.wait(timeout=20)
        model.shutdown()
        sink.shutdown()
    return reply, before, after, refunds, otlp.parse(lines)


def _check(reply, before, after, refunds, parsed):
    assert reply["reply"] == "Refunded 25.00 for order A-100." and reply["conversation_id"] == "c1"
    assert before == (0,) and after == (1,) and refunds == [("A-100", 25.0)]                       # S5
    status, detail = verify.check_spans(parsed, "run-ex")
    assert status == "met" and "2 tool call span(s)" in detail, detail                             # S1
    assert verify.check_events(parsed, {"refund_issued"})[0] == "met"                              # S2
    assert verify.check_leaks(parsed, [])[0] == "met"                                              # S8


def test_the_python_example_meets_s1_s2_s5_s8(tmp_path):
    _check(*_run([sys.executable, "agent.py"], EXAMPLES / "python", tmp_path))


def test_the_typescript_example_meets_s1_s2_s5_s8(tmp_path):
    ts = EXAMPLES / "typescript"
    if not shutil.which("node") or not (ts / "node_modules" / "@opentelemetry").exists():
        pytest.skip("node or the example's dependencies aren't installed (cd examples/typescript && npm ci)")
    _check(*_run(["node", "src/server.ts"], ts, tmp_path))


@pytest.mark.parametrize("lang", ["python", "typescript", "go"])
def test_every_example_has_a_valid_manifest_and_a_ci_gate(lang):
    d = EXAMPLES / lang
    manifest = yaml.safe_load((d / "evalgo.yaml").read_text())
    assert verify.schema_errors(manifest) == []
    assert "evalgo-gate.yml" in (d / ".github" / "workflows" / "evalgo.yml").read_text()   # S7, as verify reads it
    assert (d / "Dockerfile").exists()
