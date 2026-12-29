import json
import re
import sqlite3
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from bridge import project
from bridge.project import Catalog, belongs, location


class SearchTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.base = self.root / "repository"
        self.base.mkdir()
        self.cat = Catalog()
        self.cat.roots = {k: self.root / k for k in project.HARNESSES}

    def git(self, path):
        subprocess.run(["git", "init", "-q", str(path)], check=True)

    def transcript(self, path, sid, title, body, summary=""):
        name = re.sub(r"[^a-zA-Z0-9]", "-", str(path))
        directory = self.cat.roots["claude"] / "projects" / name
        directory.mkdir(parents=True, exist_ok=True)
        rows = [
            {"sessionId": sid, "cwd": str(path), "type": "user", "message": {"content": "Initial task"}},
            {"type": "custom-title", "customTitle": title},
            {"summary": summary},
            {
                "sessionId": sid,
                "type": "assistant",
                "message": {"content": [{"type": "text", "text": body}]},
            },
        ]
        file = directory / (sid + ".jsonl")
        file.write_text("".join(json.dumps(r) + "\n" for r in rows))
        return file

    def test_title_summary_and_content(self):
        self.git(self.base)
        self.transcript(
            self.base, "first", "Welcome", "Penalty design assumptions exclude fees", "blueprint"
        )
        self.transcript(self.base, "second", "Penalty design", "Another topic")
        proj = location(self.base)["project"]
        hits = self.cat.find(proj, "penalty design assumptions", "claude")
        self.assertEqual(hits["matches"][0]["chat_id"], "first")
        self.assertFalse(hits["needs_choice"])
        self.assertTrue(self.cat.find(proj, "penalty design", "claude")["needs_choice"])
        self.assertEqual(self.cat.find(proj, "blueprint", "claude")["total"], 1)
        self.assertEqual(self.cat.find(proj, harness="claude", chat_id="first")["total"], 1)
        self.assertNotIn("exclude fees", str(hits))

    def test_unrelated_paths_and_nested_git(self):
        self.git(self.base)
        other = self.root / "separate"
        self.git(other)
        nested = self.base / "nested"
        self.git(nested)
        sub = self.base / "sub"
        sub.mkdir()
        link = self.base / "link"
        link.symlink_to(other, target_is_directory=True)
        proj = location(self.base)["project"]
        self.assertTrue(belongs(proj, location(sub)))
        for p in (link, nested, other):
            self.assertFalse(belongs(proj, location(p)))
        self.transcript(sub, "ok", "Title", "searchable")
        outside = self.transcript(other, "bad", "Title", "searchable")
        for path in (nested, link, self.base / "deleted"):
            self.transcript(path, path.name, "Title", "searchable")
        with patch.object(project, "loglines", wraps=project.loglines) as logs:
            result = self.cat.find(proj, "searchable", "claude")
            self.assertFalse(any(c.args[0] == outside for c in logs.call_args_list))
        self.assertEqual([m["chat_id"] for m in result["matches"]], ["ok"])

    def test_linked_checkouts(self):
        # Exercise the Git common-directory contract without creating a checkout.
        a, b = self.base, self.root / "linked"
        b.mkdir()
        common = self.root / "gitdata"
        common.mkdir()

        def fake_git(path, *args):
            if "--git-common-dir" in args:
                return str(common)
            if args[0] == "worktree":
                return f"worktree {a}\0\0worktree {b}\0"
            if args[0] == "branch":
                return path.name
            return str(path)

        self.transcript(b, "there", "title", "test")
        with patch.object(project, "git", side_effect=fake_git):
            proj = location(a)["project"]
            self.assertTrue(belongs(proj, location(b)))
            result = self.cat.find(proj, "test", "claude")
            self.assertEqual(result["matches"][0]["checkout"], str(b))
            self.assertEqual(result["matches"][0]["branch"], "linked")

    def test_non_git_boundary(self):
        sub = self.base / "child"
        sub.mkdir()
        outside = self.root / "repository-copy"
        outside.mkdir()
        proj = location(self.base)["project"]
        self.assertTrue(belongs(proj, location(sub)))
        self.assertFalse(belongs(proj, location(outside)))
        self.git(sub)
        self.assertFalse(belongs(proj, location(sub)))

    def test_index_gaps_and_fallback(self):
        root = self.cat.roots["agy"]
        root.mkdir()
        db = sqlite3.connect(root / "conversation_summaries.db")
        self.addCleanup(db.close)
        db.executescript("""CREATE TABLE conversation_summaries(conversation_id,workspace_uris,title,preview,last_modified_time);
                          CREATE TABLE conversations_fts(conversation_id,user_body,agent_body,archived);""")
        with db:
            db.execute(
                "INSERT INTO conversation_summaries VALUES('id',?,'design','first line',1)",
                (json.dumps([self.base.as_uri()]),),
            )
        proj = location(self.base)["project"]
        self.assertTrue(self.cat.find(proj, "needle", "agy")["gaps"])
        with db:
            db.execute("INSERT INTO conversations_fts VALUES('id','needle','answer',0)")
        result = self.cat.find(proj, "needle", "agy")
        self.assertEqual(result["total"], 1)
        self.assertFalse(result["gaps"])
        self.assertTrue(self.cat.find(proj, "needle", "codex")["gaps"])
