"""오케스트 부서 — 팔로업, 추적 항목, 현황 브리핑 (docs/renewal.md 5-6, 목표 9)

원칙: 기록만 한다. 판단, 의견, 권고, 결정, 부서 배정을 하지 않는다. 부서에 보고 의무를 두지 않는다.
기록의 기본은 코드가 이벤트와 원문 발췌를 그대로 직렬화한 것이다. 이 모듈은 모델을 부르지 않는다.
모델 문장을 넣어야 할 때는 `objective()`로 출처 없는 문장과 평가 표현을 거른다.

기록 위치(작업 문서와 분리, 오케스트만 쓴다):
  <저장 경로>/_orchestration/ledger/<task_id>.jsonl   배정, 진행, 종료 기록(append 전용)
  <저장 경로>/_orchestration/snapshots.jsonl          회의마다 전체 스냅숏
  <저장 경로>/_orchestration/briefings/<run_id>.md     실행 앞에 넣은 브리핑 원문
  <저장 경로>/_orchestration/tracked.json              추적 항목(미결, 액션아이템, 다른 부서 요청)
노션: 워크스페이스가 노션 쓰기를 허용하고 `오케스트 현황` 페이지가 등록돼 있을 때만 뒤따라 쓴다.
실패하면 `notion_pending.jsonl`에 남기고 다음 팔로업 때 다시 쓴다.
"""

from __future__ import annotations

import re
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from src.core import storage
from src.core import tasks as T
from src.core.context import split_minutes
from src.core.workspace import Workspace

BRIEFING_LIMIT = 1500
NOTION_PAGE = "오케스트 현황"

# 평가, 권고 표현. 오케스트 기록의 모델 문장에서 이 표현이 든 문장은 버린다(5-6 "객관 기록")
EVALUATIVE = re.compile(
    r"적절|부적절|문제(?:가|이|를|다)|위험|권장|권고|바람직|좋(?:다|은|습)|나쁘|훌륭|우려|충돌|지연|정체|"
    r"시급|중요(?:하|한)|해야\s*한다|필요(?:하|가)\s*있|추천|미흡|부족"
)


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _root(ws: Workspace) -> Path:
    return ws.storage / "_orchestration"


def ledger_path(ws: Workspace, task_id: str) -> Path:
    return _root(ws) / "ledger" / f"{task_id}.jsonl"


def ledger(ws: Workspace, task_id: str) -> list[dict[str, Any]]:
    return storage.read_jsonl(ledger_path(ws, task_id))


def objective(sentences: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """[(문장, 출처)] 중 출처가 있고 평가 표현이 없는 것만 남긴다."""
    return [(s, src) for s, src in sentences if src and s.strip() and not EVALUATIVE.search(s)]


def _record(ws: Workspace, task_id: str, kind: str, **data: Any) -> dict[str, Any]:
    rec = {"id": uuid.uuid4().hex[:8], "type": kind, "at": _now(), "task_id": task_id,
           "workspace": ws.id, **data}
    storage.append_jsonl(ledger_path(ws, task_id), rec)
    _notion_follow(ws, rec)
    return rec


# ── 추적 항목 ──

def _tracked_path(ws: Workspace) -> Path:
    return _root(ws) / "tracked.json"


def tracked(ws: Workspace, open_only: bool = True) -> list[dict[str, Any]]:
    items = (storage.read_json(_tracked_path(ws), {}) or {}).get("items", [])
    return [i for i in items if not (open_only and i.get("closed"))]


def _track(ws: Workspace, items: list[dict[str, Any]]) -> None:
    if not items:
        return

    def fn(d: dict[str, Any]) -> None:
        d.setdefault("items", []).extend(items)
    storage.update_json(_tracked_path(ws), fn, default={"items": []})


def close_tracked(ws: Workspace, item_id: str, source: str) -> None:
    def fn(d: dict[str, Any]) -> None:
        for i in d.get("items", []):
            if i["id"] == item_id:
                i["closed"] = {"at": _now(), "source": source}
    storage.update_json(_tracked_path(ws), fn, default={"items": []})


# ── 팔로업 시점 (5-6 표) ──

def assigned(ws: Workspace, task: dict[str, Any], run_id: str, departments: list[str], agenda: str,
             instruction: str, mode: str, roles: dict[str, str] | None = None,
             emit: Callable[..., None] | None = None) -> str:
    """배정 기록 + 시작 전 브리핑. 브리핑 원문을 돌려준다(실행 프롬프트 앞에 넣는다)."""
    brief = briefing(ws, task, departments, roles or {})
    bpath = _root(ws) / "briefings" / f"{run_id}.md"
    bpath.parent.mkdir(parents=True, exist_ok=True)
    bpath.write_text(brief or "(브리핑 없음)", encoding="utf-8")
    _record(ws, task["task_id"], "assigned", run_id=run_id, departments=departments, mode=mode,
            agenda=agenda, instruction=instruction, target=task.get("target"),
            refs={"decisions": len(task.get("decisions", [])),
                  "open_items": sum(not o.get("done") for o in task.get("open_items", []))},
            briefing=str(bpath), source="dispatch")
    if emit:
        emit("followup.assigned", text=f"[오케스트] 배정 기록: {agenda} — {', '.join(departments) or '없음'}"
             f" (작업 {task['task_id']})")
    return brief


def progress(ws: Workspace, task_id: str, run_id: str, event_type: str, text: str, source: str) -> None:
    """진행 중 기록: 쟁점, 도구, 오류처럼 남길 이벤트만 원문 그대로."""
    _record(ws, task_id, "progress", run_id=run_id, event=event_type, text=(text or "")[:500], source=source)


def done(ws: Workspace, task: dict[str, Any], run_id: str, status: str, result_text: str = "",
         error: str | None = None, artifacts: list[str] | None = None, roles: dict[str, str] | None = None,
         departments: list[str] | None = None, emit: Callable[..., None] | None = None) -> dict[str, Any]:
    """종료 기록. 실패, 중단도 남긴다. 결과 원문에서 결정, 미결, 다른 부서 언급을 출처와 함께 옮긴다."""
    tid = task["task_id"]
    arts = [{"path": a, "exists": Path(a).exists()} for a in (artifacts or [])]
    parts = split_minutes(result_text) if result_text else {"decisions": [], "open": [], "actions": []}
    roles = roles or {}
    mentioned = sorted({aid for aid, role in roles.items()
                        if aid not in (departments or []) and (aid in result_text or role.split(" (")[0] in result_text)})
    assigned_rec = next((r for r in reversed(ledger(ws, tid)) if r["type"] == "assigned" and r.get("run_id") == run_id), None)
    rec = _record(
        ws, tid, "done", run_id=run_id, status=status, error=error, artifacts=arts,
        decisions=parts["decisions"], open=parts["open"], actions=parts["actions"],
        mentioned_departments=mentioned,
        differs_from_assignment=([] if not assigned_rec or assigned_rec.get("target") == task.get("target")
                                 else [f"대상: {assigned_rec.get('target')} → {task.get('target')}"]),
        excerpt=(result_text or "")[:800], source=f"run:{run_id}",
    )
    new_items = [{"id": uuid.uuid4().hex[:8], "task_id": tid, "kind": k, "text": t, "from_run": run_id,
                  "to": departments or [], "at": _now(), "source": f"run:{run_id}"}
                 for k, lst in (("미결", parts["open"]), ("액션아이템", parts["actions"])) for t in lst]
    new_items += [{"id": uuid.uuid4().hex[:8], "task_id": tid, "kind": "다른 부서 언급", "text": f"{m} 언급",
                   "from_run": run_id, "to": [m], "at": _now(), "source": f"run:{run_id}"} for m in mentioned]
    _track(ws, new_items)
    if emit:
        emit("followup.done", text=f"[오케스트] 종료 기록: {status}, 결정 {len(parts['decisions'])}건, "
             f"추적 항목 {len(new_items)}건 (작업 {tid})")
    return rec


def sweep(ws: Workspace, emit: Callable[..., None] | None = None) -> dict[str, Any]:
    """회의가 열릴 때마다 모든 부서 현황과 모든 추적 항목을 다시 본다(시간 주기로는 돌지 않는다)."""
    snap = {"id": uuid.uuid4().hex[:8], "type": "sweep", "at": _now(), "workspace": ws.id, "tasks": [],
            "tracked_open": len(tracked(ws))}
    for t in T.active(ws):
        recs = ledger(ws, t["task_id"])
        last = recs[-1] if recs else None
        snap["tasks"].append({
            "task_id": t["task_id"], "title": t.get("title"), "target": t.get("target"), "status": t.get("status"),
            "departments": (next((r["departments"] for r in reversed(recs) if r["type"] == "assigned"), [])),
            "last_followup": last["at"] if last else None,
            "open_tracked": sum(1 for i in tracked(ws) if i["task_id"] == t["task_id"]),
        })
    storage.append_jsonl(_root(ws) / "snapshots.jsonl", snap)
    if emit:
        emit("followup.sweep", text=f"[오케스트] 전체 스냅숏: 진행 중 작업 {len(snap['tasks'])}건, "
             f"열린 추적 항목 {snap['tracked_open']}건")
    return snap


def briefing(ws: Workspace, task: dict[str, Any], departments: list[str], roles: dict[str, str],
             limit: int = BRIEFING_LIMIT) -> str:
    """같은 작업과 대상이 겹치는 다른 작업의 현황, 최근 바뀐 결정, 이 부서 앞 추적 항목.

    같은 워크스페이스 안만 본다. 사실과 출처만 넣는다."""
    lines: list[str] = []
    tid = task["task_id"]
    own = [r for r in ledger(ws, tid) if r["type"] == "done"]
    if own:
        r = own[-1]
        lines.append(f"- 이 작업의 직전 실행({r['at'][:16]}, {r.get('status')}): 결정 {len(r.get('decisions', []))}건"
                     f" [출처: run:{r.get('run_id')}]")
    others = [t for t in T.active(ws) if t["task_id"] != tid and task.get("target")
              and t.get("target") == task.get("target")]
    for t in others[:4]:
        recs = ledger(ws, t["task_id"])
        dep = next((r["departments"] for r in reversed(recs) if r["type"] == "assigned"), [])
        dec = [d["text"] for d in t.get("decisions", [])][-2:]
        lines.append(f"- 같은 대상의 다른 작업 `{t['task_id']}` {t.get('title')}: 부서 "
                     f"{', '.join(roles.get(d, d) for d in dep) or '없음'}"
                     + (f"; 최근 결정: {' / '.join(dec)}" if dec else "") + f" [출처: ledger:{t['task_id']}]")
    mine = [i for i in tracked(ws) if set(i.get("to") or []) & set(departments) or i["task_id"] == tid]
    for i in mine[-6:]:  # 최근 것부터 보이게 끝에서 자른다
        lines.append(f"- 열린 추적 항목({i['kind']}): {i['text']} [출처: {i['source']}]")
    if not lines:
        return ""
    text = "[오케스트 브리핑] 사실 기록만 옮긴다. 판단은 각 부서가 한다.\n" + "\n".join(lines)
    if len(text) > limit:
        text = text[: limit - 20].rsplit("\n", 1)[0] + "\n…(원장 참조)"
    return text


# ── 노션 뒤따라 쓰기 ──

def _notion_follow(ws: Workspace, rec: dict[str, Any]) -> None:
    if not (ws.notion_enabled and ws.allows("notion_write")) or not _page_registered(ws):
        return
    pending = _root(ws) / "notion_pending.jsonl"
    storage.append_jsonl(pending, {"rec": rec})


def _page_registered(ws: Workspace) -> bool:
    from src.core.context import _registered_pages
    return NOTION_PAGE in _registered_pages(ws)


def flush_notion(ws: Workspace) -> dict[str, int]:
    """밀린 기록을 `오케스트 현황` 페이지 끝에 덧붙인다. 실패하면 남겨 두고 다음에 다시 쓴다."""
    path = _root(ws) / "notion_pending.jsonl"
    if not path.exists() or not _page_registered(ws):
        return {"written": 0, "left": len(storage.read_jsonl(path))}
    # 읽는 사이 새 기록이 덧붙어도 잃지 않게, 잠금 안에서 읽고 지운다. 실패하면 아래에서 되돌린다
    with storage.lock_for(path):
        rows = storage.read_jsonl(path)
        path.unlink(missing_ok=True)
    if not rows:
        return {"written": 0, "left": 0}
    from src.core.workspace import active
    from src.tools import notion_tools as NT

    lines = []
    for row in rows:
        r = row["rec"]
        detail = {"assigned": f"배정: {r.get('agenda')} — {', '.join(r.get('departments') or [])}",
                  "done": f"종료: {r.get('status')}, 결정 {len(r.get('decisions') or [])}건",
                  "progress": f"진행: {r.get('event')} {str(r.get('text', ''))[:120]}"}.get(r["type"], r["type"])
        lines.append(f"- {r['at'][:16]} `{r['task_id']}` {detail} (`{r.get('source', '')}`)")
    try:
        with active(ws):
            out = NT.append_to_notion_page.run(page=NOTION_PAGE, markdown_content="\n".join(lines))
    except Exception as e:
        out = str(e)
    if "완료" not in str(out):
        for row in rows:  # 다시 쓰도록 되돌린다
            storage.append_jsonl(path, {"rec": row["rec"]})
        return {"written": 0, "left": len(rows)}
    return {"written": len(rows), "left": 0}
