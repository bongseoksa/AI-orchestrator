"""워크스페이스 — 업무 영역의 경계 (docs/renewal.md 4장, 5-8)

허용 레포 경로, 노션 연결, 저장 경로, 정책을 묶는다. 설정은 git에 올리지 않는 로컬 파일
`config/workspaces.yaml`에 두고, 예시는 `config/workspaces.example.yaml`이다.
설정 파일이 없으면 지금까지의 동작과 같은 `personal` 하나만 쓴다(레포 상위 폴더 전체 허용, 노션 사용).

분리는 코드가 강제한다(지시 문구에 기대지 않는다):
- 파일 도구는 현재 워크스페이스의 허용 경로만 받는다. 다른 워크스페이스의 경로, 저장 경로는 겹쳐도 거절한다.
- 노션 도구는 노션을 끈 워크스페이스에서 호출 자체가 막힌다(`notion_allowed`).
- 현재 워크스페이스는 실행 1건 동안 전역으로 둔다. 실행은 한 번에 하나다(5-7).
"""

from __future__ import annotations

import os
import re
import threading
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator

import yaml

ORCH_ROOT = Path(__file__).resolve().parent.parent.parent
PROJECT_BASE = ORCH_ROOT.parent
CONFIG_PATH = ORCH_ROOT / "config" / "workspaces.yaml"


class WorkspaceViolation(PermissionError):
    """워크스페이스 경계를 넘는 호출. 도구는 이 오류로 멈춘다."""


@dataclass
class Workspace:
    id: str
    roots: list[Path]
    repos: dict[str, Path] = field(default_factory=dict)
    notion: dict[str, Any] = field(default_factory=dict)
    storage: Path = ORCH_ROOT / "output"
    sessions: Path = ORCH_ROOT / "gui_data" / "sessions"
    policy: dict[str, bool] = field(default_factory=dict)
    project: str = ""

    @property
    def notion_enabled(self) -> bool:
        return bool(self.notion.get("enabled"))

    def allows(self, key: str) -> bool:
        return bool(self.policy.get(key, False))

    def contains(self, path: Path) -> bool:
        p = _real(path)
        return any(_under(p, r) for r in self.roots)


DEFAULT_POLICY = {"notion_write": True, "self_confirm": True, "web_search": True, "file_write": True}
STRICT_POLICY = {"notion_write": False, "self_confirm": False, "web_search": False, "file_write": False}


def _real(p: Path | str) -> Path:
    return Path(p).expanduser().resolve(strict=False)


def _under(p: Path, root: Path) -> bool:
    try:
        p.relative_to(root)
        return True
    except ValueError:
        return False


def _path(v: str | Path) -> Path:
    p = Path(str(v)).expanduser()
    return _real(p if p.is_absolute() else ORCH_ROOT / p)


def _default_config() -> dict[str, Any]:
    return {
        "default": "personal",
        "workspaces": {
            "personal": {
                "roots": [str(PROJECT_BASE)],
                "repos": {
                    "web": str(PROJECT_BASE / "AI-Interview-web"),
                    "server": str(PROJECT_BASE / "AI-Interview-server"),
                    "orchestrator": str(ORCH_ROOT),
                },
                "notion": {"enabled": True, "pages": "config/notion_pages.json",
                           "repo_pages": {"orchestrator": "AI-orchestrator"}},
                "storage": "output",
                "sessions": "gui_data/sessions",
                "policy": dict(DEFAULT_POLICY),
            }
        },
    }


def _build(wid: str, spec: dict[str, Any]) -> Workspace:
    notion = dict(spec.get("notion") or {})
    policy = dict(DEFAULT_POLICY if notion.get("enabled") else STRICT_POLICY)
    policy.update(spec.get("policy") or {})
    if not notion.get("enabled"):
        policy["notion_write"] = False
    storage = _path(spec.get("storage") or f"output/{wid}")
    return Workspace(
        id=wid,
        roots=[_path(r) for r in (spec.get("roots") or [])],
        repos={str(k): _path(v) for k, v in (spec.get("repos") or {}).items()},
        notion=notion,
        storage=storage,
        sessions=_path(spec.get("sessions") or f"gui_data/{wid}/sessions"),
        policy=policy,
        project=str(spec.get("project") or ""),
    )


class Registry:
    def __init__(self, config: dict[str, Any] | None = None) -> None:
        cfg = config if config is not None else load_config()
        specs = cfg.get("workspaces") or {}
        if not specs:
            raise ValueError("workspaces 설정이 비어 있습니다")
        self.items: dict[str, Workspace] = {wid: _build(wid, s or {}) for wid, s in specs.items()}
        self.default_id: str = cfg.get("default") or next(iter(self.items))
        if self.default_id not in self.items:
            raise ValueError(f"default 워크스페이스가 없습니다: {self.default_id}")
        self._check_overlap()

    def _check_overlap(self) -> None:
        """두 워크스페이스의 저장 경로가 같으면 데이터가 섞인다. 설정 오류로 멈춘다."""
        seen: dict[Path, str] = {}
        for w in self.items.values():
            if w.storage in seen:
                raise ValueError(f"저장 경로가 겹칩니다: {seen[w.storage]}, {w.id} → {w.storage}")
            seen[w.storage] = w.id

    def get(self, wid: str) -> Workspace:
        return self.items[wid]

    @property
    def default(self) -> Workspace:
        return self.items[self.default_id]

    def owners(self, path: Path | str) -> list[str]:
        """경로를 허용하는 워크스페이스 목록. 가장 구체적인(가장 긴) 루트를 가진 쪽만 남긴다."""
        p = _real(path)
        best: dict[str, int] = {}
        for w in self.items.values():
            for r in w.roots + list(w.repos.values()) + [w.storage]:
                if _under(p, r):
                    best[w.id] = max(best.get(w.id, -1), len(r.parts))
        if not best:
            return []
        top = max(best.values())
        return [wid for wid, n in best.items() if n == top]

    def check_path(self, ws: Workspace, path: Path | str, write: bool = False) -> Path:
        """ws에서 path를 써도 되는가. 안 되면 WorkspaceViolation."""
        p = _real(path)
        if not ws.contains(p) and not _under(p, ws.storage):
            raise WorkspaceViolation(f"[{ws.id}] 허용 범위 밖 경로: {p}")
        owners = self.owners(p)
        if owners and ws.id not in owners:
            raise WorkspaceViolation(f"[{ws.id}] 다른 워크스페이스({', '.join(owners)})의 경로: {p}")
        if write and not ws.allows("file_write") and not _under(p, ws.storage):
            raise WorkspaceViolation(f"[{ws.id}] 이 워크스페이스는 파일 쓰기를 막았습니다: {p}")
        return p

    def find_repo(self, name: str) -> list[tuple[str, str]]:
        """레포 이름(설정 키 또는 폴더 이름) → [(워크스페이스, 레포 키)]."""
        n = name.lower()
        out = []
        for w in self.items.values():
            for key, path in w.repos.items():
                if n in (key.lower(), path.name.lower()):
                    out.append((w.id, key))
        return out


def load_config(path: Path | None = None) -> dict[str, Any]:
    path = path or Path(os.environ.get("ORCH_WORKSPACES") or CONFIG_PATH)
    if not path.exists():
        return _default_config()
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return data


_registry: Registry | None = None
_run_ws: Workspace | None = None      # 지금 실행 중인 실행 1건의 워크스페이스(실행은 한 번에 하나, 5-7)
_local = threading.local()            # 스레드마다 정한 워크스페이스(서버 요청 처리, 실행이 만든 작업 스레드)
_lock = threading.RLock()


def registry() -> Registry:
    global _registry
    with _lock:
        if _registry is None:
            _registry = Registry()
        return _registry


def set_registry(reg: Registry | None) -> None:
    """테스트와 설정 다시 읽기용."""
    global _registry, _run_ws
    with _lock:
        _registry = reg
        _run_ws = None
    _local.ws = None


def current() -> Workspace:
    """이 스레드의 워크스페이스 → 실행 중인 실행의 워크스페이스 → 기본값 순으로 본다.

    서버 요청 스레드는 `active()`로 자기 스레드에만 정하므로 실행 중인 다른 워크스페이스를 바꾸지 않는다."""
    w = getattr(_local, "ws", None)
    if w is not None:
        return w
    with _lock:
        return _run_ws or registry().default


@contextmanager
def active(ws: Workspace | str) -> Iterator[Workspace]:
    """이 스레드에서만 현재 워크스페이스를 정한다(스레드 로컬). 다른 스레드에 새지 않는다."""
    w = registry().get(ws) if isinstance(ws, str) else ws
    prev = getattr(_local, "ws", None)
    _local.ws = w
    try:
        yield w
    finally:
        _local.ws = prev


@contextmanager
def run_scope(ws: Workspace | str) -> Iterator[Workspace]:
    """실행 1건 동안의 워크스페이스. 실행 스레드에 스레드 로컬로 정하고, CrewAI가 따로 만든 스레드도
    같은 실행으로 보도록 실행 워크스페이스로도 둔다. 실행이 끝나면 되돌린다."""
    global _run_ws
    w = registry().get(ws) if isinstance(ws, str) else ws
    with _lock:
        prev, _run_ws = _run_ws, w
    try:
        with active(w):
            yield w
    finally:
        with _lock:
            _run_ws = prev


def bind(fn):
    """지금 워크스페이스를 붙잡아, 다른 스레드에서 돌 때도 같은 워크스페이스로 돌게 한다.
    시간 초과로 실행이 끝난 뒤에도 남아 도는 발언 스레드가 기본 워크스페이스로 바뀌지 않게 한다."""
    w = current()

    def wrapped(*a, **k):
        prev = getattr(_local, "ws", None)
        _local.ws = w
        try:
            return fn(*a, **k)
        finally:
            _local.ws = prev
    return wrapped


def notion_allowed(write: bool = False, ws: Workspace | None = None) -> None:
    """노션 호출 전에 부른다. 막힌 워크스페이스면 WorkspaceViolation."""
    w = ws or current()
    if not w.notion_enabled:
        raise WorkspaceViolation(f"[{w.id}] 이 워크스페이스는 노션을 쓰지 않습니다")
    if write and not w.allows("notion_write"):
        raise WorkspaceViolation(f"[{w.id}] 이 워크스페이스는 노션 쓰기를 막았습니다")


_WS_TAG = re.compile(r"#([A-Za-z][\w-]*)")


def workspace_tags(text: str) -> list[str]:
    ids = set(registry().items)
    return [t for t in _WS_TAG.findall(text or "") if t in ids]
