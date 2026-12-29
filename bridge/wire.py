"""Private, per-user service shared by the independent stdio clients."""

import fcntl
import json
import logging
import sqlite3
import os
import secrets
import socket
import socketserver
import time
from pathlib import Path

from .core import Bridge, check
from .dispatch import Dispatcher
from .transcripts import Transcripts
from .project import belongs, location


def home():
    return (
        Path(os.getenv("AGENTICBRIDGE_HOME", "~/.local/state/agenticbridge"))
        .expanduser()
        .resolve()
    )


def request(op, token=None, **args):
    with socket.socket(socket.AF_UNIX) as sock:
        sock.settimeout(150)
        try:
            sock.connect(str(home() / "bridge.sock"))
        except (ConnectionRefusedError, FileNotFoundError):
            raise ValueError("Start the AgenticBridge service with ./ab serve") from None
        sock.sendall(json.dumps({"op": op, "token": token, "args": args}).encode() + b"\n")
        with sock.makefile("rb") as f:
            reply = json.loads(f.readline())
        if "error" in reply:
            raise ValueError(reply["error"])
        return reply["result"]


class Handler(socketserver.StreamRequestHandler):
    def handle(self):
        try:
            payload = json.loads(self.rfile.readline(512 * 1024))
            op, args, token = payload["op"], payload["args"], payload.get("token")
            b = self.server.bridge
            if op in ("bind", "pair_code"):
                name, sid = args["harness"], args["chat_id"]
                project = location(args["cwd"])["project"]
                candidates = b.catalog.find(project, harness=name, chat_id=sid)
                check(
                    len(candidates["matches"]) == 1,
                    "Cannot verify this session and project in the local catalog",
                )
                cwd = candidates["matches"][0]["cwd"]
                with b.lock, b.db:
                    token = b.register(name, sid, cwd)
                    if op == "pair_code":
                        code = secrets.token_urlsafe(16)
                        self.server.codes[code] = (name, token, time.monotonic() + 300)
                        result = {"code": code, "valid_seconds": 300}
                    else:
                        result = {"token": token}
            elif op == "redeem":
                with b.lock:
                    entry = self.server.codes.pop(args["code"], None)
                    check(
                        entry and entry[0] == args["harness"] and entry[2] > time.monotonic(),
                        "Invalid pairing code",
                    )
                    result = {"token": entry[1]}
            elif op == "pending":
                with b.lock:
                    result = b.rows("SELECT * FROM invites WHERE state='needs_configuration'")
            elif op == "cards":
                info = location(args.pop("cwd"))
                stream = args.pop("stream", None)
                state = None
                if stream:
                    with b.lock:
                        row = b.one("SELECT origin,project FROM streams WHERE id=?", stream)
                        check(row and belongs(row["project"], info), "Unknown stream in this project")
                        state = b.status(stream, row["origin"])
                result = b.cards.query(
                    state["project"] if state else info["project"],
                    state["cwd"] if state else info["cwd"],
                    state,
                    **args,
                )
            elif op == "inspect":
                with b.lock:
                    stream = args["stream"]
                    row = b.one("SELECT origin FROM streams WHERE id=?", stream)
                    check(row, "Unknown stream")
                    result = b.status(stream, row["origin"])
            elif op == "listen":
                with b.lock:
                    stream = args["stream"]
                    key = b.actor(token)["key"]
                    b.stream(stream, key)
                    code = secrets.token_urlsafe(16)
                    self.server.watches[code] = (stream, token, time.monotonic() + 3600)
                    result = {
                        "ticket": code,
                        "valid_seconds": 3600,
                        "command": [
                            str(Path(__file__).resolve().parents[1] / "ab"),
                            "watch",
                            stream,
                            "--ticket",
                            code,
                        ],
                    }
            elif op == "wake":
                code = args["ticket"]
                with b.lock:
                    entry = self.server.watches.get(code)
                    check(
                        entry and entry[0] == args["stream"] and entry[2] > time.monotonic(),
                        "Get another listener ticket",
                    )
                result = b.read(entry[1], entry[0], wait=40, signal_only=True)
                if result["ready"] or result["state"] != "active":
                    with b.lock:
                        self.server.watches.pop(code, None)
            elif op == "health":
                result = {"status": "running"}
            else:
                check(op != "pair", "Use bind")
                result = b.call(token, op, args, operator=op in ("decide", "manage", "allow"))
            reply = {"result": result}
        except Exception as e:  # noqa: BLE001 - report the request failure to this local client
            reply = {"error": str(e)}
        try:
            self.wfile.write(json.dumps(reply).encode() + b"\n")
        except BrokenPipeError:
            pass


class Server(socketserver.ThreadingUnixStreamServer):
    daemon_threads = True
    request_queue_size = 32

    def service_actions(self):
        try:
            self.logs.sync(self.reader)
        except Exception:
            logging.exception("Could not export stream logs")
        with self.bridge.lock:
            for tickets in (self.codes, self.watches):
                for code in list(tickets):
                    if tickets[code][2] <= time.monotonic():
                        tickets.pop(code)


def serve():
    os.umask(0o077)
    base = home()
    base.mkdir(parents=True, mode=0o700, exist_ok=True)
    check(
        base.stat().st_uid == os.getuid() and base.stat().st_mode & 0o077 == 0,
        "Bridge home must be private to this user (mode 700)",
    )
    with (base / "service.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("Service is already running") from None
        path = base / "bridge.sock"
        if path.is_socket():
            path.unlink()
        with Server(str(path), Handler) as server:
            server.codes = {}
            server.watches = {}
            server.bridge = Bridge(base / "streams.sqlite3")
            server.reader = sqlite3.connect((base / "streams.sqlite3").as_uri() + "?mode=ro", uri=True)
            server.logs = Transcripts(base / "logs")
            workers = Dispatcher(server.bridge, base)
            workers.start()
            print(f"AgenticBridge ready at {path}", flush=True)
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                pass
            finally:
                workers.close()
                server.reader.close()
                path.unlink(missing_ok=True)
