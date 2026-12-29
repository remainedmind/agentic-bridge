"""Local project identity and passive discovery. Never open an agent to search it."""

import json
import os
import re
import sqlite3
import subprocess
from contextlib import closing
from functools import lru_cache
from pathlib import Path
from urllib.parse import unquote, urlparse

HARNESSES = ("codex", "custom", "claude", "agy", "hermes", "freehand")


def git(path, *args):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    return subprocess.run(
        ["git", "-C", str(path), *args], env=env, capture_output=True, text=True, timeout=5, check=False
    ).stdout.strip()


def location(cwd):
    path = Path(cwd).expanduser().resolve(strict=True)
    if not path.is_dir():
        raise ValueError("Missing working directory")
    common = git(path, "rev-parse", "--path-format=absolute", "--git-common-dir")
    if not common:
        if any((p / ".git").exists() for p in (path, *path.parents)):
            raise ValueError("Cannot verify repository")
        return {"project": "dir:" + str(path), "cwd": str(path), "checkout": str(path), "branch": None}
    return {
        "project": "git:" + str(Path(common).resolve(strict=True)),
        "cwd": str(path),
        "checkout": git(path, "rev-parse", "--show-toplevel"),
        "branch": git(path, "branch", "--show-current") or git(path, "rev-parse", "--short", "HEAD"),
    }


def belongs(project, info):
    if project.startswith("git:"):
        return info["project"] == project
    return info["project"].startswith("dir:") and Path(info["cwd"]).is_relative_to(project[4:])


def database(file):
    db = sqlite3.connect(file.resolve().as_uri() + "?mode=ro", uri=True, timeout=2)
    db.row_factory = sqlite3.Row
    return closing(db)


def messages(text):
    if isinstance(text, list):
        return " ".join(
            x.get("text", "")
            for x in text
            if isinstance(x, dict) and x.get("type") in ("text", "input_text", "output_text")
        )
    return text if isinstance(text, str) else ""


def loglines(file):
    with file.open() as f:
        for line in f:
            try:
                yield json.loads(line)
            except ValueError:
                continue


def words(s):
    return set(re.findall(r"[^\W_]+", s.casefold())) - {
        "a",
        "an",
        "and",
        "of",
        "for",
        "from",
        "in",
        "we",
        "the",
        "to",
        "chat",
        "where",
        "about",
    }


def freehand_info(directory):
    if not re.fullmatch(r"[0-9]{8}-[0-9]{6}-[a-f0-9]{6}", directory.name) or directory.is_symlink():
        raise ValueError("Invalid FreeHand session directory")
    info = json.loads((directory / "session.json").read_text())
    config = json.loads((directory / "config.json").read_text())
    if (
        not isinstance(info, dict)
        or not isinstance(config, dict)
        or info.get("id") != directory.name
        or not isinstance(info.get("cwd"), str)
        or config.get("workdir") != info["cwd"]
    ):
        raise ValueError("FreeHand session identity or working directory mismatch")
    return info, config


def freehand_identity():
    directory = Path(os.environ["FREEHAND_SESSION"])
    if directory.parent.resolve() != (Catalog().roots["freehand"] / "sessions").resolve():
        raise ValueError("Unknown FreeHand home")
    info, _ = freehand_info(directory)
    return dict(harness="freehand", chat_id=info["id"], cwd=info["cwd"])


class Catalog:
    def __init__(self):
        home = Path.home()
        self.roots = {
            h: Path(os.environ.get(k, home / d)).expanduser().resolve()
            for h, k, d in (
                ("claude", "CLAUDE_CONFIG_DIR", ".claude"),
                ("codex", "CODEX_HOME", ".codex"),
                ("custom", "AGENTICBRIDGE_CUSTOM_HOME", ".codex-custom"),
                ("freehand", "FREEHAND_HOME", ".freehand"),
                ("hermes", "HERMES_HOME", ".hermes"),
                ("agy", "AGY_HOME", ".gemini/antigravity-cli"),
            )
        }

        if os.getenv("AGENTICBRIDGE_HARNESS") == "custom":
            self.roots["codex"] = home / ".codex"
        if self.roots["custom"] == self.roots["codex"]:
            raise ValueError("Custom and standard Codex require separate homes")

    def _custom(self, candidate, add, gaps, exact):
        self._codex(candidate, add, gaps, exact, "custom")

    def find(self, project, query="", harness=None, chat_id=None, limit=20):
        if harness and harness not in HARNESSES:
            raise ValueError("Unknown harness")
        hits, gaps = [], set()
        terms = words(query)
        project_path = Path(project[4:])

        @lru_cache(maxsize=512)
        def eligible(cwd):
            if not cwd or not Path(cwd).is_absolute():
                return None
            try:
                path = Path(cwd).resolve(strict=True)
                if project.startswith("dir:") and not path.is_relative_to(project_path):
                    return None
                info = location(path)
                return info if belongs(project, info) else None
            except (OSError, ValueError):
                return None

        for name in [harness] if harness else HARNESSES:

            def candidate(sid, cwd):
                return (not chat_id or sid == chat_id) and eligible(cwd)

            def add(sid, cwd, title, preview, body, name=name, model=None):
                info = candidate(sid, cwd)
                if not info:
                    return
                title, preview = title or "", preview or ""
                top = terms & words(title)
                more = terms & words(preview)
                found = top | more
                if terms and found != terms:
                    try:
                        for line in body():
                            found.update(terms & words(line))
                            if found == terms:
                                break
                    except (OSError, sqlite3.Error, ValueError, TypeError):
                        gaps.add(name + ": some messages unavailable")
                if terms and not found:
                    return
                hits.append(
                    dict(
                        harness=name,
                        chat_id=sid,
                        title=(title or preview)[:160],
                        matched=sorted(found),
                        score=10 * len(found) + 2 * len(top) + len(more),
                        **info,
                    )
                )
                if chat_id and isinstance(model, str) and re.fullmatch(r"[\w.-]{1,128}", model):
                    hits[-1]["model"] = model

            try:
                if name == "claude":
                    roots = [str(project_path)]
                    if project.startswith("git:"):
                        listing = git(project_path, "worktree", "list", "--porcelain", "-z")
                        roots = [line[9:] for line in listing.split("\0") if line.startswith("worktree ")]
                        if not roots:
                            raise ValueError("Cannot list worktrees")
                    self._claude(candidate, add, gaps, chat_id, roots)
                else:
                    getattr(self, "_" + name)(candidate, add, gaps, chat_id)
            except (sqlite3.Error, OSError, ValueError, TypeError, KeyError) as e:
                gaps.add(f"{name}: history unavailable ({type(e).__name__})")
        hits.sort(key=lambda hit: -hit["score"])
        return {
            "matches": hits[:limit],
            "total": len(hits),
            "gaps": sorted(gaps),
            "needs_choice": len(hits) > 1
            and (not terms or len(hits[0]["matched"]) == len(hits[1]["matched"])),
        }

    def _codex(self, candidate, add, gaps, exact, harness="codex"):
        root = self.roots[harness]
        with database(root / "state_5.sqlite") as db:
            for sid, cwd, path, mode in db.execute(
                "SELECT id,cwd,rollout_path,history_mode FROM threads WHERE archived=0 ORDER BY updated_at DESC"
            ):
                if not candidate(sid, cwd):
                    continue
                title, preview = db.execute(
                    "SELECT coalesce(name,title),preview FROM threads WHERE id=?", (sid,)
                ).fetchone()

                def body(mode=mode, sid=sid, path=path):
                    if mode == "paginated":
                        with database(root / "thread_history_1.sqlite") as history:
                            for (raw,) in history.execute(
                                "SELECT item_json FROM thread_items WHERE thread_id=? AND item_type IN ('userMessage','agentMessage')",
                                (sid,),
                            ):
                                item = json.loads(raw)
                                yield item.get("text") or messages(item.get("content"))
                    else:
                        file = Path(path).resolve(strict=True)
                        if not file.is_relative_to(root.resolve()):
                            raise ValueError("Unknown log path")
                        for row in loglines(file):
                            item = row.get("payload", {})
                            if item.get("type") == "message" and item.get("role") in ("user", "assistant"):
                                yield messages(item.get("content"))

                add(sid, cwd, title, preview, body)

    def _freehand(self, candidate, add, gaps, exact):
        root = self.roots["freehand"] / "sessions"
        if exact and Path(exact).name != exact:
            return
        for directory in [root / exact] if exact else sorted(root.glob("*"), reverse=True):
            if not directory.is_dir():
                continue
            try:
                info, _ = freehand_info(directory)
                if not candidate(directory.name, info["cwd"]):
                    continue

                def body(directory=directory):
                    task = directory / "task.md"
                    if task.is_file():
                        yield task.read_text().rsplit("</context>", 1)[-1].strip()
                    for row in loglines(directory / "log/journal.jsonl"):
                        if isinstance(row, dict) and row.get("kind") in ("user", "assistant"):
                            yield messages(row.get("text"))

                title = messages(info.get("title"))
                preview = ""
                if not exact and (
                    (directory / "task.md").is_file() or (directory / "log/journal.jsonl").is_file()
                ):
                    preview = next(body(), "").split("\n", 1)[0]
                add(directory.name, info["cwd"], title, preview, body)
            except (OSError, ValueError, TypeError):
                gaps.add("freehand: some sessions unavailable")

    def _hermes(self, candidate, add, gaps, exact):
        with database(self.roots["hermes"] / "state.db") as db:
            for sid, cwd in db.execute(
                "SELECT id,cwd FROM sessions WHERE archived=0 AND parent_session_id IS NULL ORDER BY started_at DESC"
            ):
                if not candidate(sid, cwd):
                    continue
                title = db.execute("SELECT title FROM sessions WHERE id=?", (sid,)).fetchone()[0]

                def body(sid=sid):
                    for row in db.execute(
                        "SELECT content FROM messages WHERE session_id=? AND role IN ('user','assistant')",
                        (sid,),
                    ):
                        yield row[0] or ""

                add(sid, cwd, title, "", body)

    def _agy(self, candidate, add, gaps, exact):
        with database(self.roots["agy"] / "conversation_summaries.db") as db:
            for sid, raw in db.execute(
                "SELECT conversation_id,workspace_uris FROM conversation_summaries ORDER BY last_modified_time DESC"
            ):
                uris = json.loads(raw or "[]")
                if len(uris) != 1:
                    continue
                uri = urlparse(uris[0])
                cwd = unquote(uri.path)
                if uri.scheme != "file" or uri.netloc or not candidate(sid, cwd):
                    continue
                title, preview = db.execute(
                    "SELECT title,preview FROM conversation_summaries WHERE conversation_id=?", (sid,)
                ).fetchone()

                def body(sid=sid):
                    rows = db.execute(
                        "SELECT user_body,agent_body FROM conversations_fts WHERE conversation_id=? AND archived=0",
                        (sid,),
                    )
                    seen = False
                    for a, b in rows:
                        seen = True
                        yield (a or "") + " " + (b or "")
                    if not seen:
                        gaps.add("agy: some conversations have no search index")

                add(sid, cwd, title, preview, body)

    def _claude(self, candidate, add, gaps, exact, roots):
        projects = self.roots["claude"] / "projects"
        if not projects.is_dir():
            raise FileNotFoundError
        prefixes = tuple(re.sub(r"[^a-zA-Z0-9]", "-", p)[:200] for p in roots)
        for file in projects.glob("*/*.jsonl"):
            if not file.parent.name.startswith(prefixes):
                continue
            if file.is_symlink() or file.parent.is_symlink() or (exact and exact != file.stem):
                continue
            sid = file.stem
            # The first session record supplies the cwd. Do not rank or return
            # content until that directory and the log identity both match.
            rows = loglines(file)
            first = next((r for r in rows if r.get("cwd") and r.get("sessionId")), None)
            rows.close()
            if not first or first["sessionId"] != sid or not candidate(sid, first["cwd"]):
                continue
            title, preview = "", ""
            model = None
            for row in loglines(file):
                if row.get("sessionId", sid) != sid:
                    continue
                title = row.get("customTitle") or row.get("aiTitle") or title
                if exact and row.get("type") == "assistant" and not row.get("isSidechain"):
                    value = row.get("message", {}).get("model")
                    if value and value != "<synthetic>":
                        model = value
                preview = row.get("summary") or preview
                if not preview and row.get("type") == "user":
                    preview = messages(row.get("message", {}).get("content"))[:240]

            def body(file=file, sid=sid):
                for row in loglines(file):
                    if row.get("type") in ("assistant", "user") and row.get("sessionId") == sid:
                        yield messages(row.get("message", {}).get("content"))

            add(sid, first["cwd"], title, preview, body, model=model)
