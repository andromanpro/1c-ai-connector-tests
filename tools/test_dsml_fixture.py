"""The mock database must reply even when the evidence disk is busy."""
import http.client
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

import dsml_fixture as fixture


class TestEventPersistence(unittest.TestCase):
    def test_slow_evidence_write_does_not_hold_response(self):
        persist = Path.write_text
        waiting = threading.Event()
        release = threading.Event()

        def slow_write(path, *args, **kwargs):
            if path.name == "dsml-fixture-events.json.tmp" and not release.is_set():
                waiting.set()
                release.wait(8)
            return persist(path, *args, **kwargs)

        with tempfile.TemporaryDirectory() as root, patch.object(Path, "write_text", slow_write):
            with fixture.local_reproduction_fixture(root) as events:
                try:
                    body = json.dumps({"method": "initialize", "id": 1, "jsonrpc": "2.0"})
                    conn = http.client.HTTPConnection("127.0.0.1", fixture.PORT, timeout=3)
                    try:
                        conn.request("POST", "/unavailable/speed", body)
                        response = conn.getresponse()
                        response.read()
                        self.assertEqual(response.status, 401)
                    except TimeoutError:
                        self.assertTrue(waiting.is_set())
                        self.fail("response blocked by synchronous evidence write")
                    finally:
                        conn.close()
                finally:
                    release.set()
            saved = json.loads((Path(root) / "dsml-fixture-events.json").read_bytes())
            self.assertEqual(saved, events)
            self.assertEqual(len(saved), 1)
            fixture.require_clean_dsml_events(saved)

    def test_context_failure_still_persists_rejected_call(self):
        with tempfile.TemporaryDirectory() as root:
            with self.assertRaisesRegex(RuntimeError, "test aborted"):
                with fixture.local_reproduction_fixture(root):
                    conn = http.client.HTTPConnection("127.0.0.1", fixture.PORT, timeout=3)
                    try:
                        conn.request("POST", "/unavailable/negative", "{}")
                        response = conn.getresponse()
                        response.read()
                        self.assertEqual(response.status, 500)
                    finally:
                        conn.close()
                    raise RuntimeError("test aborted")
            saved = json.loads((Path(root) / "dsml-fixture-events.json").read_bytes())
            self.assertEqual(len(saved), 1)
            with self.assertRaises(AssertionError):
                fixture.require_clean_dsml_events(saved)
