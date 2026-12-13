"""작업 레지스트리 (docs/renewal.md 5-1 "작업 구분", 목표 2)

작업 1건 = `<워크스페이스 저장 경로>/_tasks/<task_id>.json` 파일 1개. DB를 쓰지 않는다(10장).
작업은 워크스페이스 하나에만 속한다. 다른 워크스페이스의 작업은 이 모듈의 조회에 나오지 않는다.

작업 구분(`classify`):
1. `@task:<id>`나 GUI에서 고른 작업 → 그 작업
2. 대상과 제목 키워드가 모두 맞는 진행 중 작업이 정확히 1개 → 이어서 진행
   (자체 확정 정책이 있는 워크스페이스만. 없으면 사람에게 묻는다)
3. 후보가 둘 이상이거나 일부만 맞음 → 사람에게 묻는다
4. 후보 없음 → 새 작업
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from src.core import storage
from src.core.workspace import Workspace

ACTIVE = ("진행중", "보류")
TASK_TAG = re.compile(r"@task:([A-Za-z0-9_-]+)")
_WORD = re.compile(r"[0-9A-Za-z가-힣]{2,}")
_STOP = {"해줘", "해주세요", "주세요", "그리고", "관련", "대해", "대한", "정리", "작업", "이어서", "계속",
         "진행", "확인", "검토", "부탁", "하기", "하는", "있는", "없는", "이번", "지금", "다음"}


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def keywords(text: str) -> set[str]:
    words = {w.lower() for w in _WORD.findall(text or "")}
    # 한국어 조사 하나는 떼어 본다(예: '로그인을' → '로그인')
    out = set()
    for w in words:
        if w in _STOP:
            continue
        out.add(w)
        if len(w) > 2 and w[-1] in "은는이가을를의에도와과로":
            out.add(w[:-1])
    return out


def task_dir(ws: Workspace) -> Path:
    return ws.storage / "_tasks"


def _path(ws: Workspace, task_id: str) -> Path:
    if not re.fullmatch(r"[A-Za-z0-9_-]+", task_id or ""):
        raise ValueError(f"잘못된 task_id: {task_id!r}")
    return task_dir(ws) / f"{task_id}.json"


def create(ws: Workspace, title: str, target: str | None = None, kind: str = "개발",
           project: str = "") -> dict[str, Any]:
    task_id = f"t{datetime.now():%Y%m%d}_{uuid.uuid4().hex[:6]}"
    task = {
        "task_id": task_id, "workspace": ws.id, "project": project or ws.project, "kind": kind,
        "title": title.strip()[:80] or "무제", "target": target, "status": "진행중",
        "doc_location": None, "created_at": _now(), "updated_at": _now(),
        "runs": [], "decisions": [], "open_items": [], "hypotheses": [], "artifacts": [],
    }
    storage.write_json(_path(ws, task_id), task)
    return task


def get(ws: Workspace, task_id: str) -> dict[str, Any] | None:
    try:
        data = storage.read_json(_path(ws, task_id))
    except ValueError:
        return None
    if data and data.get("workspace") != ws.id:  # 다른 워크스페이스 파일이 섞여 들어와도 돌려주지 않는다
        return None
    return data


def all_tasks(ws: Workspace) -> list[dict[str, Any]]:
    d = task_dir(ws)
    if not d.exists():
        return []
    out = []
    for p in sorted(d.glob("*.json")):
        t = storage.read_json(p)
        if t and t.get("workspace") == ws.id:
            out.append(t)
    return out


def active(ws: Workspace) -> list[dict[str, Any]]:
    return [t for t in all_tasks(ws) if t.get("status") in ACTIVE]


def close(ws: Workspace, task_id: str, status: str = "완료") -> dict[str, Any]:
    """작업을 끝낸다. 진행 중 작업 후보에서 빠지고, 그 작업의 추적 항목도 닫힌다."""
    t = update(ws, task_id, status=status)
    from src.core import followup
    for i in followup.tracked(ws):
        if i["task_id"] == task_id:
            followup.close_tracked(ws, i["id"], source=f"task:{task_id}:{status}")
    return t


def update(ws: Workspace, task_id: str, **fields: Any) -> dict[str, Any]:
    def fn(t: dict[str, Any]) -> None:
        if not t:
            raise KeyError(task_id)
        t.update(fields)
        t["updated_at"] = _now()
    return storage.update_json(_path(ws, task_id), fn)


def append(ws: Workspace, task_id: str, key: str, item: dict[str, Any]) -> dict[str, Any]:
    """runs, decisions, open_items, hypotheses, artifacts 목록에 하나 더한다."""
    def fn(t: dict[str, Any]) -> None:
        if not t:
            raise KeyError(task_id)
        t.setdefault(key, []).append({"at": _now(), **item})
        t["updated_at"] = _now()
    return storage.update_json(_path(ws, task_id), fn)


@dataclass
class Classification:
    kind: str                      # "selected" | "continue" | "new" | "ask"
    task: dict[str, Any] | None = None
    candidates: list[dict[str, Any]] = field(default_factory=list)
    reason: str = ""
    self_confirmed: bool = False   # 기본값으로 에이전트(코드)가 자체 확정했는가(5-5)


def classify(ws: Workspace, text: str, target: str | None, selected: str | None = None) -> Classification:
    tag = TASK_TAG.search(text or "")
    tid = selected or (tag.group(1) if tag else None)
    if tid:
        t = get(ws, tid)
        if t is None:
            return Classification("ask", reason=f"작업 `{tid}`을(를) 이 워크스페이스({ws.id})에서 찾지 못했습니다")
        return Classification("selected", task=t, reason="지정한 작업")

    kws = keywords(TASK_TAG.sub("", text or ""))
    full, partial = [], []
    for t in active(ws):
        same_target = (t.get("target") or None) == (target or None)
        tk = keywords(t.get("title", ""))
        common = kws & tk
        # 대상이 있으면 제목 낱말 1개로 충분하고, 대상이 없는 작업끼리는 2개 이상 겹쳐야 같은 일로 본다
        title_hit = bool(common) and len(common) >= (1 if target and t.get("target") else min(2, len(tk)))
        if same_target and title_hit:
            full.append(t)
        elif title_hit and target and t.get("target") and t.get("target") != target:
            continue  # 대상이 분명히 다르면 후보가 아니다
        elif title_hit:
            partial.append(t)  # 제목은 맞는데 한쪽 대상이 비어 있다 — 일부만 맞음
        # 대상만 같고 제목이 안 맞으면 같은 레포의 다른 일이다. 후보로 보지 않는다(새 작업)

    if len(full) == 1 and not partial:
        if ws.allows("self_confirm"):
            return Classification("continue", task=full[0], reason="대상과 제목 키워드가 맞는 진행 중 작업이 1개",
                                  self_confirmed=True)
        return Classification("ask", candidates=full, reason="이어 할 작업 후보가 1개입니다(자체 확정 끔)")
    if full or partial:
        return Classification("ask", candidates=full + partial, reason="이어 할 작업 후보가 여럿이거나 일부만 맞습니다")
    return Classification("new", reason="맞는 진행 중 작업 없음")
