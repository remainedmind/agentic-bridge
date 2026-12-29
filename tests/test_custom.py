import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from bridge.cards import discover
from bridge.harness import HarnessError, Session
from bridge.project import Catalog


class CustomTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.enterContext(patch.dict(os.environ, {"AGENTICBRIDGE_CUSTOM_HOME": str(self.root)}, clear=True))
        self.config = self.root / "config.toml"
        self.config.write_text(
            'model = "demo"\nmodel_provider = "example"\n'
            '[model_providers.example]\nbase_url = "http://localhost:8000/v1"\n'
            'wire_api = "responses"\nenv_key = "PRIVATE"\n'
        )

    def test_isolated_launch_and_cards(self):
        session = Session("custom", self.root)
        self.assertEqual(session._custom_command()[1:], ["-c", 'model_provider="example"'])
        self.assertEqual(session.model, "demo")
        self.assertEqual(session.env["CODEX_HOME"], str(self.root))
        result = discover(self.root, harness="custom")
        self.assertEqual(result["potential"][0]["model"], "demo")
        self.assertNotIn("PRIVATE", json.dumps(result))
        self.assertNotIn("localhost", json.dumps(result))

    def test_no_fallback(self):
        self.config.write_text('model = "demo"')
        with self.assertRaises(HarnessError):
            Session("custom", self.root)._custom_command()
        os.environ["CODEX_HOME"] = str(self.root)
        with self.assertRaises(ValueError):
            Catalog()

    def test_launcher_resumes_only_matching_provider(self):
        os.environ.update(AGENTICBRIDGE_CUSTOM_LAUNCHER="/example/run", AGENTICBRIDGE_CUSTOM_PROVIDER="demo")
        db = sqlite3.connect(self.root / "state_5.sqlite")
        self.addCleanup(db.close)
        db.execute("""CREATE TABLE threads AS SELECT 'id' id, ? cwd, 0 archived, 'demo' model_provider,
                      'model-a' model, 'low' reasoning_effort""", (str(self.root),))
        db.commit()
        session = Session("custom", self.root, "id")
        self.assertEqual(session._custom_command(), ["/example/run"])
        self.assertEqual(session.env["AGENTICBRIDGE_MODEL"], "model-a")
        self.assertEqual(session.env["AGENTICBRIDGE_EFFORT"], "low")
        os.environ["AGENTICBRIDGE_CUSTOM_PROVIDER"] = "other"
        with self.assertRaises(HarnessError):
            Session("custom", self.root, "id")._custom_command()
