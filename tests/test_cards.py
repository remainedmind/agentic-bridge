"""Synthetic harnesses only. Discovery must never run their commands or contact a provider."""

import json
import re
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml

from bridge.cards import PROFILES, load_profiles
from bridge.core import Bridge
from bridge.project import Catalog


class CardTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.project = self.base / "project"
        self.project.mkdir()
        catalog = Catalog()
        catalog.roots = {h: self.base / h for h in catalog.roots}
        catalog.roots["agy"] = self.base / "gemini" / "cli"
        for root in catalog.roots.values():
            root.mkdir(parents=True)
        self.roots = catalog.roots
        self.codex = sqlite3.connect(self.roots["codex"] / "state_5.sqlite")
        self.addCleanup(self.codex.close)
        self.codex.execute("""CREATE TABLE threads(id,cwd,rollout_path,history_mode,archived,updated_at,
                             name,title,preview,model,model_provider,reasoning_effort)""")
        self.thread("a", self.project)
        self.thread("outside", self.base)
        self.b = Bridge(":memory:", catalog)
        self.addCleanup(self.b.db.close)
        self.token = self.b.register("codex", "a", self.project)
        self.sid = self.call("create_stream", wake=True)["id"]
        self.target = {"stream": self.sid, "harness": "codex", "chat_id": "a"}

    def thread(self, key, path):
        with self.codex:
            self.codex.execute(
                """INSERT INTO threads VALUES(?,?,'','',0,1,'SECRET','SECRET','SECRET',
                                    'gpt-6.3-astra','openai','xhigh')""",
                (key, str(path)),
            )

    def call(self, op="agent_cards", **kwargs):
        return self.b.call(self.token, op, kwargs)

    def test_catalog_sources_aliases_and_live_reload(self):
        doc, aliases = load_profiles()
        self.assertTrue(doc["models"])
        cards = self.call()["potential"]
        self.assertEqual({c["model"] for c in cards}, set(doc["models"]))
        for mid, p in doc["models"].items():
            self.assertTrue(doc["sources"][p["source"]])
            for alias in p["aliases"]:
                self.assertEqual(aliases[alias.casefold()], mid)
        duplicate = self.base / "test.yaml"
        with patch("bridge.cards.PROFILES", duplicate):
            duplicate.write_text(PROFILES.read_text().replace("Complex implementation", "Example task"))
            self.assertIn("Example task", self.call(model="astra 6.3")["potential"][0]["strengths"])
            duplicate.write_text(PROFILES.read_text().replace("Sol 6.2", "Astra 6.3"))
            with self.assertRaisesRegex(ValueError, "duplicate aliases"):
                self.call()
            duplicate.write_text("bad: [SECRET")
            with self.assertRaisesRegex(ValueError, "Check capabilities"):
                self.call()
        self.assertEqual(self.call("status", stream=self.sid)["used"], 0)

    def test_profiles_routes_and_read_only_queries(self):
        cfg = {
            "model": {"provider": "openai-api", "default": "gpt-6.3-astra"},
            "providers": {
                "Local": {
                    "api": "http://127.0.0.1:8081/v1",
                    "api_key": "SECRET",
                    "models": {"demo-model": {}},
                }
            },
            "mcp_servers": {"Studio": {"command": "SECRET", "env": {"token": "SECRET"}}},
        }
        (self.roots["hermes"] / "config.yaml").write_text(yaml.safe_dump(cfg))
        with patch("bridge.harness.Session.start") as launch, patch("socket.socket.connect") as network:
            result = self.call(model="Astra 6.3")
            self.assertEqual(len(result["potential"]), 2)
            codex, hermes = result["potential"]
            self.assertEqual(codex["strengths"], hermes["strengths"])
            self.assertEqual(hermes["route"], "api")
            self.assertNotEqual(codex["mcp"], hermes["mcp"])
            self.assertNotIn("SECRET", json.dumps(result))
            local = self.call(harness="hermes", provider="local", model="demo-model")["potential"]
            self.assertEqual([c["route"] for c in local], ["local"])
            self.assertEqual(local[0].get("strengths", []), [])
            launch.assert_not_called()
            network.assert_not_called()
        self.assertEqual(self.b.one("SELECT count(*) FROM invites")[0], 0)

    def test_config_reports_and_scope(self):
        conf = self.roots["codex"] / "config.toml"
        conf.write_text('model="gpt-6-luna"\n[mcp_servers.Blender]\ncommand="SECRET"\nargs=["SECRET"]\n')
        args = dict(self.target, required_mcps=["blender"], required_inputs=["image"], require_wake=True)
        r = self.call(**args)
        self.assertNotIn("SECRET", json.dumps(r))
        card = r["potential"][0]
        self.assertEqual(card["configured_default"], "gpt-6-luna")
        self.assertEqual(card["model"], "gpt-6.3-astra")
        self.assertEqual(card["effort"], "xhigh")
        self.assertEqual(card["mcp"]["configured"], ["Blender"])
        self.assertIn("audio", card["inputs"])
        self.call(
            "report_capabilities", stream=self.sid, visible_mcps=["Blender"], confirmed_inputs=["image"]
        )
        self.assertTrue(self.call(**args)["potential"])
        self.call(
            "report_capabilities",
            stream=self.sid,
            confirmed_mcps=["Blender", "plugin"],
            route="signed-in",
            confirmed_inputs=["image", "video"],
        )
        confirmed = self.call(**args)["confirmed"][0]
        self.assertEqual(confirmed["route"], "signed-in")
        self.assertEqual(confirmed["expires_at"] - confirmed["reported_at"], 3600)
        self.assertTrue(
            self.call(**self.target, required_inputs=["video"], required_mcps=["plugin"])["confirmed"]
        )
        self.assertFalse(self.call(harness="codex", chat_id="a")["potential"][0]["mcp"]["confirmed"])
        sid = self.call("create_stream", wake=True)["id"]
        self.assertTrue(self.call(**dict(args, stream=sid))["potential"])
        override = self.project / ".codex"
        override.mkdir()
        (override / "config.toml").write_text("[mcp_servers.blender]\nenabled=false")
        self.assertIn("blender disabled", self.call(**args)["excluded"][0]["reasons"])
        self.call("join", stream=self.sid, wake=False)
        self.assertTrue(self.call(**self.target, require_wake=True)["excluded"])
        self.assertEqual(self.call("status", stream=self.sid)["used"], 0)

    def test_exact_chat_reads_its_own_linked_checkout(self):
        linked = self.base / "worktree"
        (self.base / "common").mkdir()
        (linked / ".codex").mkdir(parents=True)
        (linked / ".codex/config.toml").write_text("[mcp_servers.CheckoutOnly]\nenabled=true")
        self.thread("linked", linked)

        def fake_git(path, *args):
            if "--git-common-dir" in args and path in (linked, self.project):
                return str(self.base / "common")
            if "--show-toplevel" in args:
                return str(path)
            return ""

        with patch("bridge.project.git", side_effect=fake_git):
            result = self.call(harness="codex", chat_id="linked")
            self.assertEqual(result["potential"][0]["mcp"]["configured"], ["CheckoutOnly"])
            self.assertFalse(self.call(harness="codex", chat_id="a")["potential"][0]["mcp"]["configured"])
            self.assertFalse(self.call(harness="codex", chat_id="outside")["potential"])

    def test_report_expiry_and_model_change(self):
        args = dict(self.target, required_mcps=["Studio"])
        report = self.call("report_capabilities", stream=self.sid, confirmed_mcps=["Studio"])
        with patch("bridge.cards.time.time", return_value=report["expires_at"]):
            self.assertTrue(self.call(**args)["potential"])
        self.call("report_capabilities", stream=self.sid, confirmed_mcps=["Studio"])
        with self.codex:
            self.codex.execute("UPDATE threads SET model='gpt-6-luna' WHERE id='a'")
        card = self.call(**args)["potential"][0]
        self.assertFalse(card["mcp"]["confirmed"])
        self.assertEqual(card["model"], "gpt-6-luna")
        self.assertTrue(self.call(**self.target, required_inputs=["audio"])["excluded"])
        with self.assertRaises(ValueError):
            self.call("report_capabilities", stream=self.sid, model="Astra 6.3")

    def test_identity_validation_grants_and_boundaries(self):
        other = self.b.register("claude", "b", self.project)
        for op in ("agent_cards", "report_capabilities"):
            with self.assertRaises(ValueError):
                self.b.call(other, op, {"stream": self.sid})
        for forbidden in ("key", "chat_id", "harness"):
            with self.assertRaises((TypeError, ValueError)):
                self.call("report_capabilities", stream=self.sid, **{forbidden: "other"})
        with self.assertRaises(ValueError):
            self.call("report_capabilities", stream=self.sid, visible_mcps=["exec --token SECRET"])
        with self.assertRaises(ValueError):
            self.call(
                "report_capabilities",
                stream=self.sid,
                confirmed_mcps=["Blender"],
                unavailable_mcps=["blender"],
            )
        result = self.call(harness="codex", chat_id="outside")
        self.assertFalse(result["confirmed"] + result["potential"])
        self.assertTrue(result["gaps"])
        self.b.call(
            None, "allow", {"stream": self.sid, "harness": "claude", "settings": {"defaults": True}}, True
        )
        self.assertEqual(
            self.call(stream=self.sid)["approved"], [{"harness": "claude", "settings": {"defaults": True}}]
        )
        self.assertEqual(
            self.call("invite", stream=self.sid, harness="hermes", request_id="id")["state"],
            "needs_configuration",
        )

    def test_claude_local_tools_and_main_model(self):
        path = self.roots["claude"]
        (path / ".claude.json").write_text(
            json.dumps(
                {
                    "mcpServers": {"Base": {}},
                    "projects": {
                        str(self.project): {"mcpServers": {"Specific": {}}},
                        str(self.base): {"mcpServers": {"SECRET": {}}},
                    },
                }
            )
        )
        (self.project / ".mcp.json").write_text('{"mcpServers":{"Shared":{"command":"SECRET"}}}')
        directory = path / "projects" / re.sub("[^a-zA-Z0-9]", "-", str(self.project))
        directory.mkdir(parents=True)
        rows = [
            {"sessionId": "c", "cwd": str(self.project), "type": "user", "message": {"content": "SECRET"}},
            {"type": "assistant", "message": {"model": "claude-opus-5-5"}},
            {"type": "assistant", "isSidechain": True, "message": {"model": "SECRET"}},
        ]
        (directory / "c.jsonl").write_text("\n".join(map(json.dumps, rows)))
        result = self.call(harness="claude", chat_id="c")
        self.assertNotIn("SECRET", json.dumps(result))
        card = result["potential"][0]
        self.assertEqual(card["model"], "claude-opus-5-5")
        self.assertEqual(card["mcp"]["configured"], ["Base", "Shared", "Specific"])

    def test_hermes_native_unknown_model(self):
        with sqlite3.connect(self.roots["hermes"] / "state.db") as db:
            self.addCleanup(db.close)
            db.execute(
                "CREATE TABLE sessions(id,cwd,archived,parent_session_id,started_at,title,model,billing_provider)"
            )
            db.execute(
                "INSERT INTO sessions VALUES('e',?,0,NULL,1,'SECRET','future-model','Local')",
                (str(self.project),),
            )
        result = self.call(harness="hermes", chat_id="e")
        self.assertNotIn("SECRET", json.dumps(result))
        card = result["potential"][0]
        self.assertEqual(card["model"], "future-model")
        self.assertNotIn("ratings", card)

    def test_ignored_project_symlinks_and_malformed_settings(self):
        outside = self.base / "outside.json"
        outside.write_text('{"mcpServers":{"SECRET":{}}}')
        (self.project / ".mcp.json").symlink_to(outside)
        (self.roots["claude"] / ".claude.json").write_text('{"malformed":"SECRET"')
        result = self.call(harness="claude")
        self.assertNotIn("SECRET", json.dumps(result))
        self.assertTrue(result["gaps"])
        self.assertTrue(result["potential"])

    def test_agy_native_media_requires_access_check(self):
        root = self.roots["agy"]
        (root / "settings.json").write_text('{"model":"Gemini 4 Carbon (High)"}')
        (root.parent / "config").mkdir()
        (root.parent / "config/mcp_config.json").write_text('{"mcpServers":{"Dead":{"disabled":true}}}')
        args = {"harness": "agy", "model": "Carbon 4", "required_inputs": ["video"]}
        self.assertTrue(self.call(**args)["potential"])
        self.assertTrue(self.call(**args, required_mcps=["Dead"])["excluded"])
        with sqlite3.connect(root / "conversation_summaries.db") as db:
            self.addCleanup(db.close)
            db.execute(
                "CREATE TABLE conversation_summaries(conversation_id,workspace_uris,last_modified_time,title,preview)"
            )
            db.execute(
                "INSERT INTO conversation_summaries VALUES('q',?,0,'SECRET','SECRET')",
                (json.dumps([self.project.as_uri()]),),
            )
        token = self.b.register("agy", "q", self.project)
        sid = self.b.call(token, "create_stream", {})["id"]
        args = {"harness": "agy", "chat_id": "q", "stream": sid, "required_inputs": ["video"]}
        self.assertIsNone(self.call(**dict(args, stream=None))["potential"][0]["model"])
        self.b.call(
            token,
            "report_capabilities",
            {"stream": sid, "model": "Gemini 4 Carbon", "confirmed_inputs": ["video"]},
        )
        self.assertTrue(self.b.call(token, "agent_cards", args)["confirmed"])
        self.b.call(token, "report_capabilities", {"stream": sid, "unavailable_inputs": ["video"]})
        self.assertTrue(self.b.call(token, "agent_cards", args)["excluded"])
