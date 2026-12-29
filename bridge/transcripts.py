"""Readable local copies of committed stream messages."""

import json
import os
from datetime import datetime
from pathlib import Path
from tempfile import NamedTemporaryFile


class Transcripts:
    def __init__(self, root):
        self.root = root
        self.seq = 0

    def sync(self, db):
        changed = db.execute(
            "SELECT stream, max(seq) FROM messages WHERE seq > ? GROUP BY stream", (self.seq,)
        ).fetchall()
        for stream, _ in changed:
            project, = db.execute("SELECT project FROM streams WHERE id=?", (stream,)).fetchone()
            path = Path(project.partition(":")[2])
            folder = path.parent if path.name == ".git" else path
            directory = self.root / (folder.name or "root")
            directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            if directory.is_symlink() or self.root.is_symlink() or not stream.isalnum():
                raise ValueError("Unsafe transcript path")
            lines = [f"Project  {folder}\nStream   {stream}\n"]
            numbers = {}
            rows = db.execute(
                "SELECT id, created, sender, audience, kind, parent, body FROM messages "
                "WHERE stream=? ORDER BY seq", (stream,)
            )
            for number, (mid, created, sender, audience, kind, parent, body) in enumerate(rows, 1):
                numbers[mid] = number
                stamp = datetime.fromtimestamp(created).astimezone().isoformat(" ", "seconds")
                recipients = ", ".join(json.loads(audience)) if audience else ""
                route = f"{sender} → {recipients}" if recipients else sender
                reply = f" to #{numbers[parent]}" if parent in numbers else ""
                lines.append(f"\n#{number}  {stamp}  {kind}{reply}\n{route}\n\n{body}\n")
            with NamedTemporaryFile(dir=directory, mode="w", encoding="utf-8", delete=False) as tmp:
                tmp.write("".join(lines))
            os.utime(tmp.name, (created, created))
            os.replace(tmp.name, directory / f"{stream}.log")
        if changed:
            self.seq = max(seq for _, seq in changed)
