"""확인함 — 회의 초안 승인/반려 (docs/gui/07 §7, docs/gui/05 §A). 노션에는 쓰지 않는다

큐를 DB로 만들지 않는다. output/_review/<run_id>.json 파일 존재 자체가 대기 상태다.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
REVIEW_DIR = PROJECT_ROOT / "output" / "_review"


def _path(run_id: str) -> Path:
    return REVIEW_DIR / f"{run_id}.json"


def enqueue(run_id: str, agenda: str, date: str, docs: list[dict[str, str]]) -> None:
    REVIEW_DIR.mkdir(parents=True, exist_ok=True)
    _path(run_id).write_text(
        json.dumps({"run_id": run_id, "agenda": agenda, "date": date, "docs": docs},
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


def approve(run_id: str) -> dict[str, Any]:
    """승인 = 초안 확정. 노션에는 쓰지 않는다.

    CLAUDE.md "노션 작성 원칙": 노션 편집은 API가 아니라 브라우저 UI에서 하고, 새 페이지를 만들지 않는다.
    승인한 항목은 output/_review/approved/로 옮기고 초안 md는 output/meetings/에 그대로 둔다.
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
    return {"ok": True, "results": [{"title": d["title"], "result": f"승인, 초안 {d['path']}"} for d in item["docs"]]}


def reject(run_id: str) -> dict[str, Any]:
    p = _path(run_id)
    if not p.exists():
        return {"error": "대기 항목 없음"}
    item = json.loads(p.read_text(encoding="utf-8"))
    for d in item["docs"]:
        Path(d["path"]).unlink(missing_ok=True)
    p.unlink()
    return {"ok": True}
