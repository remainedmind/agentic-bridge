import argparse
import json
import os
import signal
import sys

from .cards import discover
from .project import HARNESSES, freehand_identity
from .wire import request, serve


def main():
    parser = argparse.ArgumentParser(description="AgenticBridge local service and controls")
    sub = parser.add_subparsers(dest="action", required=True)
    for action in ("serve", "health", "pending"):
        sub.add_parser(action)
    sub.add_parser("mcp").add_argument("harness", choices=HARNESSES)
    pair = sub.add_parser("pair")
    pair.add_argument("harness", choices=HARNESSES)
    pair.add_argument("chat_id")
    pair.add_argument("--cwd", default=os.getcwd())
    for action in ("approve", "decline", "allow"):
        cmd = sub.add_parser(action)
        if action == "allow":
            cmd.add_argument("stream")
            cmd.add_argument("harness", choices=HARNESSES)
        else:
            cmd.add_argument("invitation")
        if action != "decline":
            cmd.add_argument("--provider")
            cmd.add_argument("--model")
            cmd.add_argument("--effort")
            cmd.add_argument("--local-only", action="store_true")
            cmd.add_argument("--defaults", action="store_true")
    for action in ("pause", "resume", "end", "inspect"):
        cmd = sub.add_parser(action)
        cmd.add_argument("stream")
        if action == "resume":
            cmd.add_argument("--limit", type=int)
    cmd = sub.add_parser("call")
    cmd.add_argument(
        "operation",
        choices=[
            "whoami",
            "inbox",
            "create_stream",
            "invite",
            "join",
            "send",
            "read",
            "control",
            "find_chats",
            "status",
        ],
    )
    cmd.add_argument("params", nargs="?", default="{}")
    cmd = sub.add_parser("watch")
    cmd.add_argument("stream")
    cmd.add_argument("--ticket")
    cmd = sub.add_parser("cards", help="Inspect capability cards in this project")
    cmd.add_argument("--stream")
    cmd.add_argument("--harness", choices=HARNESSES)
    cmd.add_argument("--chat-id")
    cmd.add_argument("--model")
    cmd.add_argument("--provider")
    cmd.add_argument("--mcp", dest="required_mcps", action="append")
    cmd.add_argument(
        "--input", dest="required_inputs", choices=["text", "image", "audio", "video"], action="append"
    )
    cmd.add_argument("--require-wake", action="store_true")
    a = parser.parse_args()
    try:
        if a.action == "serve":
            signal.signal(signal.SIGTERM, signal.default_int_handler)
            return serve()
        if a.action == "mcp":
            from .mcp import run

            return run(a.harness)
        if a.action == "cards":
            filters = {k: v for k, v in vars(a).items() if k not in ("action", "stream")}
            if a.stream:
                result = request("cards", cwd=os.getcwd(), stream=a.stream, **filters)
            else:
                result = discover(os.getcwd(), **filters)
        elif a.action == "pair":
            result = request("pair_code", harness=a.harness, chat_id=a.chat_id, cwd=a.cwd)
        elif a.action in ("approve", "decline", "allow"):
            options = {
                k: v
                for k, v in vars(a).items()
                if k in ("provider", "model", "effort", "defaults", "local_only") and v
            }
            if a.action == "allow":
                result = request("allow", stream=a.stream, harness=a.harness, settings=options)
            else:
                result = request(
                    "decide", request_id=a.invitation, settings=options, decline=a.action == "decline"
                )
        elif a.action == "inspect":
            result = request("inspect", stream=a.stream)
        elif a.action in ("pause", "resume", "end"):
            result = request("manage", stream=a.stream, action=a.action, limit=getattr(a, "limit", None))
        elif a.action == "watch" and a.ticket:
            while True:
                result = request("wake", stream=a.stream, ticket=a.ticket)
                if result["ready"] or result["state"] != "active":
                    break
        elif a.action in ("watch", "call"):
            token = os.getenv("AGENTICBRIDGE_TOKEN")
            if not token and os.getenv("FREEHAND_SESSION"):
                token = request("bind", **freehand_identity())["token"]
            if not token:
                for h, var in (
                    ("custom" if os.getenv("AGENTICBRIDGE_HARNESS") == "custom" else "codex", "CODEX_THREAD_ID"),
                    ("claude", "CLAUDE_CODE_SESSION_ID"),
                    ("agy", "ANTIGRAVITY_CONVERSATION_ID"),
                    ("hermes", "HERMES_SESSION_ID"),
                ):
                    if os.getenv(var):
                        token = request("bind", harness=h, chat_id=os.environ[var], cwd=os.getcwd())[
                            "token"
                        ]
                        break
            if not token:
                raise ValueError("Use the original harness shell or its paired MCP tools")
            if a.action == "watch":
                while True:
                    result = request("read", token, stream=a.stream, wait=40, signal_only=True)
                    if result["ready"] or result["state"] != "active":
                        break
            else:
                result = request(a.operation, token, **json.loads(a.params))
        else:
            result = request(a.action)
        print(json.dumps(result, ensure_ascii=False, indent=2))
    except (ValueError, OSError, TypeError) as e:
        sys.exit(str(e))
