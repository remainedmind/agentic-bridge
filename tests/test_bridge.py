import concurrent.futures
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from typing import ClassVar
from unittest.mock import patch
from uuid import uuid4

from bridge.core import Bridge
from bridge.dispatch import Dispatcher
from bridge.harness import HarnessError, Session, wake_codex


class FakeSession:
    created: ClassVar[list] = []

    def __init__(self, name, cwd, sid, **kwargs):
        self.created.append(self)
        self.id = sid or "new" + str(len(self.created))
        self.name = name
        self.options = kwargs
        self.cwd = cwd
        self.turns = []
        self.gate = threading.Event()
        self.closed = False

    def turn(self, text):
        if not self.turns and "connection check" in text:
            return "READY"
        frame = json.loads(text.split("\n", 1)[1])
        self.turns.append(frame)
        if frame["body"] == "wait":
            self.gate.wait(1)
        if frame["body"] == "fail":
            raise HarnessError("Approval required in original terminal")
        return "response for " + frame["id"]

    def close(self):
        self.closed = True


class StreamTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.base = self.root / "start"
        self.base.mkdir()
        (self.base / "sub").mkdir()
        self.paths = {"b": self.base / "sub", "a": self.base, "c": self.base, "wrong": self.root}
        self.roots = {"claude": self.root, "codex": self.root}
        self.path = self.root / "stream.db"
        self.b = Bridge(self.path, self)
        self.addCleanup(lambda: self.b.db.close())
        self.keys = {}
        for sid, p in self.paths.items():
            token = self.b.register("codex" if sid == "a" else "claude", sid, p)
            self.keys[sid] = token
        self.sid = self.b.call(self.keys["a"], "create_stream", {})["id"]
        FakeSession.created = []
        self.d = Dispatcher(self.b, self.root, FakeSession)
        self.d.start()
        self.addCleanup(self.d.close)

    def find(self, project, harness, chat_id):
        return {"matches": [{"cwd": str(self.paths[chat_id])}] if chat_id in self.paths else []}

    def call(self, op, user="a", **args):
        return self.b.call(self.keys[user], op, dict(stream=self.sid, **args))

    def operator(self, action, **kw):
        return self.b.call(None, "manage", dict(stream=self.sid, action=action, **kw), True)

    def until(self, fn):
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline:
            result = fn()
            if result:
                return result
            time.sleep(0.04)
        self.fail("Timed out waiting for dispatch")

    def invitation(self, iid, state):
        return self.until(
            lambda: next(
                (i for i in self.call("status")["invitations"] if i["id"] == iid and i["state"] == state),
                None,
            )
        )

    def join(self, sid="b"):
        self.call("invite", harness="claude", chat_id=sid, mode="live", request_id="invite" + sid)
        self.invitation("invite" + sid, "awaiting_join")
        self.call("join", sid)

    def send(self, mid, body="hi", target="claude:b"):
        return self.call("send", message_id=mid, to=[target], text=body)

    def ask_codex(self, mid, kind="question"):
        return self.call("send", "b", message_id=mid, to=["codex:a"], kind=kind, text="Check the example")

    def test_custom_queue_uses_isolated_home(self):
        with patch("bridge.harness.subprocess.run") as run:
            run.return_value.returncode = 0
            wake_codex(str(uuid4()), self.sid, str(self.base), self.root)
            self.assertEqual(run.call_args.kwargs["env"]["CODEX_HOME"], str(self.root))
            self.assertEqual(run.call_args.args[0][:2], ["codex", "queue"])

    def test_codex_wake_uses_exact_id_without_resume(self):
        thread = str(uuid4())
        with patch("bridge.harness.subprocess.run") as run:
            run.return_value.returncode = 0
            wake_codex(thread, self.sid, str(self.base))
            args = run.call_args.args[0]
            self.assertEqual(args[1:5], ["queue", "--thread", thread, "--message"])
            self.assertNotIn("--resume", args)
            self.assertIn(self.sid, args[-1])
            self.assertIn("inbox_only=true", args[-1])
            with self.assertRaises(ValueError):
                wake_codex("ambiguous name", self.sid, str(self.base))
            self.assertEqual(run.call_count, 1)

    @patch("bridge.dispatch.WAKE_DELAY", 0)
    @patch("bridge.dispatch.wake_codex")
    def test_codex_opener_polls_and_invited_codex_wakes(self, queue):
        self.keys["b"] = self.b.register("codex", "b", self.paths["b"])
        self.assertEqual(self.call("join")["members"][0]["codex_wake"], 0)
        self.call("invite", harness="codex", chat_id="b", mode="live", request_id="invite-b")
        self.invitation("invite-b", "awaiting_join")
        self.call("join", "b")
        self.send("question", target="codex:b")
        self.until(lambda: queue.call_count)
        self.call("send", "b", message_id="response", reply_to="question", text="done")
        self.ask_codex("update", "progress")
        time.sleep(0.35)
        queue.assert_called_once_with("b", self.sid, str(self.paths["b"]))
        self.assertEqual(self.call("read", reply_to="question")["messages"][0]["id"], "response")
        self.assertIn("update", [m["id"] for m in self.call("read", inbox_only=True)["messages"]])
        self.call("join", "b", wake=False)
        members = self.call("join", "b")["members"]
        self.assertFalse(any(m["codex_wake"] for m in members))

    @patch("bridge.dispatch.WAKE_DELAY", 0.15)
    @patch("bridge.dispatch.wake_codex")
    def test_codex_wake_coalesces_until_read(self, queue):
        self.call("join", wake=True)
        self.join()
        self.call("read", inbox_only=True)
        self.ask_codex("one")
        self.ask_codex("two")
        self.ask_codex("two")
        self.until(lambda: queue.call_count)
        self.ask_codex("three")
        self.call("join")
        time.sleep(0.45)
        queue.assert_called_once_with("a", self.sid, str(self.base))
        receipts = self.call("status")["deliveries"][:3]
        self.assertTrue(all(d["state"] == "queued" for d in receipts))
        self.assertTrue(any("Awaiting inbox read" in (d["detail"] or "") for d in receipts))
        messages = self.call("read", inbox_only=True)["messages"]
        self.assertEqual([r["id"] for r in messages], ["one", "two", "three"])
        self.ask_codex("followup")
        self.until(lambda: queue.call_count == 2)
        self.assertEqual(self.call("status")["used"], 5)

    @patch("bridge.dispatch.WAKE_DELAY", 0.15)
    @patch("bridge.dispatch.wake_codex")
    def test_codex_wake_suppressed_for_waiting_paused_and_opt_out(self, queue):
        self.call("join", wake=True)
        self.join()
        self.call("read", inbox_only=True)
        with concurrent.futures.ThreadPoolExecutor(1) as pool:
            reader = pool.submit(self.call, "read", inbox_only=True, wait=2)
            self.until(lambda: self.b.waiters)
            self.ask_codex("already-reading")
            self.assertEqual(reader.result(timeout=3)["messages"][0]["id"], "already-reading")
        self.ask_codex("context", "note")
        time.sleep(0.4)
        self.call("join", wake=False)
        self.ask_codex("quiet")
        time.sleep(0.4)
        self.call("join", wake=True)
        time.sleep(0.4)
        self.ask_codex("paused")
        self.operator("pause")
        time.sleep(0.4)
        queue.assert_not_called()
        self.operator("resume")
        self.until(lambda: queue.call_count == 1)
        self.operator("end")
        self.assertEqual(queue.call_count, 1)

    @patch("bridge.dispatch.WAKE_DELAY", 0)
    @patch("bridge.dispatch.wake_codex")
    def test_codex_pause_during_lookup_defers_wake_until_resume(self, queue):
        self.call("join", wake=True)
        self.join()
        original = self.find

        def pause_during_lookup(*args, **kwargs):
            self.operator("pause")
            return original(*args, **kwargs)

        with patch.object(self, "find", side_effect=pause_during_lookup):
            self.ask_codex("pending")
            self.until(lambda: self.call("status")["state"] == "paused" and not self.d.busy)
        queue.assert_not_called()
        self.operator("resume")
        self.until(lambda: queue.call_count == 1)
        self.call("send", reply_to="pending", message_id="answer", text="done")
        receipt = next(d for d in self.call("status")["deliveries"] if d["id"] == "pending")
        self.assertEqual((receipt["state"], receipt["detail"]), ("answered", None))

    @patch("bridge.dispatch.WAKE_DELAY", 0)
    @patch("bridge.dispatch.wake_codex")
    def test_codex_rechecks_original_chat_and_skips_finished_member(self, queue):
        self.call("join", wake=True)
        self.join()
        self.paths["a"] = self.base / "sub"
        self.ask_codex("changed")
        self.until(
            lambda: any("unconfirmed" in (r["detail"] or "") for r in self.call("status")["deliveries"])
        )
        self.paths["a"] = self.base
        self.call("read", inbox_only=True)
        self.ask_codex("update", "progress")
        self.until(lambda: queue.call_count == 1)
        self.call("read", inbox_only=True)
        self.call("control", action="finish")
        self.ask_codex("done", "final")
        time.sleep(0.35)
        queue.assert_called_once_with("a", self.sid, str(self.base))

    @patch("bridge.dispatch.WAKE_DELAY", 0)
    @patch("bridge.dispatch.wake_codex", side_effect=HarnessError("unavailable"))
    def test_codex_failure_keeps_message_and_does_not_retry_after_restart(self, queue):
        self.call("join", wake=True)
        self.join()
        self.ask_codex("lost")
        self.until(
            lambda: any("unconfirmed" in (r["detail"] or "") for r in self.call("status")["deliveries"])
        )
        recovered = Bridge(self.path, self)
        self.addCleanup(recovered.db.close)
        dispatcher = Dispatcher(recovered, self.root, FakeSession)
        with recovered.lock, recovered.db:
            self.assertEqual(dispatcher.tick(), [])
        messages = recovered.call(self.keys["a"], "read", {"stream": self.sid, "inbox_only": True})[
            "messages"
        ]
        self.assertEqual([m["id"] for m in messages if m["kind"] == "question"], ["lost"])
        self.assertEqual(queue.call_count, 1)

    def test_membership_and_wrong_project(self):
        with self.assertRaises(ValueError):
            self.call("join", "b")
        with self.assertRaises(ValueError):
            self.call("read", "c")
        for s in ("wrong", "unknown"):
            self.call("invite", harness="claude", chat_id=s, request_id=s, mode="saved")
            self.invitation(s, "unavailable")
        self.assertEqual(len(FakeSession.created), 0)
        self.join()
        (self.base / "sub").rename(self.root / "gone")
        with self.assertRaises(OSError):
            self.call("join", "b")

    def test_direct_and_broadcast(self):
        self.join()
        self.join("c")
        self.send("one")
        self.assertEqual(self.call("read", "c", inbox_only=True)["messages"], [])
        self.assertEqual(self.call("read", "c")["messages"][-1]["body"], "hi")
        self.assertEqual(len(self.call("read", "b", inbox_only=True)["messages"]), 1)
        with self.assertRaises(ValueError):
            self.call("send", "c", text="wrong", reply_to="one", message_id="bad")
        self.assertTrue(self.send("one")["duplicate"])
        with self.assertRaises(ValueError):
            self.send("one", "new")
        self.assertEqual(self.send("all", target="*")["targets"], ["claude:b", "claude:c"])
        self.assertTrue(self.send("all", target="*")["duplicate"])
        self.assertEqual(self.call("status")["used"], 5)
        for sid in ("b", "c"):
            self.assertEqual(
                [r["id"] for r in self.call("read", sid, inbox_only=True)["messages"]], ["all"]
            )

    def test_limit_at_three_reconnect_and_resume(self):
        self.operator("pause")
        self.operator("resume", limit=3)
        self.join()
        self.call("invite", harness="claude", chat_id="b", mode="live", request_id="inviteb")
        self.send("q")
        self.call("send", "b", message_id="answer", text="ok", reply_to="q")
        self.assertEqual(self.call("join", "b")["state"], "paused")
        self.assertFalse(self.send("next")["accepted"])
        self.assertEqual(self.call("status")["used"], 3)
        self.assertEqual(self.call("read", reply_to="q")["messages"][0]["body"], "ok")
        self.operator("resume")
        self.assertTrue(self.send("next")["accepted"])
        self.assertEqual(self.call("status")["used"], 1)

    def test_pause_no_partial_fanout(self):
        self.join()
        self.join("c")
        self.operator("pause")
        self.operator("resume", limit=1)
        self.assertFalse(self.send("all", target="*")["accepted"])
        self.assertEqual(self.call("status")["used"], 0)
        self.assertFalse(any(m["id"] == "all" for m in self.call("read")["messages"]))
        self.operator("resume", limit=2)
        self.assertTrue(self.send("all", target="*")["accepted"])
        self.call("send", "b", text="late answer", message_id="late", reply_to="all")
        self.assertEqual(self.call("status")["deliveries"][0]["state"], "held")
        self.operator("resume", limit=8)
        self.assertEqual(self.call("status")["used"], 1)
        self.assertEqual(self.call("read", reply_to="all")["messages"][0]["body"], "late answer")

    def test_progress_final_replay_and_finish(self):
        self.join()
        self.join("c")
        self.call("read", inbox_only=True)
        self.call("send", "b", message_id="routine", kind="note", text="none", to=["claude:c"])
        for kind in ("progress", "final"):
            self.call("send", "c", kind=kind, message_id=kind, text=kind)
        self.call("join")
        self.assertEqual(
            [m["id"] for m in self.call("read", inbox_only=True)["messages"]], ["progress", "final"]
        )
        self.assertFalse(self.call("read", inbox_only=True)["messages"])
        for sid in "abc":
            result = self.call("control", sid, action="finish")
        self.assertEqual(result["state"], "ended")
        with self.assertRaises(ValueError):
            self.send("new")

    def test_wait_and_end(self):
        self.join()
        self.send("q")
        self.assertFalse(self.call("read", reply_to="q", wait=0.05)["messages"])
        with concurrent.futures.ThreadPoolExecutor(1) as pool:
            future = pool.submit(self.call, "read", reply_to="q", wait=10)
            self.until(lambda: self.b.waiters)
            self.operator("end")
            self.assertEqual(future.result(timeout=2)["state"], "ended")

    def test_approval_scope_starting_directory_and_decline(self):
        self.join()
        settings = {"provider": "test-provider", "model": "mock-model"}
        opts = {"harness": "hermes", "request_id": "start", "settings": settings}
        self.assertEqual(self.call("invite", "b", **opts)["state"], "needs_configuration")
        self.assertFalse(FakeSession.created)
        with self.assertRaises(ValueError):
            self.b.call(self.keys["b"], "decide", {"request_id": "start"})
        for _ in range(2):
            self.b.call(None, "decide", {"request_id": "start"}, True)
            self.call("invite", "b", **opts)
        self.invitation("start", "joined")
        self.assertEqual(len(FakeSession.created), 1)
        child = FakeSession.created[0]
        self.assertEqual(child.cwd, str(self.base))
        self.assertEqual(child.options["provider"], "test-provider")
        self.call("invite", harness="agy", request_id="no")
        self.b.call(None, "decide", {"request_id": "no", "decline": True}, True)
        self.assertEqual(self.call("invite", harness="agy", request_id="no")["state"], "declined")
        with self.assertRaises(ValueError):
            self.call("invite", harness="agy", request_id="no", settings={"defaults": True})
        self.assertEqual(len(FakeSession.created), 1)

    def test_claude_review_timeout_after_connection(self):
        self.call("invite", harness="claude", chat_id="b", mode="saved", request_id="resume")
        self.invitation("resume", "joined")
        session = FakeSession.created[0]
        self.assertEqual(session.timeout, 15 * 60)
        self.assertEqual(Session("claude", self.base).timeout, 240)

    def test_worker_busy_error_and_retries(self):
        self.b.call(
            None, "allow", {"stream": self.sid, "harness": "agy", "settings": {"defaults": True}}, True
        )
        self.call("invite", harness="agy", request_id="new")
        target = self.invitation("new", "joined")["target"]
        self.assertEqual(
            self.call("invite", harness="agy", request_id="other", settings={"model": "different"})[
                "state"
            ],
            "needs_configuration",
        )
        session = FakeSession.created[0]
        self.send("m1", "wait", target)
        self.until(lambda: session.turns)
        self.send("m2", "second", target)
        self.send("m2", "second", target)
        self.assertEqual(len(session.turns), 1)
        session.gate.set()
        for mid in ("m1", "m2"):
            self.assertEqual(
                self.call("read", wait=3, reply_to=mid)["messages"][0]["body"], "response for " + mid
            )
        self.send("m3", "fail", target)
        self.until(
            lambda: any(
                d["id"] == "m3" and d["state"] == "uncertain" for d in self.call("status")["deliveries"]
            )
        )
        self.send("m3", "fail", target)
        self.assertEqual([f["id"] for f in session.turns], ["m1", "m2", "m3"])
        self.operator("end")
        self.until(lambda: session.closed)

    def test_recovery(self):
        self.join()
        self.send("m")
        self.call("read", "b", inbox_only=True)
        self.send("n")
        self.operator("pause")
        with self.b.lock, self.b.db:
            self.b.db.execute("UPDATE deliveries SET state='sending' WHERE message='n'")
        recovered = Bridge(self.path, self)
        self.addCleanup(recovered.db.close)
        status = recovered.call(self.keys["a"], "status", {"stream": self.sid})
        self.assertEqual(status["state"], "paused")
        self.assertEqual(status["used"], 3)
        states = {row["id"]: row["state"] for row in status["deliveries"]}
        self.assertEqual((states["m"], states["n"]), ("accepted", "uncertain"))

    def test_harness_safety(self):
        session = Session("claude", self.base, "existing")
        with self.assertRaises(HarnessError):
            session.identify("copy")
        with self.assertRaises(ValueError):
            Session("hermes", self.base, "a", model="new")
        for url, fallback in [("https://example.org", "[]"), ("http://127.0.0.1:8081", "[other]")]:
            (self.root / "config.yaml").write_text(
                f"providers:\n  Local:\n    api: {url}\n    models: [Demo]\nfallback_providers: {fallback}\n"
            )
            local = Session(
                "hermes",
                self.base,
                model="Demo",
                provider="Local",
                local_only=True,
                env={"HERMES_HOME": str(self.root)},
            )
            with self.assertRaises(HarnessError):
                local.check_local()
