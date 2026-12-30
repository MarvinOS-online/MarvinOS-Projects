"""Contract tests for the proposed /actions API.

Runs against the fake by default. To run against a real File API set
MARVINOS_PROJECTS_LIVE=1 and MARVINOS_PROJECTS_LIVE_PROJECT=<id of a scratch project>.
"""

import os
import time
import unittest
import uuid

from helpers import Base
from marvinos_projects import catalog
from marvinos_projects.errors import BackendError
from marvinos_projects.httpunix import FileAPI

FIELDS = ("id", "title", "input_schema", "output_schema", "available", "reason", "uses_gpu", "gpu_group",
          "uses_network", "timeout_seconds")


class Contract:
    def fails(self, status, fn, *a, **kw):
        with self.assertRaises(BackendError) as cm:
            fn(*a, **kw)
        self.assertEqual(cm.exception.status, status, cm.exception.detail)

    def submit(self, action="files.search", params=None, **kw):
        body = {"project_id": self.pid, "params": params or {"query": "contract", "mode": "filesystem"},
                "idempotency_key": f"contract-{uuid.uuid4().hex}", **kw}
        return body, self.api.call("POST", f"/actions/{action}/jobs", body)

    def finish(self, jid):
        end = time.time() + 120
        while time.time() < end:
            j = self.api.get(f"/actions/jobs/{jid}", wait_seconds=5, timeout=30)
            if j["status"] in ("succeeded", "failed", "cancelled", "interrupted"):
                return j
        self.fail("job did not finish")

    def test_capabilities(self):
        caps = self.api.get("/projects/capabilities")
        self.assertEqual(caps["contract_version"], 1)
        self.assertIn("actions", caps["features"])

    def test_registry(self):
        acts = self.api.get("/actions")["actions"]
        self.assertTrue(acts)
        for a in acts:
            for f in FIELDS:
                self.assertIn(f, a, a.get("id"))
            self.assertNotIn("$ref", str(a["input_schema"]))
            self.assertFalse(any(w in a["id"] for w in ("shell", "exec", "delete", "trash", "ops.")))
            if not a["available"]:
                self.assertTrue(a["reason"])
        self.assertTrue({a["id"] for a in acts} & catalog.ALLOWED)

    def test_job_lifecycle_and_idempotency(self):
        body, r = self.submit()
        self.assertIn(r.status, (200, 202))
        jid = r.json()["job_id"]
        j = self.finish(jid)
        self.assertEqual(j["status"], "succeeded", j.get("error"))
        self.assertIsInstance(j["result"]["output"]["files"], list)
        again = self.api.call("POST", "/actions/files.search/jobs", body)
        self.assertEqual((again.status, again.json()["job_id"]), (200, jid))
        self.fails(409, self.api.post, "/actions/files.search/jobs", {**body, "params": {"query": "other"}})
        self.assertEqual(self.api.get("/actions/jobs", idempotency_key=body["idempotency_key"])["jobs"][0]["job_id"], jid)
        self.assertEqual(self.api.get("/actions/jobs", idempotency_key="never-used-" + uuid.uuid4().hex)["jobs"], [])
        self.fails(409, self.api.post, f"/actions/jobs/{jid}/cancel", {})
        ev = self.api.get("/actions/events", after=0)
        self.assertIn("next", ev)

    def test_rejections(self):
        self.fails(404, self.submit, "no.such")
        self.fails(404, self.submit, project_id="p_0000000000000000")
        self.fails(400, self.submit, bogus=1)
        self.fails(400, self.submit, params={"nope": 1})
        self.fails(400, self.submit, idempotency_key="")
        self.fails(403, self.submit, "files.read", {"file": "/etc/hostname"})
        self.fails(404, self.api.get, "/actions/jobs/does-not-exist")


class FakeContract(Contract, Base):
    def setUp(self):
        super().setUp()
        self.api = FileAPI(self.cfg.file_api_socket, self.cfg.token_file)
        self.pid = self.project().id

    def test_cancel_and_busy(self):
        self.fake.hold("image.generate")
        _, r = self.submit("image.generate", {"prompt": "x"})
        jid = r.json()["job_id"]
        self.assertEqual(self.api.post(f"/actions/jobs/{jid}/cancel")["status"], "cancelled")
        self.fake.gpu_owner = "chat"
        self.fails(429, self.submit, "image.generate", {"prompt": "x"}, on_busy="reject")


@unittest.skipUnless(os.environ.get("MARVINOS_PROJECTS_LIVE") == "1"
                     and os.environ.get("MARVINOS_PROJECTS_LIVE_PROJECT"), "live contract test is opt-in")
class LiveContract(Contract, unittest.TestCase):
    def setUp(self):
        self.api = FileAPI("/run/marvinos/file-api.sock", "/etc/marvinos/local-api.token")
        self.pid = os.environ["MARVINOS_PROJECTS_LIVE_PROJECT"]
        try:
            self.api.get("/actions")
        except BackendError as exc:
            self.skipTest(f"/actions is not available: {exc.detail}")
