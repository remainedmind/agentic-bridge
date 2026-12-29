"""Exercise installed FreeHand with temporary homes and a loopback-only fake model."""

import json
import os
import subprocess
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

AB = Path(__file__).resolve().parents[1] / "ab"


class Model(BaseHTTPRequestHandler):
    def do_POST(self):
        messages = json.loads(self.rfile.read(int(self.headers["Content-Length"])))["messages"]
        last = messages[-1]
        text = str(last["content"])
        delta = {"role": "assistant", "content": "READY" if "connection check" in text else "answer"}
        if last["role"] == "user" and "Automated AgenticBridge notification" in text:
            command = (
                "freehand mcp call agenticbridge read '"
                + json.dumps({"stream": self.server.stream, "inbox_only": True})
                + "'"
            )
            delta = {
                "role": "assistant",
                "tool_calls": [
                    {
                        "index": 0,
                        "id": "read1",
                        "type": "function",
                        "function": {"name": "bash", "arguments": json.dumps({"command": command})},
                    }
                ],
            }
        reason = "tool_calls" if "tool_calls" in delta else "stop"
        event = {"choices": [{"index": 0, "delta": delta, "finish_reason": reason}]}
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        self.wfile.write(("data: " + json.dumps(event) + "\n\ndata: [DONE]\n\n").encode())


def exercise(base, server):
    home = base / "fh"
    home.mkdir(mode=0o700)
    cwd = base / "project"
    cwd.mkdir()
    env = dict(
        PATH=os.environ["PATH"],
        HOME=str(base),
        FREEHAND_HOME=str(home),
        AGENTICBRIDGE_HOME=str(base / "bridge"),
        TEST_API_KEY="fixture",
    )
    settings = dict(
        provider="openai-chat",
        model="fixture",
        api_base=f"http://127.0.0.1:{server.server_port}/v1",
        api_key_env="TEST_API_KEY",
        retry_budget_s=1,
        session_titles="off",
        mcp_servers={"agenticbridge": {"command": str(AB), "args": ["mcp", "freehand"]}},
    )
    (home / "config.json").write_text(json.dumps(settings))

    def run(*cmd):
        return subprocess.check_output(cmd, cwd=cwd, env=env, text=True, timeout=25)

    def call(op, **args):
        return json.loads(run(AB, "call", op, json.dumps(args)))

    def until(check):
        for _ in range(60):
            if check():
                return
            time.sleep(0.25)
        raise AssertionError(call("status", stream=server.stream))

    process = subprocess.Popen([AB, "serve"], cwd=cwd, env=env)
    try:
        until(lambda: (base / "bridge/bridge.sock").exists())
        events = run("freehand", "--json", "-p", "Start fixture")
        result = json.loads(events.splitlines()[-1])
        assert result["status"] == "done", result
        env["FREEHAND_SESSION"] = result["session"]
        key = call("whoami")["key"]
        assert key in run("freehand", "mcp", "call", "agenticbridge", "whoami")
        server.stream = stream = call("create_stream", wake=True)["id"]
        run(AB, "allow", stream, "freehand", "--provider", "openai-chat", "--model", "fixture")
        call("invite", stream=stream, harness="freehand", request_id="new")
        until(lambda: len(call("status", stream=stream)["members"]) == 2)
        worker = next(m["key"] for m in call("status", stream=stream)["members"] if m["managed"])
        for mid in ("first", "second"):
            call("send", stream=stream, message_id=mid, text="Question", to=[worker])
            if mid == "first":
                assert call("read", stream=stream, reply_to=mid, wait=10)["messages"][0]["body"] == "answer"
        until(
            lambda: any(
                d["target"] == key and d["seq"] > 4 and d["state"] == "accepted"
                for d in call("status", stream=stream)["deliveries"]
            )
        )
        assert (
            call("find_chats", harness="freehand", query="Start fixture")["matches"][0]["chat_id"]
            == Path(result["session"]).name
        )
        run(AB, "end", stream)
        # Reconnect the original worker by full ID after the managed process has gone away.
        time.sleep(0.5)
        stream = server.stream = call("create_stream")["id"]
        call(
            "invite",
            stream=stream,
            harness="freehand",
            chat_id=worker.split(":")[1],
            mode="saved",
            request_id="saved",
        )
        until(
            lambda: any(
                m["key"] == worker and m["managed"] for m in call("status", stream=stream)["members"]
            )
        )
        call("send", stream=stream, message_id="saved-question", text="Question", to=[worker])
        assert (
            call("read", stream=stream, reply_to="saved-question", wait=10)["messages"][0]["body"]
            == "answer"
        )
        assert len(list((home / "sessions").iterdir())) == 2
        print("PASS FreeHand identity, MCP, new worker, two questions, wake, inbox read and saved resume")
    finally:
        process.terminate()
        process.wait(timeout=10)


if __name__ == "__main__":
    with (
        tempfile.TemporaryDirectory(dir="/tmp") as tmp,
        HTTPServer(("127.0.0.1", 0), Model) as server,
    ):
        threading.Thread(target=server.serve_forever, daemon=True).start()
        exercise(Path(tmp), server)
