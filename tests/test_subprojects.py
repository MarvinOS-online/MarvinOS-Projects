import json
import os
import unittest

from helpers import Base
from marvinos_projects import manifest as mf


class SubprojectTest(Base):
    def setUp(self):
        super().setUp()
        self.top = self.project("Top", brief="Top goals", settings={"music_duration": 20, "voice": "v1"})
        self.kid = self.project("Kid", parent_id=self.top.id, brief="Kid goals", settings={"voice": "v2"})
        self.sib = self.project("Sib", parent_id=self.top.id)
        self.top = self.store.get(self.top.id)
        self.kid = self.store.get(self.kid.id)
        self.sib = self.store.get(self.sib.id)

    def test_layout_and_tree(self):
        self.assertEqual(self.kid.root, os.path.join(self.top.root, "Subprojects", "Kid"))
        tree = self.store.tree()["tree"]
        self.assertEqual([c["name"] for c in tree[0]["children"]], ["Kid", "Sib"])
        self.assertEqual([b["name"] for b in self.store.context(self.kid.id)["breadcrumb"]], ["Top", "Kid"])

    def test_inheritance_with_sources(self):
        eff = self.store.effective(self.kid)
        self.assertEqual(eff["music_duration"], {"value": 20, "source": self.top.id, "source_name": "Top"})
        self.assertEqual(eff["voice"]["source"], self.kid.id)
        self.assertEqual(eff["image_size"]["source"], "default")
        self.store.update(self.kid.id, settings={"voice": None})
        self.assertEqual(self.store.settings(self.kid)["voice"], "v1")

    def test_web_policy_only_tightens(self):
        self.err(403, self.store.update, self.kid.id, settings={"web_policy": "allow"})
        self.err(403, self.store.update, self.kid.id, settings={"search_scope": "everywhere"})
        self.store.update(self.top.id, settings={"web_policy": "allow"})
        self.store.update(self.kid.id, settings={"web_policy": "allow"})
        self.store.update(self.top.id, settings={"web_policy": "never"})
        eff = self.store.effective(self.store.get(self.kid.id))["web_policy"]
        self.assertEqual((eff["value"], eff["source"]), ("never", self.top.id))

    def test_brief_order_and_cap(self):
        b = self.store.context(self.kid.id)["brief"]
        self.assertLess(b.index("Top goals"), b.index("Kid goals"))
        self.store.write_brief(self.top.id, "parent " * 2000)
        self.store.write_brief(self.kid.id, "child " * 2000)
        ctx = self.store.context(self.kid.id)
        self.assertLessEqual(len(ctx["brief"]), 4000)
        self.assertTrue(ctx["brief_truncated"])
        self.assertGreater(ctx["brief"].count("child"), ctx["brief"].count("parent"))
        self.assertGreater(ctx["brief"].count("parent"), 50)

    def test_read_scope(self):
        self.put(self.top, "Shared/logo.txt", "shared tides")
        self.put(self.top, "Notes/private.txt", "private tides")
        self.put(self.kid, "Notes/kid.txt", "kid tides")
        self.put(self.sib, "Notes/sib.txt", "sib tides")
        shared = f"@shared/{self.top.id}/Shared/logo.txt"
        self.assertEqual(self.ok(self.kid, "files.read", file=shared)["text"], "shared tides")
        self.assertEqual(sorted(self.ok(self.kid, "files.search", query="tides")["files"]), sorted([shared, "Notes/kid.txt"]))
        self.assertEqual(len(self.ok(self.top, "files.search", query="tides")["files"]), 4)
        start = self.app.runner.start_action
        self.err(403, start, self.kid.id, "files.read", {"file": f"@shared/{self.top.id}/Notes/private.txt"})
        self.err(403, start, self.kid.id, "files.read", {"file": f"@shared/{self.sib.id}/Shared/x"})
        self.err(403, start, self.kid.id, "files.read", {"file": "../Sib/Notes/sib.txt"})
        self.assertIsNone(self.store.ref_for(self.kid, os.path.join(self.sib.root, "Notes/sib.txt")))
        owner, parts = self.store.resolve(self.top, "Subprojects/Kid/Notes/kid.txt")
        self.assertEqual((owner.id, parts), (self.kid.id, ["Notes", "kid.txt"]))
        self.store.update(self.top.id, settings={"search_scope": "own"})
        self.assertEqual(len(self.ok(self.top, "files.search", query="tides")["files"]), 2)

    def test_writes_go_to_selected(self):
        out = self.ok(self.kid, "music.generate", caption="x")
        self.assertTrue(os.path.exists(os.path.join(self.kid.root, out["file"])))
        self.assertFalse(os.path.exists(os.path.join(self.top.root, "Audio")))
        self.assertEqual(self.files.assets(self.kid.id)["assets"][0]["params"]["duration"], 20)

    def test_depth_and_cycles(self):
        g = self.project("G", parent_id=self.kid.id)
        gg = self.project("GG", parent_id=g.id)
        self.err(400, self.project, "Deep", parent_id=gg.id)
        self.err(400, self.store.move, self.top.id, gg.id)
        self.err(400, self.store.move, self.top.id, self.top.id)
        self.err(400, self.store.move, self.kid.id, self.sib.id)

    def test_move(self):
        other = self.project("Other", settings={"music_duration": 40})
        self.files.save_text(self.kid.id, "note", "n", "kept")
        k = self.store.move(self.kid.id, other.id)
        self.assertEqual(self.store.settings(k)["music_duration"], 40)
        self.assertEqual(self.files.assets(k.id)["total"], 1)
        k = self.store.move(self.kid.id, None)
        self.assertEqual(k.root, os.path.join(self.cfg.projects_dir, "Kid"))
        self.assertIsNone(k.parent)
        with open(os.path.join(k.root, ".marvinos-project/project.json")) as fh:
            self.assertIsNone(json.load(fh)["parent_id"])

    def test_archive_parent_clears_child(self):
        self.store.set_active(self.kid.id)
        self.store.archive(self.top.id)
        self.assertIsNone(self.store.active_id())
        self.err(409, self.store.restore, self.kid.id)
        self.err(409, self.store.set_active, self.kid.id)

    def test_templates(self):
        for tid, t in self.store.templates.items():
            for k, v in t["settings"].items():
                mf.check_setting(k, v)
            p = self.project(f"T {tid}", template=tid)
            for f in t["folders"]:
                self.assertTrue(os.path.isdir(os.path.join(p.root, f)))
            if t["brief"]:
                self.assertIn(f"T {tid}", self.store.read_brief(p))
        self.err(400, self.project, "X", template="nope")


class RegistryTest(Base):
    def test_partial_registry_falls_back(self):
        full = self.fake.registry
        self.fake.registry = lambda: {k: v for k, v in full().items() if k == "image.generate"}
        self.ad.invalidate()
        p = self.project()
        self.ok(p, "image.generate", prompt="x")
        self.ok(p, "llm.generate", prompt="x")
        self.assertEqual(len(self.fake.called("/actions/image.generate")), 1)
        self.assertEqual(len(self.fake.called("/llm/chat")), 1)
        self.assertTrue(self.ad.events()["events"])

    def test_unavailable_reason(self):
        self.fake.unavailable["video.generate"] = "No GPU"
        self.ad.invalidate()
        p = self.project()
        e = self.err(503, self.app.runner.start_action, p.id, "video.generate", {"prompt": "x"})
        self.assertIn("No GPU", e.detail)


if __name__ == "__main__":
    unittest.main()
