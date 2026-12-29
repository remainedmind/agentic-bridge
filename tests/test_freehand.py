import fcntl
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from bridge.core import Bridge
from bridge.dispatch import Dispatcher
from bridge.harness import HarnessError, Session
from bridge.project import Catalog, freehand_identity, location


class FreeHandTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name).resolve()
        self.cwd = base / "project"
        self.cwd.mkdir()
        self.home = base / "freehand"
        self.sid = "20261219-120000-abcdef"
        self.directory = self.home / "sessions" / self.sid
        (self.directory / "log").mkdir(parents=True)
        (self.directory / ".state").mkdir()
        self.info = self.directory / "session.json"
        self.info.write_text(json.dumps(dict(id=self.sid, cwd=str(self.cwd), title="Plan")))
        config = dict(
            model="fixture",
            provider="anthropic",
            reasoning_effort="low",
            workdir=str(self.cwd),
            mcp_servers={"agenticbridge": {"env": {"TOKEN": "secret"}}},
        )
        for d in (self.home, self.directory):
            (d / "config.json").write_text(json.dumps(config))
        (self.directory / "log/journal.jsonl").write_text(
            '{"kind":"user","text":"First"}\n{"kind":"assistant","text":"discussion sensitive-text"}\n'
        )
        env = patch.dict(os.environ, FREEHAND_HOME=str(self.home), FREEHAND_SESSION=str(self.directory))
        env.start()
        self.addCleanup(env.stop)
        self.catalog = Catalog()
        self.project = location(self.cwd)["project"]
        self.b = Bridge(":memory:", self.catalog)
        self.addCleanup(self.b.db.close)
        self.token = self.b.register(**freehand_identity())
        self.stream = self.b.call(self.token, "create_stream", {})["id"]

    def test_discovery_identity_and_cards(self):
        result = self.catalog.find(self.project, "discussion", "freehand")
        self.assertEqual(result["matches"][0]["chat_id"], self.sid)
        self.assertNotIn("sensitive-text", str(result))
        self.assertFalse(self.catalog.find("dir:" + str(self.home), harness="freehand")["matches"])
        args = dict(stream=self.stream, harness="freehand", chat_id=self.sid)
        card = self.b.call(self.token, "agent_cards", args)["confirmed"][0]
        self.assertEqual(card["connection"]["wake"], "disabled")
        self.assertEqual((card["model"], card["provider"], card["effort"]), ("fixture", "anthropic", "low"))
        self.assertEqual(card["mcp"]["configured"], ["agenticbridge"])
        self.assertNotIn("secret", str(card))
        self.info.write_text(json.dumps(dict(id=self.sid, cwd=str(self.home))))
        with self.assertRaises(ValueError):
            freehand_identity()
        self.assertFalse(self.catalog.find(self.project, harness="freehand")["matches"])

    def test_reject_prefix_and_changed_workdir(self):
        for sid, cwd in ((self.sid[:-1], self.cwd), (self.sid, self.home)):
            session = Session("freehand", cwd, sid)
            with patch.object(session, "start") as launch, self.assertRaises((ValueError, HarnessError)):
                session.turn("ignored")
            launch.assert_not_called()

    @patch("bridge.dispatch.WAKE_DELAY", 0)
    def test_live_wake_waits_for_lock_and_coalesces(self):
        worker = Mock()
        dispatcher = Dispatcher(self.b, self.home, worker)
        self.b.call(self.token, "join", dict(stream=self.stream, wake=True))
        target = "freehand:" + self.sid
        self.b.register("claude", "peer", self.cwd)
        self.b.db.execute("INSERT INTO members(stream,chat) VALUES(?,?)", (self.stream, "claude:peer"))
        self.b.send(self.stream, "claude:peer", "private body", "one", [target])
        with (self.directory / ".state/session.lock").open("w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            for job in dispatcher.tick():
                dispatcher.work(*job)
            worker.assert_not_called()
        for job in dispatcher.tick():
            dispatcher.work(*job)
        worker.assert_called_once()
        self.assertEqual(worker.call_args.args[2], self.sid)
        prompt = worker.return_value.turn.call_args.args[0]
        self.assertIn(self.stream, prompt)
        self.assertNotIn("private body", prompt)
        self.assertFalse(dispatcher.tick())
