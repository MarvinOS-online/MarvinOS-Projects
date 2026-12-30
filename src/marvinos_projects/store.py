"""Project storage, index, inheritance, context, and the active project."""

from __future__ import annotations

import contextlib
import os
import stat
import threading
import time
from dataclasses import dataclass, field
from urllib.parse import quote

from . import CONTRACT_VERSION, fs, manifest as mf
from .errors import ProjectsError, conflict, forbidden, invalid, not_found
from .util import digest, dumps, loads_strict, new_id, now

RESERVED_TOP = {"snap"}
DATA = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")


@dataclass
class Project:
    root: str
    m: dict
    parent: "Project | None" = None
    children: list = field(default_factory=list)

    @property
    def id(self):
        return self.m["id"]

    @property
    def name(self):
        return self.m["name"]

    def chain(self):
        """Ancestors first, this project last."""
        out, p = [], self
        while p:
            out.append(p)
            p = p.parent
        return out[::-1]

    def descendants(self):
        for c in self.children:
            yield c
            yield from c.descendants()

    @property
    def depth(self):
        return len(self.chain())

    @property
    def archived(self):
        return any(p.m["archived"] for p in self.chain())

    def height(self):
        return 1 + max((c.height() for c in self.children), default=0)


def _inode(path):
    try:
        st = os.stat(path)
    except OSError:
        return ""
    return f"{st.st_dev}:{st.st_ino}"


class Store:
    def __init__(self, cfg, db):
        self.cfg, self.db = cfg, db
        self.lock = threading.RLock()
        self.projects: dict[str, Project] = {}
        self.problems: list[dict] = []
        self.busy_check = lambda pid: False
        with open(os.path.join(DATA, "project_templates.json"), encoding="utf-8") as fh:
            self.templates = {t["id"]: t for t in loads_strict(fh.read())}
        self.on_create = []
        self._scanned = 0.0
        self.rescan()

    # ---------- locations ----------
    def _locations(self) -> list[str]:
        try:
            with open(os.path.join(self.cfg.state_dir, "locations.json"), "rb") as fh:
                data = loads_strict(fh.read(1 << 20))
            return [p for p in data if isinstance(p, str)] if isinstance(data, list) else []
        except (OSError, ValueError):
            return []

    def _save_locations(self, locs):
        fs.atomic_write(os.path.join(self.cfg.state_dir, "locations.json"), dumps(sorted(set(locs)), True))

    def home_path(self, path, *, must_exist=True, allow_home=False) -> str:
        """Resolve a user-supplied path inside the home folder, refusing links and hidden parts."""
        if not isinstance(path, str) or not path or "\x00" in path or len(path) > 4096:
            raise invalid("A valid path is required")
        home = self.cfg.home
        if path == "~":
            path = home
        elif path.startswith("~/"):
            path = os.path.join(home, path[2:])
        if not path.startswith("/"):
            raise invalid("Use a full path, such as ~/Documents/example")
        if ".." in path.split("/"):
            raise forbidden("'..' is not allowed in paths")
        path = os.path.normpath(path)
        user_home = os.path.normpath(os.path.expanduser("~"))
        if not fs.within(path, home) and fs.within(path, user_home) and os.path.realpath(user_home) == home:
            path = home + path[len(user_home):]
        if not fs.within(path, home):
            if any(fs.within(path, s) for s in fs.SYSTEM_ROOTS):
                raise forbidden("System locations cannot be used")
            raise forbidden("Only folders inside your home folder can be used")
        if path == home:
            if allow_home:
                return home
            raise forbidden("Your home folder itself cannot be used for this")
        parts = os.path.relpath(path, home).split("/")
        if any(p.startswith(".") for p in parts):
            raise forbidden("Hidden files and folders cannot be used")
        cur = home
        for p in parts:
            cur = os.path.join(cur, p)
            try:
                st = os.lstat(cur)
            except FileNotFoundError:
                if must_exist:
                    raise not_found(f"{path} was not found") from None
                break
            except OSError as exc:
                raise fs.os_error(exc, path) from None
            if stat.S_ISLNK(st.st_mode):
                raise forbidden(f"{cur} is a link. Choose the real location instead")
        return path

    def _check_location(self, path):
        rel = os.path.relpath(path, self.cfg.home).split("/")
        if rel[0] in RESERVED_TOP:
            raise forbidden(f"~/{rel[0]} is reserved for applications")
        state = os.path.realpath(self.cfg.state_dir)
        if fs.within(state, path) or fs.within(path, state):
            raise forbidden("That folder holds MarvinOS Projects' own data")
        if path == self.cfg.projects_dir:
            raise forbidden("The Projects folder itself cannot be a project")

    # ---------- index ----------
    def _candidates(self, deep=False):
        found = []

        def add(p):
            if p not in found:
                found.append(p)

        base = self.cfg.projects_dir
        if os.path.isdir(base) and not os.path.islink(base):
            try:
                for name, st in fs.listdir(base):
                    if stat.S_ISDIR(st.st_mode):
                        p = os.path.join(base, name)
                        if mf.exists(p):
                            add(p)
            except ProjectsError:
                pass
        for p in self._locations():
            try:
                p = self.home_path(p)
            except ProjectsError:
                continue
            if mf.exists(p):
                add(p)
        if deep:
            budget = [5000]

            def scan(d, level):
                if level > 5 or budget[0] <= 0:
                    return
                try:
                    entries = fs.listdir(d)
                except ProjectsError:
                    return
                for name, st in entries:
                    if not stat.S_ISDIR(st.st_mode) or name in ("node_modules", "snap", "__pycache__"):
                        continue
                    budget[0] -= 1
                    p = os.path.join(d, name)
                    if mf.exists(p):
                        add(p)
                    else:
                        scan(p, level + 1)
            scan(self.cfg.home, 1)
            extra = [p for p in found if os.path.dirname(p) != base]
            self._save_locations(set(self._locations()) | set(extra))
        return found

    def rescan(self, deep=False):
        with self.lock:
            known = {r["id"]: (r["root"], r["inode"]) for r in self.db.q("SELECT * FROM projects")}
            problems, loaded = [], {}
            order = []

            def load(path, parent, depth):
                if len(order) >= self.cfg.limits.max_projects:
                    return
                try:
                    m = mf.read(path)
                except mf.Corrupt as exc:
                    problems.append({"kind": exc.kind, "path": path, "id": "", "detail": exc.detail})
                    return
                except ProjectsError:
                    return
                if m["removed"]:
                    return
                if depth > self.cfg.limits.max_depth:
                    problems.append({"kind": "unsupported", "path": path, "id": m["id"],
                                     "detail": "This sub-project is nested too deeply"})
                    return
                entry = (path, m, parent)
                order.append(entry)
                loaded.setdefault(m["id"], []).append(entry)
                try:
                    kids = fs.listdir(path, [mf.SUBPROJECTS])
                except ProjectsError:
                    kids = []
                for name, st in kids:
                    if stat.S_ISDIR(st.st_mode):
                        load(os.path.join(path, mf.SUBPROJECTS, name), path, depth + 1)

            cands = self._candidates(deep)
            for c in cands:
                # A location nested inside another candidate is reached through its parent.
                if not any(c != o and fs.within(c, o) for o in cands):
                    load(c, None, 1)

            chosen = {}
            for pid, entries in loaded.items():
                pick = entries[0]
                if len(entries) > 1:
                    kroot, kino = known.get(pid, ("", ""))
                    by_ino = [e for e in entries if kino and _inode(e[0]) == kino]
                    by_root = [e for e in entries if e[0] == kroot]
                    pick = (by_ino or by_root or entries)[0]
                    for e in entries:
                        if e is not pick:
                            problems.append({"kind": "duplicate", "path": e[0], "id": pid,
                                             "detail": f"This folder is a copy of '{pick[1]['name']}'"})
                chosen[pid] = pick[0]

            projects, by_path = {}, {}
            for path, m, parent in order:
                if chosen[m["id"]] != path or (parent and parent not in by_path):
                    continue
                p = Project(path, m, by_path.get(parent))
                if p.parent:
                    p.parent.children.append(p)
                m["parent_id"] = p.parent.id if p.parent else None
                projects[p.id] = by_path[path] = p
            for pid, (root, _) in known.items():
                if pid not in projects and not os.path.isdir(root):
                    problems.append({"kind": "missing", "path": root, "id": pid,
                                     "detail": "This project's folder was moved or deleted"})
            with self.db.tx() as c:
                c.execute("DELETE FROM projects")
                c.executemany("INSERT INTO projects VALUES(?,?,?)",
                              [(p.id, p.root, _inode(p.root)) for p in projects.values()])
            self.projects, self.problems = projects, problems
            self._scanned = time.monotonic()
            active = self.db.get("active", {}).get("project_id")
            if active and (active not in projects or projects[active].archived):
                self._set_active(None)
            return problems

    def refresh(self, max_age=2.0):
        if time.monotonic() - self._scanned > max_age:
            self.rescan()

    def get(self, pid, *, writable=False) -> Project:
        if not isinstance(pid, str) or not mf.ID_RE.match(pid):
            raise not_found("That project was not found")
        with self.lock:
            p = self.projects.get(pid)
            if p is not None:
                try:
                    m = mf.read(p.root)
                    if m["id"] != pid or m["removed"]:
                        raise not_found("")
                    m["parent_id"] = p.parent.id if p.parent else None
                    p.m = m
                except ProjectsError:
                    self.rescan()
                    p = self.projects.get(pid)
            else:
                self.refresh(0.5)
                p = self.projects.get(pid)
            if p is None:
                raise not_found("That project was not found")
            if writable and p.archived:
                raise conflict(f"'{p.name}' is archived. Restore it first")
            return p

    def find(self, ref) -> Project:
        return self.get(ref)

    # ---------- views ----------
    def effective(self, p: Project) -> dict:
        eff = {k: {"value": v, "source": "default", "source_name": "Default"} for k, v in mf.DEFAULTS.items()}
        for i, node in enumerate(p.chain()):
            for k, v in node.m["settings"].items():
                if i and self._loosens(k, v, eff[k]["value"]):
                    continue
                eff[k] = {"value": v, "source": node.id, "source_name": node.name}
        return eff

    @staticmethod
    def _loosens(k, v, inherited):
        if k == "web_policy":
            return mf.WEB_RANK[v] < mf.WEB_RANK[inherited]
        if k == "search_scope":
            return v == "everywhere" and inherited != "everywhere"
        return False

    def settings(self, p) -> dict:
        return {k: v["value"] for k, v in self.effective(p).items()}

    def view(self, p: Project, nested=False, archived=True) -> dict:
        m = p.m
        out = {k: m[k] for k in ("id", "name", "description", "parent_id", "created_at", "updated_at",
                                 "revision", "template", "settings")}
        out.update(root=p.root, depth=p.depth, archived=p.archived, effective_settings=self.effective(p),
                   breadcrumb=[{"id": a.id, "name": a.name} for a in p.chain()])
        kids = [c for c in p.children if archived or not c.archived]
        out["children"] = [self.view(c, True, archived) for c in kids] if nested else [c.id for c in kids]
        return out

    def list(self, archived=False):
        with self.lock:
            self.refresh()
            items = sorted(self.projects.values(), key=lambda p: [a.name.lower() for a in p.chain()])
            return {"projects": [self.view(p) for p in items if archived or not p.archived],
                    "problems": list(self.problems)}

    def tree(self, archived=False):
        with self.lock:
            self.refresh()
            tops = sorted((p for p in self.projects.values() if not p.parent), key=lambda p: p.name.lower())
            return {"tree": [self.view(p, True, archived) for p in tops if archived or not p.archived],
                    "active": self.active_id(), "problems": list(self.problems)}

    # ---------- mutations ----------
    def _save(self, p, **changes):
        m = dict(p.m, **changes)
        m["revision"] = p.m["revision"] + 1
        m["updated_at"] = now()
        mf.write(p.root, m)
        p.m = m
        self.db.emit("project.changed", project_id=p.id)

    def _check_settings(self, settings, parent, current=None):
        out = dict(current or {})
        inherited = self.settings(parent) if parent else None
        for k, v in settings.items():
            if k not in mf.DEFAULTS:
                raise invalid(f"Unknown setting: {k}")
            if v is None:
                out.pop(k, None)
                continue
            mf.check_setting(k, v)
            if inherited and self._loosens(k, v, inherited[k]):
                what = "web access" if k == "web_policy" else "search scope"
                raise forbidden(f"A sub-project cannot have looser {what} than '{parent.name}' ({inherited[k]})")
            out[k] = v
        return out

    def _base(self, create=True):
        base = self.cfg.projects_dir
        if os.path.islink(base):
            raise forbidden("~/Projects is a link. MarvinOS Projects needs a real folder there")
        if create:
            with fs.open_dir(self.cfg.home, ["Projects"], create=True):
                pass
        return base

    def _mkdir(self, parent_dir, name):
        with fs.open_dir(parent_dir) as dfd:
            try:
                os.mkdir(name, 0o755, dir_fd=dfd)
            except FileExistsError:
                raise conflict(f"A folder named '{name}' already exists there") from None
            except OSError as exc:
                raise fs.os_error(exc, name) from None
        return os.path.join(parent_dir, name)

    def create(self, name, description="", brief=None, parent_id=None, template="blank", settings=None,
               activate=False) -> Project:
        name = mf.check_name(name)
        tpl = self.templates.get(template)
        if tpl is None:
            raise invalid(f"Unknown template: {template}")
        with self.lock:
            parent = self.get(parent_id, writable=True) if parent_id else None
            if parent and parent.depth >= self.cfg.limits.max_depth:
                raise invalid(f"Projects can be nested at most {self.cfg.limits.max_depth} levels deep")
            if len(self.projects) >= self.cfg.limits.max_projects:
                raise conflict("There are too many projects")
            merged = {}
            for k, v in tpl.get("settings", {}).items():
                if not (parent and self._loosens(k, v, self.settings(parent)[k])):
                    merged[k] = v
            merged = self._check_settings(settings or {}, parent, merged)
            text = brief if brief is not None else tpl.get("brief", "").replace("{name}", name)
            if len(text) > self.cfg.limits.max_brief_file:
                raise invalid("The brief is too long")
            if parent:
                with fs.open_dir(parent.root, [mf.SUBPROJECTS], create=True):
                    pass
                base = os.path.join(parent.root, mf.SUBPROJECTS)
            else:
                base = self._base()
            root = self._mkdir(base, name)
            m = mf.new(name, description, parent.id if parent else None, template, merged)
            mf.write(root, m)
            if text:
                fs.publish(root, [], mf.BRIEF, text)
            for f in tpl.get("folders", []):
                with fs.open_dir(root, fs.split_rel(f), create=True):
                    pass
            self.db.x("INSERT OR REPLACE INTO projects VALUES(?,?,?)", m["id"], root, _inode(root))
            self.rescan()
            p = self.get(m["id"])
            for hook in self.on_create:
                hook(p, tpl)
            self.db.emit("project.created", project_id=p.id)
            if activate:
                self._set_active(p.id)
            return p

    def adopt(self, path, name=None) -> Project:
        with self.lock:
            root = self.home_path(path)
            self._check_location(root)
            st = os.lstat(root)
            if not stat.S_ISDIR(st.st_mode):
                raise invalid("Only a folder can become a project")
            if st.st_uid != os.getuid():
                raise forbidden("That folder belongs to another user")
            self.rescan()
            parent = None
            for p in self.projects.values():
                if p.root == root:
                    raise conflict(f"That folder is already the project '{p.name}'")
                if fs.within(p.root, root):
                    raise conflict(f"That folder contains the project '{p.name}'")
                if fs.within(root, p.root):
                    if os.path.dirname(root) == os.path.join(p.root, mf.SUBPROJECTS):
                        parent = p
                    else:
                        raise conflict(f"That folder is inside the project '{p.name}'. "
                                       f"Sub-projects live in its {mf.SUBPROJECTS} folder")
            if parent and parent.depth >= self.cfg.limits.max_depth:
                raise invalid("Projects cannot be nested that deeply")
            if mf.exists(root):
                m = mf.read(root)
                if not m["removed"]:
                    if m["id"] in self.projects:
                        raise conflict("That folder is a copy of another project. Give it a new id instead",
                                       code="duplicate")
                else:
                    m.update(removed=False, revision=m["revision"] + 1, updated_at=now())
                    if name:
                        m["name"] = mf.check_name(name)
                    mf.write(root, m)
            else:
                m = mf.new(mf.check_name(name or os.path.basename(root)), parent_id=parent.id if parent else None)
                mf.write(root, m)
            if not parent and os.path.dirname(root) != self.cfg.projects_dir:
                self._save_locations([*self._locations(), root])
            self.rescan()
            self.db.emit("project.created", project_id=m["id"])
            return self.get(m["id"])

    def resolve_duplicate(self, path) -> Project:
        with self.lock:
            root = self.home_path(path)
            self.rescan()
            if not any(pr["kind"] == "duplicate" and pr["path"] == root for pr in self.problems):
                raise not_found("That folder is not a duplicate project")
            m = mf.read(root)
            m.update(id=new_id("p"), revision=1, updated_at=now())
            with contextlib.suppress(ProjectsError):
                m["name"] = mf.check_name(os.path.basename(root))
            mf.write(root, m)
            self.rescan()
            self.db.emit("project.created", project_id=m["id"])
            return self.get(m["id"])

    def update(self, pid, description=None, settings=None, revision=None) -> Project:
        with self.lock:
            p = self.get(pid, writable=True)
            if revision is not None and revision != p.m["revision"]:
                raise conflict("This project was changed elsewhere. Reload and try again",
                               revision=p.m["revision"])
            changes = {}
            if description is not None:
                changes["description"] = description
            if settings is not None:
                changes["settings"] = self._check_settings(settings, p.parent, p.m["settings"])
            if changes:
                self._save(p, **changes)
            return p

    def _idle(self, p):
        for node in [p, *p.descendants()]:
            if self.busy_check(node.id):
                raise conflict(f"A workflow is running in '{node.name}'. Wait for it or cancel it first")

    def _relocate(self, p, dest_dir, name):
        dest = os.path.join(dest_dir, name)
        if dest == p.root:
            return p
        self._idle(p)
        src_dir, src = os.path.split(p.root)
        with fs.open_dir(src_dir) as sfd, fs.open_dir(dest_dir) as dfd:
            try:
                fs.rename_noreplace(sfd, src, dfd, name)
            except FileExistsError:
                raise conflict(f"A folder named '{name}' already exists there") from None
            except OSError as exc:
                raise fs.os_error(exc, name) from None
        locs = [loc for loc in self._locations() if loc != p.root]
        if os.path.dirname(dest) != self.cfg.projects_dir and not any(
                fs.within(dest, o.root) for o in self.projects.values() if o.id != p.id):
            locs.append(dest)
        self._save_locations(locs)
        self.db.x("UPDATE projects SET root=? WHERE id=?", dest, p.id)
        for d in p.descendants():
            self.db.x("UPDATE projects SET root=? WHERE id=?", dest + d.root[len(p.root):], d.id)
        self.rescan()
        return self.get(p.id)

    def rename(self, pid, name) -> Project:
        name = mf.check_name(name)
        with self.lock:
            p = self.get(pid, writable=True)
            p = self._relocate(p, os.path.dirname(p.root), name)
            self._save(p, name=name)
            return p

    def move(self, pid, parent_id=None, location=None) -> Project:
        with self.lock:
            p = self.get(pid, writable=True)
            if parent_id:
                if location:
                    raise invalid("Give either a parent project or a location")
                parent = self.get(parent_id, writable=True)
                if any(a.id == p.id for a in parent.chain()):
                    raise invalid("A project cannot be moved inside itself")
                if parent.depth + p.height() > self.cfg.limits.max_depth:
                    raise invalid(f"Projects can be nested at most {self.cfg.limits.max_depth} levels deep")
                with fs.open_dir(parent.root, [mf.SUBPROJECTS], create=True):
                    pass
                dest = os.path.join(parent.root, mf.SUBPROJECTS)
            elif location:
                dest = self.home_path(location, allow_home=True)
                if not os.path.isdir(dest):
                    raise invalid("The destination must be a folder")
                self._check_location(os.path.join(dest, os.path.basename(p.root)))
                if any(fs.within(dest, o.root) for o in self.projects.values()):
                    raise invalid("Choose a parent project to move inside another project")
            else:
                dest = self._base()
            before = self.settings(p)["web_policy"]
            p = self._relocate(p, dest, os.path.basename(p.root))
            if self._loosens("web_policy", self.settings(p)["web_policy"], before):
                # Moving never loosens web access by itself.
                self._save(p, settings={**p.m["settings"], "web_policy": before})
            else:
                self._save(p)
            return p

    def archive(self, pid) -> Project:
        with self.lock:
            p = self.get(pid)
            self._idle(p)
            if not p.m["archived"]:
                self._save(p, archived=True)
            active = self.active_id()
            if active and any(n.id == active for n in [p, *p.descendants()]):
                self._set_active(None)
            return p

    def restore(self, pid) -> Project:
        with self.lock:
            p = self.get(pid)
            if p.parent and p.parent.archived:
                raise conflict(f"Restore '{p.parent.name}' first")
            if p.m["archived"]:
                self._save(p, archived=False)
            return p

    def remove(self, pid):
        with self.lock:
            p = self.get(pid)
            self._idle(p)
            self._save(p, removed=True)
            self._save_locations([loc for loc in self._locations() if loc != p.root])
            self.rescan()
            self.db.emit("project.removed", project_id=pid)

    def trash(self, pid, confirm):
        with self.lock:
            p = self.get(pid)
            if confirm != p.name:
                raise ProjectsError(428, f"Type the project name '{p.name}' to move it to the Trash")
            self._idle(p)
            trash = os.path.join(self.cfg.home, ".local/share/Trash")
            os.makedirs(os.path.join(trash, "files"), mode=0o700, exist_ok=True)
            os.makedirs(os.path.join(trash, "info"), mode=0o700, exist_ok=True)
            trash = os.path.realpath(trash)
            base = os.path.basename(p.root)
            info = f"[Trash Info]\nPath={quote(p.root)}\nDeletionDate={time.strftime('%Y-%m-%dT%H:%M:%S')}\n"
            for n in range(1, 1000):
                name = base if n == 1 else f"{base}.{n}"
                if os.path.lexists(os.path.join(trash, "files", name)):
                    continue
                try:
                    fs.publish(trash, ["info"], name + ".trashinfo", info, exact=True, mode=0o600)
                    break
                except ProjectsError as exc:
                    if exc.status != 409:
                        raise
            else:
                raise conflict("The Trash has too many folders with that name")
            try:
                src_dir, src = os.path.split(p.root)
                with fs.open_dir(src_dir) as sfd, fs.open_dir(trash, ["files"]) as dfd:
                    fs.rename_noreplace(sfd, src, dfd, name)
            except (OSError, ProjectsError) as exc:
                os.unlink(os.path.join(trash, "info", name + ".trashinfo"))
                raise fs.os_error(exc, base) if isinstance(exc, OSError) else exc
            for node in [p, *p.descendants()]:
                self.db.x("DELETE FROM projects WHERE id=?", node.id)
            self._save_locations([loc for loc in self._locations() if loc != p.root])
            self.rescan()
            self.db.emit("project.removed", project_id=pid)

    # ---------- active ----------
    def active_id(self):
        return self.db.get("active", {}).get("project_id")

    def _set_active(self, pid):
        self.db.put("active", {"project_id": pid, "changed_at": now()})
        self.db.emit("active.changed", project_id=pid)

    def active(self):
        with self.lock:
            a = self.db.get("active", {})
            pid, view = a.get("project_id"), None
            if pid:
                try:
                    p = self.get(pid)
                    if p.archived:
                        self._set_active(None)
                    else:
                        view = self.view(p)
                except ProjectsError:
                    if self.active_id():
                        self._set_active(None)
                a = self.db.get("active", {})
            return {"project_id": a.get("project_id"), "project": view, "changed_at": a.get("changed_at")}

    def set_active(self, pid):
        with self.lock:
            if pid is not None:
                self.get(pid, writable=True)
            if pid != self.active_id():
                self._set_active(pid)
            return self.active()

    # ---------- brief ----------
    def read_brief(self, p) -> str:
        try:
            raw = fs.read_bytes(p.root, [mf.BRIEF], self.cfg.limits.max_brief_file * 4)
        except ProjectsError as exc:
            if exc.status == 404:
                return ""
            raise
        return raw.decode("utf-8", "replace")

    def effective_brief(self, p) -> tuple[str, bool]:
        cap = self.cfg.limits.max_brief
        parts = []
        for node in p.chain():
            try:
                text = self.read_brief(node).strip()
            except ProjectsError:
                text = ""
            if text:
                parts.append((node, text))
        if not parts:
            return "", False
        if len(p.chain()) == 1:
            text = parts[0][1]
            return (text, False) if len(text) <= cap else (_clip(text, cap), True)
        heads = [f"## {n.name}\n" for n, _ in parts]
        note = "Later sections take precedence over earlier ones.\n\n"
        budget = cap - len(note) - sum(len(h) + 2 for h in heads)
        # Share the budget from the child upward; each ancestor keeps a fair minimum.
        alloc = [0] * len(parts)
        left = budget
        for i in reversed(range(len(parts))):
            reserve = sum(min(len(parts[j][1]), budget // (2 * len(parts))) for j in range(i))
            alloc[i] = min(len(parts[i][1]), max(0, left - reserve))
            left -= alloc[i]
        for i in reversed(range(len(parts))):
            extra = min(left, len(parts[i][1]) - alloc[i])
            alloc[i] += extra
            left -= extra
        truncated = any(a < len(t) for a, (_, t) in zip(alloc, parts))
        body = "\n\n".join(h + _clip(t, a) for h, (_, t), a in zip(heads, parts, alloc))
        return (note + body if len(parts) > 1 else body)[:cap], truncated

    def brief(self, pid):
        p = self.get(pid)
        text = self.read_brief(p)
        eff, trunc = self.effective_brief(p)
        return {"text": text, "hash": digest(text), "effective": eff, "truncated": trunc}

    def write_brief(self, pid, text, expected=None):
        if len(text) > self.cfg.limits.max_brief_file:
            raise invalid("The brief is too long")
        with self.lock:
            p = self.get(pid, writable=True)
            cur = self.read_brief(p)
            if expected is not None and expected != digest(cur):
                raise conflict("The brief was changed elsewhere. Reload and try again")
            if text != cur:
                if cur:
                    fs.replace(p.root, [fs.META, "PROJECT.previous.md"], cur)
                fs.replace(p.root, [mf.BRIEF], text)
                self._save(p)
            return self.brief(pid)

    def add_decision(self, pid, text, approved):
        if approved is not True:
            raise ProjectsError(428, "Approve this decision before it is added to the brief")
        line = "- " + " ".join(text.split())
        with self.lock:
            p = self.get(pid, writable=True)
            cur = self.read_brief(p)
            lines = cur.rstrip("\n").split("\n") if cur.strip() else []
            idx = next((i for i, ln in enumerate(lines) if ln.strip().lower() in ("## decisions", "# decisions")), None)
            if idx is None:
                new = (cur.rstrip("\n") + "\n\n" if lines else "") + f"## Decisions\n\n{line}\n"
            else:
                end = next((i for i in range(idx + 1, len(lines)) if lines[i].startswith("#")), len(lines))
                while end > idx + 1 and not lines[end - 1].strip():
                    end -= 1
                ins = [line] if end > idx + 1 else ["", line]
                new = "\n".join(lines[:end] + ins + lines[end:]) + "\n"
            return self.write_brief(pid, new)

    # ---------- context ----------
    def scope(self, p):
        """(read_roots, exclude_roots) for search."""
        mode = self.settings(p)["search_scope"]
        if mode == "own":
            return [p.root], [os.path.join(p.root, mf.SUBPROJECTS)]
        return self.read_roots(p), []

    def read_roots(self, p):
        return [p.root] + [os.path.join(a.root, mf.SHARED) for a in reversed(p.chain()[:-1])]

    def context(self, pid) -> dict:
        with self.lock:
            p = self.get(pid)
            roots, excl = self.scope(p)
            brief, trunc = self.effective_brief(p)
            return {"contract_version": CONTRACT_VERSION, "id": p.id, "name": p.name,
                    "breadcrumb": [{"id": a.id, "name": a.name} for a in p.chain()],
                    "root": p.root, "archived": p.archived,
                    "output_dirs": {k: os.path.join(p.root, v) for k, v in mf.CATEGORIES.items()},
                    "read_roots": self.read_roots(p), "search_roots": roots, "exclude_roots": excl,
                    "settings": self.settings(p), "brief": brief, "brief_truncated": trunc,
                    "revision": sum(a.m["revision"] for a in p.chain())}

    # ---------- file references ----------
    def resolve(self, p: Project, ref: str):
        """Map a file reference to (owner project, parts relative to owner)."""
        if isinstance(ref, str) and ref.startswith("@shared/"):
            bits = ref.split("/", 2)
            anc = next((a for a in p.chain()[:-1] if len(bits) == 3 and a.id == bits[1]), None)
            if anc is None:
                raise forbidden("That shared folder is not available to this project")
            parts = fs.split_rel(bits[2])
            if parts[0] != mf.SHARED:
                raise forbidden("Only the Shared folder of a parent project can be read")
            return anc, parts
        parts = fs.split_rel(ref)
        owner = p
        while len(parts) >= 2 and parts[0] == mf.SUBPROJECTS:
            child = next((c for c in owner.children if os.path.basename(c.root) == parts[1]), None)
            if child is None:
                break
            owner, parts = child, parts[2:]
        return owner, parts

    def ref_for(self, p: Project, abspath: str) -> str | None:
        """Map an absolute path to a reference usable from p, or None."""
        if not isinstance(abspath, str) or not abspath.startswith("/") or ".." in abspath.split("/"):
            return None
        abspath = os.path.normpath(abspath)
        prefix = None
        if fs.within(abspath, p.root) and abspath != p.root:
            rel, prefix = os.path.relpath(abspath, p.root), ""
        else:
            for a in p.chain()[:-1]:
                if fs.within(abspath, os.path.join(a.root, mf.SHARED)):
                    rel, prefix = os.path.relpath(abspath, a.root), f"@shared/{a.id}/"
                    break
        if prefix is None:
            return None
        try:
            return prefix + "/".join(fs.split_rel(rel))
        except ProjectsError:
            return None

    def abspath(self, p, ref, *, must_exist=True) -> str:
        owner, parts = self.resolve(p, ref)
        if must_exist and parts:
            fs.lstat(owner.root, parts)
        return os.path.join(owner.root, *parts)


def _clip(text, n):
    if len(text) <= n:
        return text
    if n <= 1:
        return ""
    cut = text[: n - 1]
    sp = cut.rfind(" ")
    if sp > n * 0.8:
        cut = cut[:sp]
    return cut.rstrip() + "…"
