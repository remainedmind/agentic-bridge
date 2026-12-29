"""Run the actual stdio tools and private socket against two disposable local logs."""

import asyncio
import json
import os
import re
import sqlite3
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from bridge.wire import request

AB = str(Path(__file__).resolve().parents[1] / "ab")


class ServiceTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir="/tmp")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.base = self.root / "project"
        self.base.mkdir()
        self.home = self.root / "private"
        self.env = {
            "AGENTICBRIDGE_HOME": str(self.home),
            "CLAUDE_CONFIG_DIR": str(self.root / "claude"),
            "CODEX_HOME": str(self.root / "codex"),
            "AGENTICBRIDGE_CUSTOM_HOME": str(self.root / "custom"),
            "HERMES_HOME": str(self.root / "hermes"),
            "AGY_HOME": str(self.root / "gemini/cli"),
        }
        environ = patch.dict(os.environ, self.env)
        environ.start()
        self.addCleanup(environ.stop)
        directory = self.root / "claude" / "projects" / re.sub(r"[^a-zA-Z0-9]", "-", str(self.base))
        directory.mkdir(parents=True)
        for sid in ("a", "b"):
            (directory / (sid + ".jsonl")).write_text(
                json.dumps(
                    {
                        "sessionId": sid,
                        "cwd": str(self.base),
                        "type": "user",
                        "message": {"content": "example"},
                    }
                )
            )
        self.start()

    def start(self):
        self.p = subprocess.Popen([AB, "serve"], stdout=subprocess.DEVNULL)
        self.addCleanup(self.stop)
        for _ in range(80):
            if self.p.poll() is not None:
                self.fail("Service startup failed")
            try:
                request("health")
                return
            except ValueError:
                time.sleep(0.05)
        self.fail("No service response")

    def stop(self):
        if self.p.poll() is None:
            self.p.terminate()
            self.p.wait(timeout=10)

    def test_stdio(self):
        asyncio.run(self.exchange())

    def test_disposable_card_clients(self):
        for harness, home, name, sql, argument in (
            (
                "codex",
                "CODEX_HOME",
                "state_5.sqlite",
                """CREATE TABLE threads AS SELECT 'fixture' id, ? cwd, '' rollout_path, '' history_mode,
             0 archived, 1 updated_at, '' name, '' title, '' preview, 'gpt-6.3-astra' model,
             'openai' model_provider, 'high' reasoning_effort""",
                str(self.base),
            ),
            (
                "custom",
                "AGENTICBRIDGE_CUSTOM_HOME",
                "state_5.sqlite",
                """CREATE TABLE threads AS SELECT 'fixture' id, ? cwd, '' rollout_path, '' history_mode,
             0 archived, 1 updated_at, '' name, '' title, '' preview, 'gpt-6.3-astra' model,
             'example' model_provider, 'high' reasoning_effort""",
                str(self.base),
            ),
            (
                "hermes",
                "HERMES_HOME",
                "state.db",
                """CREATE TABLE sessions AS SELECT 'fixture' id, ? cwd, 0 archived, NULL parent_session_id,
             1 started_at, '' title, 'demo-model' model, 'Local' billing_provider""",
                str(self.base),
            ),
            (
                "agy",
                "AGY_HOME",
                "conversation_summaries.db",
                """CREATE TABLE conversation_summaries AS SELECT 'fixture' conversation_id, ? workspace_uris,
             0 last_modified_time, '' title, '' preview""",
                json.dumps([self.base.as_uri()]),
            ),
        ):
            root = Path(self.env[home])
            root.mkdir(parents=True)
            db = sqlite3.connect(root / name)
            db.execute(sql, (argument,))
            if harness == "hermes":
                db.execute(
                    "INSERT INTO sessions VALUES ('other', ?, 0, NULL, 2, '', 'm', 'p')",
                    (str(self.root),),
                )
                db.commit()
            db.close()
            with self.subTest(harness=harness):
                asyncio.run(self.card_client(harness))

    async def card_client(self, harness):
        cwd = self.root if harness == "hermes" else self.base
        params = StdioServerParameters(command=AB, args=["mcp", harness], env=self.env, cwd=str(cwd))
        meta = {"threadId": "fixture", "antigravity.google/root_conversation_id": "fixture"}
        async with stdio_client(params) as channels, ClientSession(*channels) as client:
            await client.initialize()

            async def tool(name, **args):
                reply = await client.call_tool(name, args, meta=meta)
                self.assertFalse(reply.is_error, reply.content)
                return json.loads(reply.content[0].text)

            if harness == "hermes":
                self.assertTrue((await client.call_tool("whoami", {}, meta=meta)).is_error)
                meta["hermes/sessionId"] = "other"
                self.assertEqual((await tool("whoami"))["cwd"], str(self.root))
                meta["hermes/sessionId"] = "fixture"
                self.assertEqual((await tool("whoami"))["key"], "hermes:fixture")
                self.assertEqual((await tool("whoami"))["cwd"], str(self.base))
                other = {"hermes/sessionId": "missing"}
                self.assertTrue((await client.call_tool("whoami", {}, meta=other)).is_error)
            stream = await tool("create_stream")
            sid = stream["id"]
            if harness in ("codex", "custom"):
                self.assertEqual(stream["members"][0]["codex_wake"], 0)
                opted_in = await tool("create_stream", wake=True)
                self.assertEqual(opted_in["members"][0]["codex_wake"], 1)
            options = {"model": "Gemini 4 Carbon"} if harness == "agy" else {}
            await tool("report_capabilities", stream=sid, confirmed_mcps=["agenticbridge"], **options)
            results = await tool(
                "agent_cards",
                stream=sid,
                chat_id="fixture",
                harness=harness,
                required_mcps=["agenticbridge"],
            )
            [card] = results["confirmed"]
            self.assertEqual(card["key"], harness + ":fixture")
            self.assertEqual(card["model_source"], "reported" if harness == "agy" else "native")
            self.assertEqual((await tool("status", stream=sid))["used"], 0)

    async def exchange(self):
        env = self.env | {"CLAUDE_CODE_SESSION_ID": "a"}
        params = StdioServerParameters(command=AB, args=["mcp", "claude"], env=env, cwd=str(self.base))
        async with stdio_client(params) as channels, ClientSession(*channels) as client:
            await client.initialize()
            exposed = (await client.list_tools()).tools
            self.assertEqual(len(exposed), 14)
            self.assertTrue({"agent_cards", "report_capabilities"} <= {t.name for t in exposed})

            async def tool(name, **args):
                result = await client.call_tool(name, args)
                self.assertFalse(result.is_error, result.content)
                return json.loads(result.content[0].text)

            self.assertEqual((await tool("whoami"))["key"], "claude:a")
            profiles = await tool("agent_cards", harness="claude", model="Opus 5.5")
            self.assertEqual(profiles["potential"][0]["model"], "claude-opus-5-5")
            self.assertEqual((await tool("find_chats", query="example", harness="claude"))["total"], 2)
            sid = (await tool("create_stream"))["id"]
            code = request("pair_code", harness="claude", cwd=str(self.base), chat_id="b")["code"]
            wrong = await client.call_tool("pair", {"code": code})
            self.assertTrue(wrong.is_error)
            self.assertIn("different chat", wrong.content[0].text)
            with self.assertRaises(ValueError):
                request("redeem", harness="claude", code=code)
            await tool(
                "invite", harness="claude", chat_id="b", mode="live", stream=sid, request_id="connect"
            )
            for _ in range(40):
                if request("inspect", stream=sid)["invitations"][0]["state"] == "awaiting_join":
                    break
                await asyncio.sleep(0.05)
            token = request("bind", harness="claude", chat_id="b", cwd=str(self.base))["token"]
            request("join", token, stream=sid)
            target = {"stream": sid, "harness": "claude", "chat_id": "a", "required_mcps": ["plugin"]}
            self.assertTrue((await tool("agent_cards", **target))["potential"])
            report = await tool(
                "report_capabilities", stream=sid, model="Opus 5.5", confirmed_mcps=["plugin"]
            )
            self.assertEqual(report["key"], "claude:a")
            peer_card = request("agent_cards", token, **target)["confirmed"][0]
            self.assertEqual(peer_card["model"], "claude-opus-5-5")
            self.assertEqual(peer_card["model_source"], "reported")
            cli = await asyncio.to_thread(
                subprocess.check_output,
                [AB, "cards", "--stream", sid, "--harness", "claude", "--chat-id", "a", "--mcp", "plugin"],
                cwd=self.base,
                env=os.environ,
            )
            self.assertEqual(json.loads(cli)["confirmed"], [peer_card])
            with self.assertRaises(ValueError):
                request("cards", cwd=str(self.root), stream=sid)
            self.assertEqual((await tool("status", stream=sid))["used"], 1)
            await tool("read", stream=sid, inbox_only=True)
            ticket = await tool("listen", stream=sid)
            request("send", token, stream=sid, kind="progress", text="one finding", message_id="p")
            wake = json.loads(
                await asyncio.to_thread(subprocess.check_output, ticket["command"], env=os.environ)
            )
            self.assertEqual(wake, {"ready": True, "state": "active"})
            log = self.home / "logs" / self.base.name / f"{sid}.log"
            for _ in range(50):
                if log.exists() and "one finding" in log.read_text():
                    break
                await asyncio.sleep(0.05)
            self.assertEqual(log.read_text().count("one finding"), 1)
            self.assertEqual(log.stat().st_mode & 0o077, 0)
            with self.assertRaises(ValueError):
                request("wake", ticket=ticket["ticket"], stream=sid)
            self.stop()
            local = await asyncio.to_thread(
                subprocess.check_output,
                [AB, "cards", "--harness", "claude", "--model", "Opus 5.5"],
                cwd=self.base,
                env=os.environ,
            )
            self.assertEqual(json.loads(local), profiles)
            self.start()
            self.assertEqual((await tool("join", stream=sid))["used"], 2)
            recovered = await tool("agent_cards", **target)
            self.assertFalse(recovered["confirmed"])
            self.assertFalse(recovered["potential"][0]["mcp"]["confirmed"])
            messages = (await tool("read", stream=sid, inbox_only=True))["messages"]
            self.assertEqual([m["body"] for m in messages], ["one finding"])
            self.assertFalse((await tool("read", stream=sid, inbox_only=True))["messages"])
            self.assertEqual(self.home.stat().st_mode & 0o077, 0)
            for name in ("streams.sqlite3", "bridge.sock"):
                self.assertEqual((self.home / name).stat().st_mode & 0o077, 0)
