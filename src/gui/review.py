"""확인함 — 회의 초안 승인/반려 (docs/gui/07 §7, docs/gui/05 §A)

큐를 DB로 만들지 않는다. output/_review/<run_id>.json 파일 존재 자체가 대기 상태다.
승인하면 에이전트 작업 기록으로 노션에 쓴다(CLAUDE.md "노션 작성 원칙"):
  회의록 → `에이전트 회의록` 아래 새 하위 페이지, 결정사항 → `의사결정 기록` 끝에 덧붙임.
`local_only` 항목(회사 자료 등 노션에 올리지 않기로 한 회의)은 노션에 쓰지 않는다.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
REVIEW_DIR = PROJECT_ROOT / "output" / "_review"


def _path(run_id: str) -> Path:
    return REVIEW_DIR / f"{run_id}.json"


MEETING_NOTES_PAGE = "에이전트 회의록"
DECISIONS_PAGE = "의사결정 기록"


def enqueue(run_id: str, agenda: str, date: str, docs: list[dict[str, str]],
            local_only: bool = False) -> None:
    REVIEW_DIR.mkdir(parents=True, exist_ok=True)
    _path(run_id).write_text(
        json.dumps({"run_id": run_id, "agenda": agenda, "date": date, "docs": docs,
                    "local_only": local_only},
                   ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def pending() -> list[dict[str, Any]]:
    if not REVIEW_DIR.exists():
        return []
    items = []
    for p in sorted(REVIEW_DIR.glob("*.json")):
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
    from src.tools import notion_tools as NT

    title = f"{item.get('date', '')} {item.get('agenda', '').splitlines()[0][:80]}".strip()
    results = []
    for d in item["docs"]:
        body = Path(d["path"]).read_text(encoding="utf-8")
        if d["kind"] == "회의록":
            out = NT.create_notion_child_page.run(parent_page=MEETING_NOTES_PAGE, title=title,
                                                  markdown_content=body)
        else:
            out = NT.append_to_notion_page.run(page=DECISIONS_PAGE, markdown_content=body)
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

    done = REVIEW_DIR / "approved"
    done.mkdir(parents=True, exist_ok=True)
    p.rename(done / p.name)
    results = publish(item)
    # 승인 자체는 끝났다(대기 항목이 approved/로 옮겨짐). 노션 실패는 notion_ok로 알리고 republish로 재시도한다
    return {"ok": True, "notion_ok": all("error" not in r for r in results), "results": results}


def republish(run_id: str) -> dict[str, Any]:
    """이미 승인된 항목을 노션에 다시 쓴다(노션 쓰기 실패 뒤 재시도, 이 기능 전에 승인한 항목)."""
    p = REVIEW_DIR / "approved" / f"{run_id}.json"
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
