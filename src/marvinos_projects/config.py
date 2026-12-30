"""Runtime locations and limits."""

from __future__ import annotations

import os
from dataclasses import dataclass, field

MB = 1024 * 1024


@dataclass
class Limits:
    max_body: int = 2 * MB
    max_upload_body: int = 48 * MB
    max_import: int = 2048 * MB
    max_serve: int = 512 * MB
    max_brief_file: int = 100_000
    max_brief: int = 4000
    max_depth: int = 4
    max_projects: int = 2000
    max_steps: int = 40
    max_loop: int = 20
    max_executed: int = 200
    max_run_seconds: float = 4 * 3600
    max_step_seconds: float = 3600
    max_gpu_wait: float = 3600
    gpu_backoff: float = 5.0
    gpu_backoff_max: float = 120.0
    retry_scale: float = 1.0
    max_run_bytes: int = 2048 * MB
    min_free_bytes: int = 512 * MB
    max_concurrent_runs: int = 3
    max_queued_runs: int = 50
    max_text: int = 24000
    max_sanitize: int = 12000
    max_history: int = 500
    max_triggers: int = 20


@dataclass
class Config:
    home: str
    state_dir: str
    socket_path: str
    file_api_socket: str = "/run/marvinos/file-api.sock"
    token_file: str = "/etc/marvinos/local-api.token"
    adapter: str = "auto"
    idle_seconds: float = 300
    notify: bool = True
    trigger_tick: float = 20.0
    limits: Limits = field(default_factory=Limits)

    @property
    def projects_dir(self) -> str:
        return os.path.join(self.home, "Projects")

    @classmethod
    def from_env(cls, **over) -> "Config":
        env = os.environ
        home = os.path.realpath(over.pop("home", None) or env.get("MARVINOS_PROJECTS_HOME") or os.path.expanduser("~"))
        data = env.get("XDG_DATA_HOME") if not env.get("MARVINOS_PROJECTS_HOME") else ""
        state = env.get("MARVINOS_PROJECTS_STATE") or os.path.join(data or os.path.join(home, ".local/share"),
                                                                  "marvinos-projects")
        run = env.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
        sock = env.get("MARVINOS_PROJECTS_SOCKET") or os.path.join(run, "marvinos-projects", "projects.sock")
        cfg = cls(home=home, state_dir=state, socket_path=sock,
                  file_api_socket=env.get("MARVINOS_FILE_API_SOCK") or cls.file_api_socket,
                  token_file=env.get("MARVINOS_LOCAL_API_TOKEN_FILE") or cls.token_file,
                  adapter=env.get("MARVINOS_PROJECTS_ADAPTER") or "auto",
                  idle_seconds=float(env.get("MARVINOS_PROJECTS_IDLE") or 300),
                  notify=env.get("MARVINOS_PROJECTS_NOTIFY", "1") != "0")
        for k, v in over.items():
            if v is not None:
                setattr(cfg, k, v)
        return cfg
