"""Run from the checkout with .venv/bin/python -m qa.custom and Codex on PATH."""

import json
import os
import shutil
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest.mock import patch

from bridge.harness import Session


class Model(BaseHTTPRequestHandler):
    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        assert request["model"] == "demo"
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        message = dict(id="msg_1", type="message", role="assistant", status="completed",
                       content=[dict(type="output_text", text="READY", annotations=[])])
        for kind, fields in [
            ("response.created", dict(response=dict(id="resp_1"))),
            ("response.output_item.done", dict(output_index=0, item=message)),
            ("response.completed", dict(response=dict(id="resp_1", status="completed", output=[message]))),
        ]:
            data = json.dumps(dict(type=kind, **fields))
            self.wfile.write(f"event: {kind}\ndata: {data}\n\n".encode())


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir="/tmp") as tmp, HTTPServer(("127.0.0.1", 0), Model) as server:
        root = Path(tmp).resolve()
        home = root / "custom"
        home.mkdir()
        (home / "config.toml").write_text(f"""
model = "demo"
model_provider = "fixture"
[model_providers.fixture]
name = "Fixture"
base_url = "http://127.0.0.1:{server.server_port}/v1"
wire_api = "responses"
supports_websockets = false
""")
        threading.Thread(target=server.serve_forever, daemon=True).start()
        env = dict(PATH=os.environ["PATH"], HOME=str(root), AGENTICBRIDGE_CUSTOM_HOME=str(home),
                   AGENTICBRIDGE_CODEX=shutil.which("codex") or "codex")
        with patch.dict(os.environ, env, clear=True):
            sid = None
            for _ in range(2):
                session = Session("custom", root, sid, probe=True, timeout=20)
                try:
                    assert session.turn("Reply READY") == "READY"
                    sid = session.id
                finally:
                    session.close()
            print("PASS custom Responses launch and saved resume")
