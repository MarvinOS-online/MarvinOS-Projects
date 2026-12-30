import json
import os
import time

from test_workflows import IMG, LLM, NOTE, REV, WF, st, wf
from marvinos_projects import drafts, triggers

GOOD = {"name": "Poster", "inputs": {"topic": {"type": "string"}},
        "steps": [st("w", "llm.generate", prompt="About ${inputs.topic}"),
                  st("s", "note", title="T", text="${steps.w.text}")]}
BAD = {"name": "Poster", "steps": [st("w", "llm.generate", prompt="x"),
                                   st("s", "note", title="T", text="${steps.nope.text}")]}


class DraftTests(WF):
    def draft(self, *replies, deep=False):
        self.fake.chat_replies += [r if isinstance(r, str) else json.dumps(r) for r in replies]
        d = self.app.drafts.start(self.p.id, "make a poster", deep)
        self.until(lambda: self.app.drafts.get(d["id"])["state"] != "drafting")
        self.until(lambda: not self.app.drafts.busy())
        return self.app.drafts.get(d["id"])

    def test_needs_approval(self):
        d = self.draft(GOOD)
        self.assertEqual((d["state"], d["errors"], d["attempts"]), ("ready", [], 1))
        self.assertEqual(self.app.workflows.list(self.p.id)["workflows"], [])
        self.assertEqual(self.rn.list()["runs"], [])
        e = self.app.drafts.approve(d["id"])
        self.assertTrue(e["approved"])
        self.assertEqual(self.rn.list()["runs"], [])
        self.err(404, self.app.drafts.get, d["id"])

    def test_repairs(self):
        d = self.draft("sorry, no idea", BAD, GOOD)
        self.assertEqual((d["attempts"], d["errors"]), (3, []))
        last = self.fake.called("/llm/chat")[-1][2]["messages"][-1]["content"]
        self.assertIn("no earlier step 'nope'", last)

    def test_repair_is_bounded(self):
        d = self.draft(BAD, BAD, BAD, GOOD)
        self.assertEqual(d["attempts"], drafts.REPAIRS + 1)
        self.assertTrue(d["errors"])
        self.err(400, self.app.drafts.approve, d["id"])
        fixed = dict(d["workflow"], steps=[NOTE])
        self.assertTrue(self.app.drafts.approve(d["id"], fixed)["approved"])

    def test_garbage(self):
        d = self.draft("no", "{", '{"steps": 5}')
        self.assertEqual(d["state"], "failed")
        self.err(409, self.app.drafts.approve, d["id"])

    def test_forbidden_actions_and_triggers(self):
        evil = {"name": "x", "triggers": [{"kind": "schedule"}],
                "steps": [st("a", "shell.run", cmd="rm -rf /"), dict(NOTE, id="n", output_subfolder="../x")]}
        d = self.draft(evil, evil, evil)
        self.assertTrue(d["errors"])
        self.assertNotIn("triggers", d["workflow"])
        self.assertNotIn("output_subfolder", d["workflow"]["steps"][1])
        self.err(400, self.app.drafts.approve, d["id"])

    def test_web_policy(self):
        self.store.update(self.p.id, settings={"web_policy": "never"})
        w = {"name": "x", "steps": [st("a", "web.research", query="q")]}
        d = self.draft(w, w, w)
        self.assertNotIn("web.research", self.fake.called("/llm/chat")[0][2]["messages"][0]["content"])
        self.assertTrue(d["errors"])

    def test_normalize(self):
        acts = drafts.offered(self.app.executor.registry(), "ask")
        out = drafts.normalize({"name": "My Flow!", "inputs": [{"name": "The Topic", "type": "str"}],
                                "steps": [{"id": "Step One", "action": "web.research",
                                           "params": {"q": "{{inputs.topic}}",
                                                      "max_pages": "50"}},
                                          {"id": "Step One", "action": "note",
                                           "params": {"name": "n", "content": "${steps.x.output.text}"}}]}, acts)
        self.assertEqual(out["id"], "my-flow")
        self.assertEqual(out["steps"][0]["params"], {"query": "${inputs.topic}", "max_pages": 8})
        self.assertEqual(out["steps"][1]["id"], "step_one_2")
        self.assertEqual(out["steps"][1]["params"]["text"], "${steps.x.text}")

    def test_deep_thinking_only_on_request(self):
        self.draft(GOOD)
        self.assertFalse(self.fake.called("/chat/sessions"))
        d = self.draft(GOOD, deep=True)
        self.assertEqual(d["state"], "ready")
        self.assertTrue(any(c[1].endswith("/deep-thinking") for c in self.fake.calls))

    def test_busy_discard_and_restart(self):
        self.fake.fail("llm.generate", 429)
        self.assertEqual(self.draft(GOOD)["state"], "ready")
        gate = self.fake.hold("llm.generate")
        d = self.app.drafts.start(self.p.id, "x")
        self.assertTrue(self.app.busy())
        self.err(429, self.app.drafts.start, self.p.id, "y")
        self.app.drafts.discard(d["id"])
        gate.set()
        self.until(lambda: not self.app.drafts.busy())
        self.err(404, self.app.drafts.get, d["id"])
        row = dict(d, created=time.time())
        self.app.db.x("INSERT INTO drafts VALUES(?,?,?,?)", d["id"], self.p.id, row["created"], json.dumps(row))
        self.restart()
        self.assertEqual(self.app.drafts.get(d["id"])["state"], "failed")


class TriggerTests(WF):
    def setUp(self):
        super().setUp()
        self.t = 1_800_000_000.0
        self.setup_clock()
        self.save(wf(NOTE))

    def setup_clock(self):
        self.tr = self.app.triggers
        self.tr.clock = lambda: self.t
        self.tr.settle = 0

    def make(self, **kw):
        b = {"workflow_id": "t", "kind": "schedule", "schedule": {"every_minutes": 60}, "enabled": True, **kw}
        if b["kind"] == "folder":
            b.pop("schedule")
        return self.tr.create(self.p.id, b)["id"]

    def tick(self, secs=0):
        self.t += secs
        self.tr.tick()
        return self.rn.list()["runs"]

    def settle(self):
        for r in self.rn.list()["runs"]:
            self.wait(r["id"])

    def test_off_by_default(self):
        tid = self.tr.create(self.p.id, {"workflow_id": "t", "kind": "schedule",
                                         "schedule": {"every_minutes": 60}})["id"]
        self.assertFalse(self.tr.get(tid)["enabled"])
        self.assertFalse(self.app.busy())
        self.assertEqual(self.tick(7200), [])
        self.tr.update(tid, {"enabled": True})
        self.assertTrue(self.app.busy())
        self.assertTrue(os.path.exists(os.path.join(self.cfg.state_dir, "pending")))
        self.assertEqual(self.tick(60), [])
        runs = self.tick(3600)
        self.assertEqual(runs[0]["origin"], "trigger")
        self.assertEqual(runs[0]["trigger_id"], tid)
        self.tr.delete(tid)
        self.settle()
        self.until(lambda: not os.path.exists(os.path.join(self.cfg.state_dir, "pending")))

    def test_validation(self):
        base = {"workflow_id": "t", "kind": "schedule", "schedule": {"every_minutes": 60}}
        for bad in ({"schedule": {"every_minutes": 1}}, {"schedule": {"daily_at": "25:00"}},
                    {"schedule": {"daily_at": "08:00", "days": [9]}}, {"schedule": {}}, {"kind": "cron"},
                    {"max_per_day": 1000}, {"min_interval": 0}, {"consent": True}, {"inputs": {"x": 1}},
                    {"folder": "Notes"}):
            self.err(400, self.tr.create, self.p.id, {**base, **bad})
        f = {"workflow_id": "t", "kind": "folder"}
        self.err(403, self.tr.create, self.p.id, {**f, "folder": "../x"})
        self.err(403, self.tr.create, self.p.id, {**f, "folder": ".marvinos-project"})
        self.err(400, self.tr.create, self.p.id, {**f, "folder": "Workflows"})
        self.err(400, self.tr.create, self.p.id, {**f, "folder": "Subprojects"})

    def test_daily(self):
        s = triggers.check_schedule({"daily_at": "08:30", "days": [0]})
        lt = time.localtime(triggers.next_time(s, self.t))
        self.assertEqual((lt.tm_wday, lt.tm_hour, lt.tm_min), (0, 8, 30))

    def test_missed(self):
        a = self.make()
        self.assertEqual(self.tick(5 * 3600), [])
        self.assertIn("missed", self.tr.get(a)["status"])
        self.tr.update(a, {"missed": "once"})
        self.assertEqual(len(self.tick(5 * 3600)), 1)
        self.settle()
        self.assertEqual(len(self.tick(10)), 1)
        self.assertEqual(len(self.tick(3 * 86400)), 1)

    def test_no_overlap_and_no_auto_approval(self):
        self.save(wf(REV))
        tid = self.make()
        rid = self.tick(3600)[0]["id"]
        self.parked(rid)
        self.assertEqual(len(self.tick(3600)), 1)
        self.assertIn("previous run", self.tr.get(tid)["status"])
        self.assertEqual(self.rn.get(rid)["state"], "waiting_review")

    def test_rate_limits(self):
        tid = self.make(max_per_day=2)
        for _ in range(4):
            self.tick(3600)
            self.settle()
        self.assertEqual(len(self.rn.list()["runs"]), 2)
        self.assertIn("limit", self.tr.get(tid)["status"])
        self.tick(86400)
        self.assertEqual(len(self.tick(3600)), 3)

    def test_changed_or_unapproved_workflow(self):
        e = self.app.workflows.import_(self.p.id, wf(NOTE, id="imp"))
        self.err(428, self.make, workflow_id=e["id"])
        tid = self.make()
        self.save(wf(NOTE, LLM))
        self.assertEqual(self.tick(3600), [])
        self.assertFalse(self.tr.get(tid)["enabled"])
        self.tr.update(tid, {"enabled": True})
        self.store.archive(self.p.id)
        self.tick(3600)
        self.assertFalse(self.tr.get(tid)["enabled"])

    def test_failures_turn_off(self):
        self.save(wf(IMG))
        tid = self.make()
        self.fake.unavailable["image.generate"] = "gone"
        self.ad.invalidate()
        for _ in range(3):
            self.tick(3600)
        self.assertFalse(self.tr.get(tid)["enabled"])

    def test_folder(self):
        self.save(wf(st("r", "files.read", file="${inputs.f}"), st("n", "note", title="out", text="${steps.r.text}"),
                     inputs={"f": {"type": "file"}}))
        self.put(self.p, "Notes/old.md", "old")
        tid = self.make(kind="folder", folder="Notes", pattern="*.md")
        self.assertEqual(self.tr.get(tid)["file_input"], "f")
        self.assertEqual(self.tick(), [])
        self.put(self.p, "Notes/skip.txt")
        self.put(self.p, "Notes/a.md", "one")
        self.put(self.p, "Notes/b.md", "two")
        self.assertEqual(len(self.tick()), 1)
        self.settle()
        self.assertEqual(len(self.tick(10)), 1)  # too soon
        self.assertEqual(len(self.tick(60)), 2)
        self.settle()
        self.assertEqual(len(self.tick(120)), 2)  # its own output is ignored
        self.restart()
        self.setup_clock()
        self.assertEqual(len(self.tick(120)), 2)
        ins = sorted(r["inputs"]["f"] for r in self.rn.list()["runs"])
        self.assertEqual(ins, ["Notes/a.md", "Notes/b.md"])

    def test_folder_waits_for_stable_file(self):
        self.tr.settle = 2
        self.make(kind="folder", folder="Inbox")
        self.put(self.p, "Inbox/a.txt", "1")
        self.assertEqual(self.tick(), [])
        self.put(self.p, "Inbox/a.txt", "12")
        self.assertEqual(self.tick(), [])
        self.assertEqual(len(self.tick()), 1)

    def test_limit_on_armed(self):
        self.cfg.limits.max_triggers = 1
        self.make()
        self.err(409, self.make)


class AutomationAPI(WF):
    serve = True

    def test_api(self):
        self.save(wf(NOTE))
        base = f"/items/{self.p.id}"
        d = self.c.post(base + "/drafts", {"description": "write something"})
        self.until(lambda: self.c.get(f"/drafts/{d['id']}")["state"] == "ready")
        self.assertTrue(self.c.get("/drafts", options=1)["options"]["available"])
        self.assertTrue(self.c.post(f"/drafts/{d['id']}/approve")["approved"])
        t = self.c.post(base + "/triggers", {"workflow_id": "t", "kind": "schedule",
                                             "schedule": {"daily_at": "07:00"}})
        self.assertTrue(self.c.call("PATCH", f"/triggers/{t['id']}", {"enabled": True})["next_run"])
        self.assertEqual(len(self.c.get("/triggers", project_id=self.p.id)["triggers"]), 1)
        self.c.call("DELETE", f"/triggers/{t['id']}")
        self.err(400, self.c.post, base + "/drafts", {"description": "x", "run": True})
