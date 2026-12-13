"""확인함 — 회의 초안 승인/반려 (docs/gui/07 §7, docs/gui/05 §A)

큐를 DB로 만들지 않는다. output/_review/<run_id>.json 파일 존재 자체가 대기 상태다.
승인하면 에이전트 작업 기록으로 노션에 쓴다(CLAUDE.md "노션 작성 원칙"):
  회의록 → `에이전트 회의록` 아래 새 하위 페이지, 결정사항 → `의사결정 기록` 끝에 덧붙임.
`local_only` 항목(회사 자료 등 노션에 올리지 않기로 한 회의)은 노션에 쓰지 않는다.

큐는 워크스페이스마다 따로 둔다(`<저장 경로>/_review/`, docs/renewal.md 5-8). 노션을 끈 워크스페이스의
항목은 노션에 쓰지 않는다. 노션 위치가 아직 정해지지 않은 작업(사람 확인 대기)은 승인은 하고 노션 쓰기만 미룬다.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
REVIEW_DIR = PROJECT_ROOT / "output" / "_review"  # personal 기본 저장 경로의 큐(설정 없을 때)


def _dirs() -> list[Path]:
    from src.core.workspace import registry
    return [w.storage / "_review" for w in registry().items.values()]


def _review_dir(workspace: str | None = None) -> Path:
    from src.core.workspace import current, registry
    ws = registry().get(workspace) if workspace else current()
    return ws.storage / "_review"


def _path(run_id: str, sub: str = "") -> Path:
    """run_id의 항목 파일. 모든 워크스페이스 큐에서 찾고, 없으면 현재 워크스페이스 경로를 돌려준다."""
    for d in _dirs():
        p = (d / sub if sub else d) / f"{run_id}.json"
        if p.exists():
            return p
    d = _review_dir()
    return (d / sub if sub else d) / f"{run_id}.json"


MEETING_NOTES_PAGE = "에이전트 회의록"
DECISIONS_PAGE = "의사결정 기록"


def enqueue(run_id: str, agenda: str, date: str, docs: list[dict[str, str]],
            local_only: bool = False, workspace: str | None = None, task_id: str | None = None) -> None:
    from src.core import storage
    from src.core.workspace import current
    ws_id = workspace or current().id
    storage.write_json(_review_dir(ws_id) / f"{run_id}.json",
                       {"run_id": run_id, "agenda": agenda, "date": date, "docs": docs,
                        "local_only": local_only, "workspace": ws_id, "task_id": task_id})


def pending() -> list[dict[str, Any]]:
    items = []
    for d in _dirs():
        if not d.exists():
            continue
        for p in sorted(d.glob("*.json")):
            try:
                items.append(json.loads(p.read_text(encoding="utf-8")))
            except json.JSONDecodeError:
                continue
    return items


def preview(run_id: str) -> dict[str, Any]:
    p = _path(run_id)
    if not p.exists():
        return {"error": "대기 항목 없음"}
    item = json.loads(p.read_text(encoding="utf-8"))
    for d in item["docs"]:
        f = Path(d["path"])
        d["content"] = f.read_text(encoding="utf-8") if f.exists() else "(초안 파일 없음)"
    return item


def publish(item: dict[str, Any]) -> list[dict[str, str]]:
    """승인된 회의 초안을 노션에 쓴다. 실패해도 예외를 던지지 않고 결과 목록에 남긴다."""
    if item.get("local_only"):
        return [{"title": d["title"], "result": "노션에 쓰지 않음(로컬 전용 회의)"} for d in item["docs"]]
    from src.core import tasks as TK
    from src.core.workspace import active, registry
    ws = registry().get(item.get("workspace") or registry().default_id)
    if not ws.notion_enabled:
        return [{"title": d["title"], "result": f"노션에 쓰지 않음({ws.id} 워크스페이스는 노션을 쓰지 않음)"}
                for d in item["docs"]]
    task = TK.get(ws, item["task_id"]) if item.get("task_id") else None
    loc = (task or {}).get("doc_location") or {}
    if loc.get("status") == "local":
        return [{"title": d["title"], "result": "노션에 쓰지 않음(작업 문서 위치: 로컬)"} for d in item["docs"]]
    if loc.get("status") == "ask":
        return [{"title": d["title"], "error": "노션 위치 확인 대기 — 내 할 일에서 위치를 정하면 다시 씁니다"}
                for d in item["docs"]]
    pages = loc.get("pages") or {}
    with active(ws):
        return _publish(item, pages.get("meetings") or MEETING_NOTES_PAGE, pages.get("decisions") or DECISIONS_PAGE)


def _publish(item: dict[str, Any], notes_page: str, decisions_page: str) -> list[dict[str, str]]:
    from src.tools import notion_tools as NT

    title = f"{item.get('date', '')} {item.get('agenda', '').splitlines()[0][:80]}".strip()
    results = []
    for d in item["docs"]:
        body = Path(d["path"]).read_text(encoding="utf-8")
        if d["kind"] == "회의록":
            out = NT.create_notion_child_page.run(parent_page=notes_page, title=title,
                                                  markdown_content=body)
        else:
            out = NT.append_to_notion_page.run(page=decisions_page, markdown_content=body)
        ok = "완료" in out
        results.append({"title": d["title"], "result" if ok else "error": out})
    return results


def approve(run_id: str) -> dict[str, Any]:
    """승인 = 초안 확정 + 노션 기록(회의록 하위 페이지, 의사결정 기록 덧붙임).

    대기 항목은 output/_review/approved/로 옮기고 초안 md는 output/meetings/에 그대로 둔다.
    노션 쓰기가 실패해도 승인은 유지하고, 결과에 오류를 돌려준다(재시도: republish).
    """
    p = _path(run_id)
    if not p.exists():
        return {"error": "대기 항목 없음"}
    item = json.loads(p.read_text(encoding="utf-8"))
    missing = [d["title"] for d in item["docs"] if not Path(d["path"]).exists()]
    if missing:
        return {"ok": False, "results": [{"title": t, "error": "초안 파일 없음"} for t in missing]}

    done = p.parent / "approved"
    done.mkdir(parents=True, exist_ok=True)
    p.rename(done / p.name)
    results = publish(item)
    # 승인 자체는 끝났다(대기 항목이 approved/로 옮겨짐). 노션 실패는 notion_ok로 알리고 republish로 재시도한다
    return {"ok": True, "notion_ok": all("error" not in r for r in results), "results": results}


def republish(run_id: str) -> dict[str, Any]:
    """이미 승인된 항목을 노션에 다시 쓴다(노션 쓰기 실패 뒤 재시도, 이 기능 전에 승인한 항목)."""
    p = _path(run_id, "approved")
    if not p.exists():
        return {"error": "승인된 항목 없음"}
    item = json.loads(p.read_text(encoding="utf-8"))
    results = publish(item)
    return {"ok": all("error" not in r for r in results), "results": results}


def reject(run_id: str) -> dict[str, Any]:
    p = _path(run_id)
    if not p.exists():
        return {"error": "대기 항목 없음"}
    item = json.loads(p.read_text(encoding="utf-8"))
    for d in item["docs"]:
        Path(d["path"]).unlink(missing_ok=True)
    p.unlink()
    return {"ok": True}
