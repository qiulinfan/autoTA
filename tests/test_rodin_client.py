"""Offline transport and receipt tests. No real provider credentials or requests."""

import contextlib
import hashlib
import io
import json
import struct
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import rodin_client as client


TASK = "11111111-1111-4111-8111-111111111111"
A = "22222222-2222-4222-8222-222222222222"
B = "33333333-3333-4333-8333-333333333333"
TOKEN = "private-subscription"
KEY = "mock-personal-token"
SIGNED = "https://assets.example/source?signature=private"
GLB = struct.pack("<4sIIII", b"glTF", 2, 24, 4, 0x4E4F534A) + b"{}  "
BALANCE = {"balance": 2, "usage": [{"private": KEY}]}
SUBMITTED = {"uuid": TASK, "jobs": {"subscription_key": TOKEN, "uuids": [A, B]},
             "consumed": 0.5}
DONE = {"jobs": [{"uuid": A, "status": "Done"}, {"uuid": B, "status": "Done"}]}
FILES = {"list": [{"name": "preview.webp"}, {"name": "../mesh.GLB", "url": SIGNED}]}


class Response(io.BytesIO):
    def __init__(self, status, data=b""):
        super().__init__(data if isinstance(data, bytes) else json.dumps(data).encode())
        self.status = status

    def getheader(self, name, default):
        return "17" if name == "Retry-After" else default


class RodinTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.image = self.root / "private-name.png"
        self.image.write_bytes(b"\x89PNG\r\n\x1a\nmock")
        self.key_file = self.root / "key"
        self.calls = []
        self.responses = []
        self.sleep = self.enterContext(patch.object(client.time, "sleep"))
        connect = self.enterContext(patch.object(client.http.client, "HTTPSConnection"))
        connect.side_effect = self.connection

    def connection(self, host, timeout):
        class Connection:
            def request(inner, method, path, body=None, headers=None):
                self.calls.append((host, method, path, body, headers or {}))

            def getresponse(inner):
                response = self.responses.pop(0)
                if isinstance(response, Exception):
                    raise response
                return response

            def close(inner):
                pass

        return Connection()

    def invoke(self, *argv):
        log = io.StringIO()
        with contextlib.redirect_stderr(log), contextlib.redirect_stdout(log):
            code = client.main(argv)
        self.log = log.getvalue()
        return code

    def run_job(self, folder, key=None, mode="trial", budget="0.5", ack=True):
        args = []
        if key is not None:
            self.key_file.write_text(key)
            args = ["--key-file", str(self.key_file)]
        args += ["generate", "--image", str(self.image), "--output", str(folder),
                 "--confirm-upload", mode, "--max-credits", budget]
        if ack:
            args.append("--acknowledge-billable")
        return self.invoke(*args)

    def assert_private(self, folder):
        saved = self.log + "".join(p.read_text() for p in folder.glob("*.json"))
        for secret in (KEY, TOKEN, "vibecoding", "signature=private", self.image.name):
            self.assertNotIn(secret, saved)

    def test_explicit_selection_and_authorization_before_any_network(self):
        with self.assertRaises(SystemExit):
            self.invoke()
        for options in (dict(key=KEY), dict(mode="personal"), dict(ack=False),
                        dict(budget="0.49"), dict(budget="nan"), dict(key="two tokens")):
            self.assertEqual(1, self.run_job(self.root / "run", **options))
        self.assertFalse(self.calls)

    def test_balance_does_not_expose_history_or_submit(self):
        self.responses = [Response(200, BALANCE)]
        self.assertEqual(0, self.invoke("balance"))
        self.assertEqual([("GET", "/api/v2/check_balance")], [c[1:3] for c in self.calls])
        self.assertNotIn(KEY, self.log)

    def test_modes_success_and_partial_status(self):
        for i, key in enumerate([None, " \n", "vibecoding", "  " + KEY + "\n"]):
            with self.subTest(key=i):
                folder = self.root / str(i)
                mode = "personal" if i == 3 else "trial"
                self.calls.clear()
                self.responses = [
                    Response(200, BALANCE), Response(201, SUBMITTED), Response(429),
                    Response(201, {"jobs": DONE["jobs"][:1]}),
                    Response(201, {"jobs": [{"uuid": A, "status": "Generating"},
                                            {"uuid": B, "status": "Waiting"}]}),
                    Response(201, DONE), Response(201, FILES), Response(200, GLB),
                    Response(200, BALANCE),
                ]
                self.assertEqual(0, self.run_job(folder, key, mode), self.log)
                self.assertFalse(self.responses)
                self.assertEqual([5, 17, 30, 30], [c.args[0] for c in self.sleep.call_args_list])
                self.sleep.reset_mock()
                for host, method, path, body, headers in self.calls:
                    if host == "assets.example":
                        self.assertEqual(("GET", "/source?signature=private", None, {}),
                                         (method, path, body, headers))
                        continue
                    self.assertEqual("api.hyper3d.com", host)
                    self.assertEqual("Bearer " + (KEY if i == 3 else "vibecoding"),
                                     headers["Authorization"])
                    if path.endswith("/rodin"):
                        self.assertIn(b'name="images"', body)
                        self.assertIn(self.image.read_bytes(), body)
                        self.assertIn(b"Gen-2.5-Low", body)
                        self.assertNotIn(self.image.name.encode(), body)
                        self.assertNotIn(KEY.encode(), body)
                    elif path.endswith("/status"):
                        self.assertEqual({"subscription_key": TOKEN}, json.loads(body))
                    elif path.endswith("/download"):
                        self.assertEqual({"task_uuid": TASK}, json.loads(body))
                receipt = json.loads((folder / "generation-receipt.json").read_text())
                self.assertEqual("prototype", receipt["validation_status"])
                self.assertEqual(mode, receipt["mode"])
                self.assertEqual(hashlib.sha256(GLB).hexdigest(), receipt["downloaded"][0]["sha256"])
                self.assertEqual(GLB, (folder / "source.glb").read_bytes())
                self.assert_private(folder)

    def test_no_fallback_no_replay_and_no_secret_errors(self):
        for i, failure in enumerate([Response(201, {**SUBMITTED, "error": KEY}), Response(401),
                                     Response(302), Response(429), TimeoutError(KEY + SIGNED)]):
            folder = self.root / str(i)
            self.calls.clear()
            self.responses = [Response(200, BALANCE), failure]
            key, mode = (None, "trial") if i % 2 == 0 else (KEY, "personal")
            self.assertEqual(1, self.run_job(folder, key, mode))
            self.assertEqual(mode == "trial", "--key-file" in self.log)
            self.assert_private(folder)
            self.assertTrue((folder / "submission-attempt.json").exists())
            self.assertEqual(1, self.run_job(folder, key, mode))
            self.assertEqual(2, len(self.calls))
            self.assertEqual({"Bearer " + (key or "vibecoding")},
                             {c[4]["Authorization"] for c in self.calls})

    def test_fail_closed_before_artifact(self):
        cases = [
            [Response(200, {"balance": 0})],
            [Response(200, BALANCE), Response(201, {"uuid": TASK})],
        ]
        for status in ({"error": KEY, **DONE}, {"jobs": []},
                       {"jobs": [{"uuid": B, "status": "Failed"}]},
                       {"jobs": [{"uuid": B, "status": "unknown"}]},
                       {"jobs": DONE["jobs"][:1] * 2}):
            cases.append([Response(200, BALANCE), Response(201, SUBMITTED), Response(201, status)])
        for manifest in ({"error": KEY, **FILES}, {"list": []},
                         {"list": [{"name": "x.glb", "url": "http://example/x"}]}):
            cases.append([Response(200, BALANCE), Response(201, SUBMITTED), Response(201, DONE),
                          Response(201, manifest)])
        for artifact in (Response(302), Response(200, GLB[:-1]), Response(200, b"<html>")):
            cases.append([Response(200, BALANCE), Response(201, SUBMITTED), Response(201, DONE),
                          Response(201, FILES), artifact])
        for i, case in enumerate(cases):
            folder = self.root / str(i)
            self.responses = case
            self.assertEqual(1, self.run_job(folder))
            self.assertFalse(self.responses)
            self.assertFalse((folder / "source.glb").exists())
            self.assertFalse((folder / "generation-receipt.json").exists())
            self.assert_private(folder)

    def test_key_file_is_read_once_and_after_balance_is_optional(self):
        folder = self.root / "run"
        self.responses = [
            Response(200, BALANCE), Response(201, SUBMITTED), Response(201, DONE),
            Response(201, FILES), Response(200, GLB), Response(401),
        ]
        self.sleep.side_effect = lambda delay: self.key_file.write_text(" ")
        self.assertEqual(0, self.run_job(folder, KEY, "personal"))
        for host, _, _, _, headers in self.calls:
            if host == "api.hyper3d.com":
                self.assertEqual("Bearer " + KEY, headers["Authorization"])
        receipt = json.loads((folder / "generation-receipt.json").read_text())
        self.assertIsNone(receipt["balance_after"])
        self.assertEqual(0.5, receipt["consumed"])
        self.assert_private(folder)

    def test_never_send_a_key_in_image_or_signed_url(self):
        self.responses = [
            Response(200, BALANCE), Response(201, SUBMITTED), Response(201, DONE),
            Response(201, {"list": [{"name": "asset.glb", "url": SIGNED + KEY}]}),
        ]
        self.assertEqual(1, self.run_job(self.root / "run", KEY, "personal"))
        self.assertEqual(4, len(self.calls))
        self.image.write_bytes(self.image.read_bytes() + KEY.encode())
        self.assertEqual(1, self.run_job(self.root / "other", KEY, "personal"))
        self.assertEqual(4, len(self.calls))

    def test_deadline_does_not_resubmit(self):
        self.responses = [Response(200, BALANCE), Response(201, SUBMITTED)]
        with patch.object(client.time, "monotonic", side_effect=[0, 1199]):
            self.assertEqual(1, self.run_job(self.root / "run"))
        self.assertEqual(2, len(self.calls))
        self.assertIn("timed out", self.log)
