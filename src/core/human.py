"""사람 확인 항목 큐와 자체 확정 내역 (docs/renewal.md 5-5, 5-7 "내 할 일" 탭, 목표 4, 7, 8)

사람이 답해야 진행되는 것만 카드로 올린다. 카드 하나에 무엇을, 왜, 선택지, 근거, 방(run_id)을 담아
대화 탭을 읽지 않아도 판단할 수 있게 한다. 파일 1개 = 항목 1개(`<저장 경로>/_human/<id>.json`).
답하면 `resolved/`로 옮기고, 항목 종류별로 등록된 처리기(`on_resolve`)가 다음 단계를 잇는다.

자체 확정 내역: 기본값으로 에이전트(코드)가 정한 것을 따로 남긴다(`self_confirmed.jsonl`, 읽기 전용).
사람이 다르게 정하면(`override`) 사람 결정으로 바뀌고, 처리기가 영향받는 작업에 다시 반영한다.

종류(kind): target(대상), task(작업 연결), workspace, doc_location(문서 위치), assignment(부서 배정),
decision(결정 컨펌), direction(기록 대조 방향성), error(사람이 조치할 오류)
회의록 문서 승인은 기존 확인함(`src/gui/review.py`)이 맡고 GUI는 같은 탭에 함께 보인다.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from src.core import storage
from src.core.workspace import Workspace, registry

KINDS = ("target", "task", "workspace", "doc_location", "assignment", "decision", "direction", "error")

_handlers: dict[str, Callable[[dict[str, Any]], Any]] = {}
_listeners: list[Callable[[str, dict[str, Any]], None]] = []


def on_resolve(kind: str, fn: Callable[[dict[str, Any]], Any]) -> None:
    _handlers[kind] = fn


def subscribe(fn: Callable[[str, dict[str, Any]], None]) -> None:
    """이벤트(human.pending, human.resolved) 구독. GUI 버스가 붙는다."""
    _listeners.append(fn)


def _notify(kind: str, item: dict[str, Any]) -> None:
    for fn in list(_listeners):
        try:
            fn(kind, item)
        except Exception:
            pass


def _dir(ws: Workspace) -> Path:
    return ws.storage / "_human"


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def ask(ws: Workspace, kind: str, title: str, why: str, options: list[dict[str, str]],
        refs: list[str] | None = None, run_id: str | None = None, task_id: str | None = None,
        payload: dict[str, Any] | None = None) -> dict[str, Any]:
    if kind not in KINDS:
        raise ValueError(f"알 수 없는 종류: {kind}")
    item = {"id": f"h{datetime.now():%m%d%H%M%S}_{uuid.uuid4().hex[:4]}", "kind": kind, "workspace": ws.id,
            "title": title, "why": why, "options": options, "refs": refs or [], "run_id": run_id,
            "task_id": task_id, "payload": payload or {}, "created_at": _now()}
    storage.write_json(_dir(ws) / f"{item['id']}.json", item)
    _notify("human.pending", item)
    return item


def pending(ws: Workspace | None = None) -> list[dict[str, Any]]:
    spaces = [ws] if ws else list(registry().items.values())
    out = []
    for w in spaces:
        d = _dir(w)
        if d.exists():
            out += [i for p in sorted(d.glob("*.json")) if (i := storage.read_json(p))]
    return out


def _find(item_id: str) -> tuple[Workspace, Path] | None:
    for w in registry().items.values():
        p = _dir(w) / f"{item_id}.json"
        if p.exists():
            return w, p
    return None


def resolve(item_id: str, choice: str, note: str = "") -> dict[str, Any]:
    found = _find(item_id)
    if not found:
        return {"error": "대기 항목 없음"}
    ws, p = found
    with storage.lock_for(p):  # 두 번 눌러도 다음 단계는 한 번만 돈다
        if not p.exists():
            return {"error": "이미 처리한 항목"}
        item = storage.read_json(p)
        keys = {o["key"] for o in item.get("options", [])}
        if keys and choice not in keys and choice != "free":
            return {"error": f"선택지에 없는 답: {choice}"}
        if choice == "free" and not (note or "").strip():
            return {"error": "직접 정한 내용을 메모에 적어 주세요"}
        item["answer"] = {"choice": choice, "note": note, "at": _now()}
        storage.write_json(_dir(ws) / "resolved" / p.name, item)
        p.unlink(missing_ok=True)
    _notify("human.resolved", item)
    result: Any = None
    fn = _handlers.get(item["kind"])
    if fn:
        try:
            result = fn(item)
        except Exception as e:
            result = {"error": f"처리 중 오류: {e}"}
    return {"ok": True, "item": item, "result": result}


# ── 자체 확정 내역 ──

def self_confirmed(ws: Workspace, kind: str, what: str, value: str, basis: str, by: str,
                   run_id: str | None = None, task_id: str | None = None,
                   payload: dict[str, Any] | None = None) -> dict[str, Any]:
    rec = {"id": uuid.uuid4().hex[:8], "kind": kind, "what": what, "value": value, "basis": basis, "by": by,
           "run_id": run_id, "task_id": task_id, "payload": payload or {}, "at": _now(), "workspace": ws.id}
    storage.append_jsonl(_dir(ws) / "self_confirmed.jsonl", rec)
    return rec


def self_confirmed_list(ws: Workspace | None = None, limit: int = 50) -> list[dict[str, Any]]:
    spaces = [ws] if ws else list(registry().items.values())
    out: list[dict[str, Any]] = []
    for w in spaces:
        rows = storage.read_jsonl(_dir(w) / "self_confirmed.jsonl")
        overrides = {r["ref"]: r for r in storage.read_jsonl(_dir(w) / "overrides.jsonl")}
        for r in rows:
            if r["id"] in overrides:
                r = {**r, "overridden": overrides[r["id"]]}
            out.append(r)
    return out[-limit:]


def override(ws_id: str, ref: str, value: str, note: str = "") -> dict[str, Any]:
    """자체 확정을 사람이 다르게 정한다 → 사람 결정으로 남기고 처리기로 다시 반영한다."""
    ws = registry().get(ws_id)
    rows = {r["id"]: r for r in storage.read_jsonl(_dir(ws) / "self_confirmed.jsonl")}
    if ref not in rows:
        return {"error": "자체 확정 항목 없음"}
    rec = {"ref": ref, "value": value, "note": note, "at": _now(), "by": "사람"}
    storage.append_jsonl(_dir(ws) / "overrides.jsonl", rec)
    item = {**rows[ref], "kind": rows[ref]["kind"], "answer": {"choice": value, "note": note, "at": rec["at"]},
            "override": True}
    fn = _handlers.get(rows[ref]["kind"])
    result = None
    if fn:
        try:
            result = fn(item)
        except Exception as e:
            result = {"error": f"처리 중 오류: {e}"}
    return {"ok": True, "override": rec, "result": result}
