"""One local account, one durable stream log. Harness calls run outside transactions."""

import json
import secrets
import sqlite3
import threading
import time
from uuid import uuid4

from .cards import Cards
from .project import HARNESSES, Catalog, belongs, location

SCHEMA = """
CREATE TABLE IF NOT EXISTS chats(
 key TEXT PRIMARY KEY, cwd TEXT NOT NULL, token TEXT UNIQUE, managed INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS streams(
 id TEXT PRIMARY KEY, project TEXT, cwd TEXT, origin TEXT, cap INTEGER, used INTEGER, state TEXT,
 exhausted INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS grants(
 stream TEXT, harness TEXT, config TEXT, PRIMARY KEY(stream,harness));
CREATE TABLE IF NOT EXISTS members(
 stream TEXT, chat TEXT, finished INTEGER DEFAULT 0, PRIMARY KEY(stream,chat));
CREATE TABLE IF NOT EXISTS live_wakes(
 stream TEXT, chat TEXT, after_seq INTEGER NOT NULL, PRIMARY KEY(stream,chat));
CREATE TABLE IF NOT EXISTS invites(
 id TEXT PRIMARY KEY, stream TEXT, sender TEXT, harness TEXT, target TEXT, config TEXT,
 mode TEXT, state TEXT, detail TEXT, requested TEXT);
CREATE TABLE IF NOT EXISTS messages(
 seq INTEGER PRIMARY KEY, id TEXT UNIQUE, stream TEXT, sender TEXT, kind TEXT,
 body TEXT, parent TEXT, created REAL, audience TEXT);
CREATE INDEX IF NOT EXISTS timeline ON messages(stream,seq);
CREATE TABLE IF NOT EXISTS deliveries(
 message TEXT, target TEXT, state TEXT, detail TEXT, PRIMARY KEY(message,target));
"""


def uid():
    return uuid4().hex


def check(ok, reason):
    if not ok:
        raise ValueError(reason)


def config(harness, options):
    check(
        isinstance(options, dict)
        and set(options) <= {"provider", "model", "effort", "defaults", "local_only"},
        "Use provider, model, effort, local_only or defaults",
    )
    if "provider" in options:
        check(harness in ("hermes", "freehand"), "Only Hermes and FreeHand support providers")
    if harness == "freehand":
        check(
            options.get("provider") in (None, "openai-responses", "openai-chat", "anthropic", "copilot"),
            "Unknown FreeHand provider",
        )
        check(
            options.get("effort") in (None, "none", "low", "medium", "high", "xhigh", "max"),
            "Unknown FreeHand effort",
        )
    if "local_only" in options:
        check(harness == "hermes", "Local-only requires Hermes")
        check(
            options["local_only"] is True and "provider" in options, "Local-only needs an explicit provider"
        )
    if "defaults" in options:
        check(len(options) == 1 and options["defaults"] is True, "Choose defaults or specific settings")
    else:
        check(
            "model" in options
            and all(
                isinstance(v, str)
                and v.strip()
                and not v.startswith("-")
                and "\n" not in v
                and len(v) <= 256
                for k, v in options.items()
                if k != "local_only"
            ),
            "Choose a model or explicitly select defaults",
        )
    return options


class Bridge:
    def __init__(self, path, catalog=None):
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        if self.one("SELECT 1 FROM sqlite_master WHERE type='table' AND name='codex_wakes'"):
            self.db.execute("ALTER TABLE codex_wakes RENAME TO live_wakes")
        self.db.executescript(SCHEMA)
        self.lock = threading.RLock()
        self.catalog = catalog or Catalog()
        self.cards = Cards(self.catalog)
        self.waiters = {}
        with self.db:
            # Never re-open a writer automatically after losing its process.
            self.db.execute("UPDATE chats SET managed=0")
            self.db.execute(
                "UPDATE deliveries SET state='uncertain',detail='Service restarted during delivery' WHERE state='sending'"
            )
            self.db.execute(
                "UPDATE invites SET state='uncertain',detail='Check the harness before retrying' WHERE state='starting'"
            )

    def one(self, sql, *params):
        return self.db.execute(sql, params).fetchone()

    def rows(self, sql, *params):
        return [dict(r) for r in self.db.execute(sql, params)]

    def register(self, harness, chat_id, cwd, managed=False, token=None):
        check(
            harness in HARNESSES
            and isinstance(chat_id, str)
            and 0 < len(chat_id) <= 256
            and not any(x in chat_id for x in ("/", "\n", ":", "\0")),
            "Invalid identity",
        )
        key = harness + ":" + chat_id
        path = location(cwd)["cwd"]
        old = self.one("SELECT * FROM chats WHERE key=?", key)
        if old:
            check(old["cwd"] == path, "Working directory changed. Verify this chat again.")
            if managed and not old["managed"]:
                check(token == old["token"], "Chat already connected")
                self.db.execute("UPDATE chats SET managed=1 WHERE key=?", (key,))
                self.db.execute("DELETE FROM live_wakes WHERE chat=?", (key,))
            return old["token"]
        token = token or secrets.token_urlsafe(32)
        self.db.execute("INSERT INTO chats VALUES(?,?,?,?)", (key, path, token, managed))
        return token

    def stream(self, sid, key):
        row = self.one(
            "SELECT s.* FROM streams s JOIN members m ON s.id=m.stream WHERE s.id=? AND m.chat=?", sid, key
        )
        check(row, "Unknown stream or unconfirmed participant")
        info = location(self.one("SELECT cwd FROM chats WHERE key=?", key)[0])
        check(belongs(row["project"], info), "Participant is outside this project")
        return row

    def call(self, token, op, args, operator=False):
        if op == "read":
            return self.read(token, **args)
        if op in ("agent_cards", "report_capabilities"):
            args = args.copy()
            sid = args.pop("stream", None)
            with self.lock:
                actor = self.actor(token)
                key, cwd = actor["key"], actor["cwd"]
                if op == "report_capabilities":
                    stream = self.stream(sid, key)
                    check(stream["state"] != "ended", "Stream ended")
                else:
                    state = self.status(sid, key) if sid else None
            # Inspect harness files outside the dispatch lock.
            if op == "report_capabilities":
                return self.cards.report(sid, key, stream["project"], cwd, **args)
            project = state["project"] if state else location(cwd)["project"]
            return self.cards.query(project, state["cwd"] if state else cwd, state, **args)
        if op == "find_chats":
            with self.lock:
                actor = self.actor(token)
                args = args.copy()
                sid = args.pop("stream", None)
                proj = (
                    self.stream(sid, actor["key"])["project"] if sid else location(actor["cwd"])["project"]
                )
            return self.catalog.find(proj, **args)
        with self.lock, self.db:
            if operator and op == "pair":
                return {"token": self.register(**args)}
            if operator and op == "decide":
                return self.decide(**args)
            if operator and op == "manage":
                return self.change(**args)
            if operator and op == "allow":
                return self.allow(**args)
            actor = self.actor(token)
            if op == "whoami":
                return dict(key=actor["key"], **location(actor["cwd"]))
            if op == "create_stream":
                cap = args.get("limit", 50)
                check(type(cap) is int and 0 < cap <= 100000, "Invalid delivery limit")
                sid = uid()
                info = location(actor["cwd"])
                self.db.execute(
                    "INSERT INTO streams VALUES (?,?,?,?,?,0,'active',0)",
                    (sid, info["project"], info["cwd"], actor["key"], cap),
                )
                self.db.execute("INSERT INTO members(stream,chat) VALUES(?,?)", (sid, actor["key"]))
                self.set_wake(sid, actor["key"], args.get("wake"))
                return self.status(sid, actor["key"])
            ops = {
                "join": self.join,
                "status": self.status,
                "send": self.send,
                "invite": self.invite,
                "control": self.control,
                "inbox": self.inbox,
            }
            check(op in ops, "Unknown operation")
            return ops[op](key=actor["key"], **args)

    def actor(self, token):
        row = self.one("SELECT * FROM chats WHERE token=?", token)
        check(row, "Pair this chat with the local bridge first")
        return row

    def status(self, stream, key):
        s = dict(self.stream(stream, key))
        s["members"] = []
        for row in self.rows(
            """SELECT key,cwd,managed,finished, (w.chat IS NOT NULL AND NOT managed AND NOT finished)
               AS subscribed FROM chats JOIN members m ON m.chat=key
               LEFT JOIN live_wakes w ON w.stream=m.stream AND w.chat=m.chat WHERE m.stream=?""",
            stream,
        ):
            try:
                subscribed = row.pop("subscribed")
                row["codex_wake"] = int(subscribed and row["key"].startswith(("codex:", "custom:")))
                row["freehand_wake"] = int(subscribed and row["key"].startswith("freehand:"))
                info = location(row["cwd"])
                if not belongs(s["project"], info):
                    raise ValueError()
                row.update(info)
            except (OSError, ValueError):
                row["unavailable"] = True
            s["members"].append(row)
        s["invitations"] = self.rows(
            "SELECT * FROM invites WHERE stream=? ORDER BY rowid DESC LIMIT 50", stream
        )
        s["approved"] = self.rows("SELECT harness,config FROM grants WHERE stream=?", stream)
        s["deliveries"] = self.rows(
            """SELECT seq,id,target,state,detail,created FROM deliveries JOIN messages ON message=id
                                  WHERE stream=? ORDER BY seq DESC LIMIT 50""",
            stream,
        )
        return s

    def inbox(self, key):
        return {
            "invitations": self.rows(
                "SELECT id,stream,sender FROM invites WHERE target=? AND state='awaiting_join'", key
            ),
            "streams": self.rows(
                "SELECT m.stream,s.state FROM members m JOIN streams s ON s.id=m.stream WHERE chat=?", key
            ),
        }

    def set_wake(self, stream, key, enabled):
        if not key.startswith(("codex:", "custom:", "freehand:")):
            return
        if enabled is None:
            if key.startswith(("codex:", "custom:")):
                # Openers start quiet. Reconnecting keeps the chat's current setting.
                return
            enabled = False
        if type(enabled) is not bool:
            raise ValueError("Expected a boolean wake setting")
        if not enabled:
            self.db.execute("DELETE FROM live_wakes WHERE stream=? AND chat=?", (stream, key))
            return
        # A new subscription covers future traffic only. A reconnect keeps its starting point.
        self.db.execute(
            """INSERT OR IGNORE INTO live_wakes(stream,chat,after_seq)
               SELECT ?,key,coalesce((SELECT max(seq) FROM messages WHERE stream=?),0)
               FROM chats WHERE key=? AND managed=0""",
            (stream, stream, key),
        )

    def join(self, stream, key, wake=None):
        if not self.one("SELECT 1 FROM members WHERE stream=? AND chat=?", stream, key):
            invite = self.one(
                "SELECT * FROM invites WHERE stream=? AND target=? AND state='awaiting_join'", stream, key
            )
            check(invite, "A matching invitation is required")
            self.confirm(invite["id"], key)
            if wake is None and key.startswith(("codex:", "custom:")):
                wake = True
        self.set_wake(stream, key, wake)
        return self.status(stream, key)

    def confirm(self, iid, key):
        inv = self.one("SELECT * FROM invites WHERE id=?", iid)
        check(inv and inv["state"] in ("starting", "awaiting_join"), "Invitation is no longer active")
        check(not inv["target"] or inv["target"] == key, "Wrong participant")
        check(key.split(":")[0] == inv["harness"], "Wrong harness")
        s = self.one("SELECT * FROM streams WHERE id=?", inv["stream"])
        check(s["state"] != "ended", "Stream ended")
        info = location(self.one("SELECT cwd FROM chats WHERE key=?", key)[0])
        check(belongs(s["project"], info), "Project mismatch")
        self.db.execute("INSERT OR IGNORE INTO members(stream,chat) VALUES(?,?)", (s["id"], key))
        self.db.execute("UPDATE invites SET state='joined',target=?,detail=NULL WHERE id=?", (key, iid))
        self.notice(s, key + " joined")

    def notice(self, s, text):
        self._record(s["id"], uid(), "bridge", "notice", text, None, [s["origin"]], "inbox")

    def reserve(self, s, count):
        check(s["state"] != "ended", "Stream ended")
        if s["state"] == "paused":
            return False
        used = s["used"] + count
        if used >= s["cap"]:
            self.db.execute("UPDATE streams SET state='paused',exhausted=1 WHERE id=?", (s["id"],))
            self.notice(s, "Delivery limit reached. Resume or end the stream.")
        if used > s["cap"]:
            return False
        self.db.execute("UPDATE streams SET used=? WHERE id=?", (used, s["id"]))
        return True

    def allow(self, stream, harness, settings):
        check(
            self.one("SELECT 1 FROM streams WHERE id=? AND state!='ended'", stream),
            "Unknown or ended stream",
        )
        check(harness in HARNESSES, "Unknown harness")
        self.db.execute(
            "INSERT OR REPLACE INTO grants VALUES(?,?,?)",
            (stream, harness, json.dumps(config(harness, settings), sort_keys=True)),
        )
        return {"stream": stream, "harness": harness, "settings": settings}

    def invite(self, stream, key, harness, request_id, chat_id=None, settings=None, mode="auto"):
        s = self.stream(stream, key)
        check(harness in HARNESSES and mode in ("auto", "live", "saved"), "Unknown harness or mode")
        check(isinstance(request_id, str) and 0 < len(request_id) <= 128, "Use a stable invitation ID")
        check(chat_id is None or (isinstance(chat_id, str) and chat_id.strip()), "Use an exact chat ID")
        target = harness + ":" + chat_id if chat_id else None
        check(target or mode == "auto", "Choose auto when launching a new participant")
        check(not target or not settings, "Existing chats keep their settings")
        requested = json.dumps([target, mode, settings], sort_keys=True)
        old = self.one("SELECT * FROM invites WHERE id=?", request_id)
        if old:
            check(
                old["stream"] == stream
                and old["sender"] == key
                and old["harness"] == harness
                and old["requested"] == requested,
                "Invitation ID conflict",
            )
            return dict(old)
        if target:
            if self.one("SELECT 1 FROM members WHERE stream=? AND chat=?", stream, target):
                return {"target": target, "state": "joined"}
            previous = self.one(
                """SELECT * FROM invites WHERE stream=? AND target=?
                              AND state IN ('starting','ready','awaiting_join','uncertain')""",
                stream,
                target,
            )
            if previous:
                return dict(previous)
        if settings:
            config(harness, settings)
        if not self.reserve(s, 1):
            return {"state": "paused", "accepted": False}
        grant = self.one("SELECT config FROM grants WHERE stream=? AND harness=?", stream, harness)
        if not target and grant and (not settings or settings == json.loads(grant[0])):
            settings = json.loads(grant[0])
        else:
            grant = None
        state = "ready" if target or grant else "needs_configuration"
        self.db.execute(
            "INSERT INTO invites VALUES(?,?,?,?,?,?,?,?,NULL,?)",
            (request_id, stream, key, harness, target, json.dumps(settings or {}), mode, state, requested),
        )
        if state == "needs_configuration":
            self.notice(s, f"Choose or confirm settings for {harness} invitation {request_id}.")
        return dict(self.one("SELECT * FROM invites WHERE id=?", request_id))

    def decide(self, request_id, settings=None, decline=False):
        inv = self.one("SELECT * FROM invites WHERE id=?", request_id)
        check(inv, "Unknown invitation")
        if inv["state"] == "needs_configuration":
            selection = {} if decline else config(inv["harness"], settings or json.loads(inv["config"]))
            self.db.execute(
                "UPDATE invites SET state=?,config=? WHERE id=?",
                ("declined" if decline else "ready", json.dumps(selection), request_id),
            )
            s = self.one("SELECT * FROM streams WHERE id=?", inv["stream"])
            self.notice(
                s, inv["harness"] + " invitation " + request_id + (" declined" if decline else " approved")
            )
        return dict(self.one("SELECT * FROM invites WHERE id=?", request_id))

    def _record(self, stream, mid, key, kind, text, parent, targets, state="queued", audience=None):
        cursor = self.db.execute(
            "INSERT INTO messages(id,stream,sender,kind,body,parent,created,audience) VALUES(?,?,?,?,?,?,?,?)",
            (mid, stream, key, kind, text, parent, time.time(), audience),
        )
        for target in targets:
            self.db.execute("INSERT INTO deliveries VALUES(?,?,?,NULL)", (mid, target, state))
        return {"id": mid, "seq": cursor.lastrowid, "targets": targets, "accepted": True}

    def send(self, stream, key, text, message_id, to=None, reply_to=None, kind="question"):
        s = self.stream(stream, key)
        check(kind in ("question", "reply", "progress", "final", "note"), "Unknown message kind")
        check(
            isinstance(text, str) and text.strip() and len(text) <= 32768,
            "Send 1–32768 characters or reference a project file",
        )
        check(isinstance(message_id, str) and 0 < len(message_id) <= 128, "Use a stable message ID")
        if reply_to:
            parent = self.one(
                """SELECT sender,kind,state FROM messages JOIN deliveries ON id=message
                    WHERE id=? AND stream=? AND target=?""",
                reply_to,
                stream,
                key,
            )
            check(
                parent and parent["kind"] == "question", "Reply must reference a question addressed to you"
            )
            to = [parent["sender"]]
            kind = "reply"
        check(kind != "reply" or reply_to, "Reply needs the original message ID")
        if kind in ("progress", "final"):
            to = [s["origin"]]
        check(
            isinstance(to, list) and to and all(isinstance(t, str) for t in to),
            "Choose recipients or ['*']",
        )
        targets = sorted(set(to))
        audience = json.dumps(targets)
        old = self.one("SELECT * FROM messages WHERE id=?", message_id)
        if old:
            check(
                old["stream"] == stream
                and old["sender"] == key
                and old["body"] == text
                and old["parent"] == reply_to
                and old["kind"] == kind
                and old["audience"] == audience,
                "Message ID conflict",
            )
            return {"id": message_id, "seq": old["seq"], "accepted": True, "duplicate": True}
        if reply_to:
            check(parent["state"] != "answered", "Already answered. Use a new message for follow-up.")
        if targets == ["*"]:
            targets = [
                x["chat"]
                for x in self.rows(
                    "SELECT chat FROM members WHERE stream=? AND chat<>? ORDER BY chat", stream, key
                )
            ]
        check(targets and (key not in targets or kind in ("progress", "final")), "No other recipients")
        for t in targets:
            self.stream(stream, t)
        if not self.reserve(s, len(targets)):
            if not reply_to:
                return {"state": "paused", "accepted": False}
            state = "held"
        else:
            state = "queued"
        if reply_to:
            self.db.execute(
                "UPDATE deliveries SET state='answered',detail=NULL WHERE message=? AND target=?",
                (reply_to, key),
            )
        if key in targets:
            state = "inbox"
        return self._record(stream, message_id, key, kind, text, reply_to, targets, state, audience)

    def read(self, token, stream, after=0, wait=0, reply_to=None, inbox_only=False, signal_only=False):
        check(0 <= wait <= 120 and type(after) is int and after >= 0, "Invalid wait or cursor")
        end = time.monotonic() + wait
        with self.lock:
            key = self.actor(token)["key"]
            self.stream(stream, key)
            slot = (stream, key)
            if wait and not signal_only:
                check(slot not in self.waiters, "This participant already has a pending wait")
                self.waiters[slot] = reply_to
        try:
            while True:
                with self.lock, self.db:
                    s = self.one("SELECT state FROM streams WHERE id=?", stream)
                    if signal_only:
                        ready = self.one(
                            """SELECT 1 FROM deliveries JOIN messages ON message=id
                            WHERE stream=? AND target=? AND state IN ('inbox','queued','held')""",
                            stream,
                            key,
                        )
                        if ready or time.monotonic() >= end or s["state"] != "active":
                            self.stream(stream, key)
                            return {"ready": bool(ready), "state": s["state"]}
                        rows = []
                    else:
                        rows = self.rows(
                            """SELECT m.*,d.state AS delivery FROM messages m
                        LEFT JOIN deliveries d ON m.id=d.message AND d.target=?
                        WHERE m.stream=? AND seq>? AND (? IS NULL OR parent=?)
                        AND (?=0 OR d.state IN ('inbox','queued','held'))
                        ORDER BY seq LIMIT 100""",
                            key,
                            stream,
                            after,
                            reply_to,
                            reply_to,
                            int(inbox_only),
                        )
                    for r in rows:
                        r["targets"] = [
                            x[0]
                            for x in self.db.execute(
                                "SELECT target FROM deliveries WHERE message=?", (r["id"],)
                            )
                        ]
                        self.db.execute(
                            """UPDATE deliveries SET state='accepted',detail=NULL WHERE message=? AND target=?
                            AND state IN ('inbox','queued','held')""",
                            (r["id"], key),
                        )
                    if not signal_only and (rows or time.monotonic() >= end or s["state"] != "active"):
                        self.stream(stream, key)
                        return {
                            "messages": rows,
                            "cursor": rows[-1]["seq"] if rows else after,
                            "state": s["state"],
                        }
                time.sleep(0.15)
        finally:
            if wait and not signal_only:
                with self.lock:
                    self.waiters.pop(slot, None)

    def control(self, stream, key, action):
        self.stream(stream, key)
        check(action in ("finish", "pause"), "Only the user may resume or end an exchange")
        if action == "finish":
            self.db.execute("UPDATE members SET finished=1 WHERE stream=? AND chat=?", (stream, key))
            if self.one("SELECT 1 FROM members WHERE stream=? AND finished=0", stream):
                return {"state": "waiting_for_peers"}
            action = "end"
        return self.change(stream, action)

    def change(self, stream, action, limit=None):
        s = self.one("SELECT * FROM streams WHERE id=?", stream)
        check(s and s["state"] != "ended", "Stream unavailable or ended")
        check(action in ("pause", "resume", "end"), "Unknown action")
        state = {"pause": "paused", "resume": "active", "end": "ended"}[action]
        if action == "resume":
            cap = limit if limit is not None else s["cap"]
            check(
                s["state"] == "paused" and type(cap) is int and 0 < cap <= 100000, "Check pause and limit"
            )
            self.db.execute("UPDATE streams SET used=0,cap=? WHERE id=?", (cap, stream))
        if action == "end":
            self.db.execute(
                """UPDATE invites SET state='cancelled' WHERE stream=? AND state IN
                ('ready','starting','needs_configuration','awaiting_join')""",
                (stream,),
            )
            self.db.execute(
                """UPDATE deliveries SET state='cancelled',detail=NULL WHERE state IN ('queued','held')
                AND message IN (SELECT id FROM messages WHERE stream=?)""",
                (stream,),
            )
        self.db.execute("UPDATE streams SET state=?,exhausted=0 WHERE id=?", (state, stream))
        self.notice(s, "Stream " + state)
        if action == "resume":
            for row in self.rows(
                """SELECT message,target FROM deliveries JOIN messages ON message=id
                    WHERE stream=? AND state='held' ORDER BY seq""",
                stream,
            ):
                s = self.one("SELECT * FROM streams WHERE id=?", stream)
                if not self.reserve(s, 1):
                    break
                self.db.execute(
                    "UPDATE deliveries SET state='queued' WHERE message=? AND target=?",
                    (row["message"], row["target"]),
                )
        return {"state": self.one("SELECT state FROM streams WHERE id=?", stream)[0]}
