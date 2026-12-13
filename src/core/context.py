"""이전 맥락 요약과 작업 문서 위치 (docs/renewal.md 5-2, 목표 3, 4)

이전 맥락: 작업 기록(결정, 미결, 액션아이템, 실행, 산출물)과 대상 레포의 최근 커밋을
"결정된 것 / 미결 / 다음 할 일" 형식으로 모은다. 코드가 작업 기록에서 그대로 옮기고 모델 문장을 만들지 않는다
(없는 결정을 지어내지 않게. 12b 맥락 16384 때문에 원문은 넣지 않고 상한 2000자로 자른다).

회의 결과(서기 정리 마크다운)의 `## 결정사항 / ## 미결 / ## 액션아이템` 절을 나눠 작업 기록에 쌓는다.

문서 위치: 노션 위치는 워크스페이스 설정(`notion.doc_pages`, 기본은 `에이전트 회의록`, `의사결정 기록`)과
등록 페이지 매핑(`config/notion_pages.json`)으로 코드가 찾는다. 하나로 정해지면 묻지 않는다.
로컬 전용(`#로컬`, 노션을 끈 워크스페이스)은 찾지도 묻지도 않는다.
"""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path
from typing import Any

from src.core import tasks as T
from src.core.workspace import ORCH_ROOT, Workspace

SUMMARY_LIMIT = 2000
DEFAULT_DOC_PAGES = {"meetings": "에이전트 회의록", "decisions": "의사결정 기록"}

_SECTION = re.compile(r"^#{1,3}\s*(결정사항|결정된 것|미결|액션아이템|다음 할 일)\s*$", re.M)
_BULLET = re.compile(r"^\s*(?:[-*]|\d+[.)])\s+(.*\S)\s*$")


def split_minutes(md: str) -> dict[str, list[str]]:
    """서기 정리 → {"decisions": [...], "open": [...], "actions": [...]}. 글머리 한 줄이 한 항목."""
    out: dict[str, list[str]] = {"decisions": [], "open": [], "actions": []}
    key_of = {"결정사항": "decisions", "결정된 것": "decisions", "미결": "open",
              "액션아이템": "actions", "다음 할 일": "actions"}
    parts = _SECTION.split(md or "")
    # parts = [앞부분, 제목1, 본문1, 제목2, 본문2, ...]
    for title, body in zip(parts[1::2], parts[2::2]):
        key = key_of[title]
        for line in body.splitlines():
            if line.lstrip().startswith("#"):
                break
            m = _BULLET.match(line)
            if m:
                item = re.sub(r"\*\*(.+?)\*\*", r"\1", m.group(1)).strip()
                if item and item not in ("없음", "-", "(없음)"):
                    out[key].append(item[:300])
    return out


def record_minutes(ws: Workspace, task_id: str, run_id: str, md: str) -> dict[str, int]:
    parts = split_minutes(md)
    for d in parts["decisions"]:
        T.append(ws, task_id, "decisions", {"run_id": run_id, "text": d})
    for o in parts["open"]:
        T.append(ws, task_id, "open_items", {"run_id": run_id, "kind": "미결", "text": o, "done": False})
    for a in parts["actions"]:
        T.append(ws, task_id, "open_items", {"run_id": run_id, "kind": "액션아이템", "text": a, "done": False})
    return {k: len(v) for k, v in parts.items()}


def _recent_commits(ws: Workspace, repo: str | None, n: int = 5) -> list[str]:
    if not repo or repo not in ws.repos:
        return []
    path = ws.repos[repo]
    if not (path / ".git").exists():
        return []
    try:
        r = subprocess.run(["git", "-C", str(path), "log", f"-{n}", "--pretty=%h %ad %s", "--date=short"],
                           capture_output=True, text=True, timeout=10)
        return r.stdout.strip().splitlines() if r.returncode == 0 else []
    except Exception:
        return []


def resume_summary(ws: Workspace, task: dict[str, Any], limit: int = SUMMARY_LIMIT) -> str:
    """이어 하는 작업의 이전 맥락. 새 작업(기록 없음)이면 빈 문자열."""
    decisions = [d["text"] for d in task.get("decisions", [])]
    opens = [o for o in task.get("open_items", []) if not o.get("done")]
    runs = task.get("runs", [])
    if not (decisions or opens or runs):
        return ""
    lines = [f"[이전 맥락] 작업 `{task['task_id']}` {task.get('title', '')} (대상: {task.get('target') or '없음'})"]
    lines.append("## 결정된 것")
    lines += [f"- {d}" for d in decisions[-8:]] or ["- 없음"]
    lines.append("## 미결")
    lines += [f"- {o['text']}" for o in opens if o.get("kind") == "미결"][-6:] or ["- 없음"]
    lines.append("## 다음 할 일")
    lines += [f"- {o['text']}" for o in opens if o.get("kind") != "미결"][-6:] or ["- 없음"]
    done_runs = [r for r in runs if r.get("status")]
    if done_runs:
        lines.append("## 지난 실행")
        lines += [f"- {r.get('at', '')[:16]} {r.get('mode', '')} {r.get('agenda', '')} → {r.get('status')}"
                  for r in done_runs[-3:]]
    if task.get("artifacts"):
        lines.append("## 산출물")
        lines += [f"- `{a.get('path')}`" for a in task["artifacts"][-5:]]
    commits = _recent_commits(ws, task.get("target"))
    if commits:
        lines.append("## 대상 레포 최근 커밋")
        lines += [f"- {c}" for c in commits]
    text = "\n".join(lines)
    if len(text) > limit:
        text = text[: limit - 20].rsplit("\n", 1)[0] + "\n…(작업 기록 참조)"
    return text


def _registered_pages(ws: Workspace) -> set[str]:
    p = Path(ws.notion.get("pages") or "config/notion_pages.json")
    p = p if p.is_absolute() else ORCH_ROOT / p
    try:
        return set(json.loads(p.read_text(encoding="utf-8")))
    except Exception:
        return set()


def resolve_doc_location(ws: Workspace, task: dict[str, Any], local_only: bool = False) -> dict[str, Any]:
    """→ {"status": "local"|"ok"|"ask", "pages": {...}, "reason": str}"""
    if local_only or not ws.notion_enabled or not ws.allows("notion_write"):
        return {"status": "local", "pages": {}, "reason": "로컬 전용"}
    wanted = dict(DEFAULT_DOC_PAGES)
    wanted.update(ws.notion.get("doc_pages") or {})
    registered = _registered_pages(ws)
    missing = [v for v in wanted.values() if v not in registered]
    if missing:
        return {"status": "ask", "pages": wanted,
                "reason": f"노션 페이지가 등록돼 있지 않습니다: {', '.join(missing)} (`config/notion_pages.json`)"}
    return {"status": "ok", "pages": wanted, "reason": "워크스페이스 규칙의 기록 위치"}


# ── 지시에 나온 파일 (코드가 미리 읽어 넣는다) ──
# 로컬 12b 모델은 단독 작업에서 read_file을 잘 부르지 않고, 읽지 않은 파일을 근거로 적는다
# (2026-12-13 점하나 계측 이벤트, 단위 경제 작업: 도구 호출 0회, 없는 결제 이벤트를 지어냄).
# 그래서 지시에 적힌 레포 파일 경로는 코드가 읽어 맥락에 넣는다. 모델이 도구를 부르지 않아도 근거를 본다.
FILE_EXCERPT_CHARS = 1800
FILES_TOTAL_CHARS = 7000
MAX_NAMED_FILES = 6
_PATH = re.compile(r"(?<![\w/.-])((?:[\w.-]+/)+[\w.-]+\.(?:tsx?|jsx?|mjs|py|md|json|ya?ml|toml|sql|css))(?![\w/])")


def named_files(ws: Workspace, text: str) -> str:
    """지시 원문의 파일 경로(`apps/web/src/pages/ResultPage.tsx` 같은)를 워크스페이스 안에서 찾아 앞부분을 붙인다.
    파일 도구와 같은 경로 해석, 같은 경계 검사(허용 경로, 비밀값 파일 거절)를 쓴다. 못 찾은 경로는 그렇다고 적는다."""
    from src.tools.file_tools import _validate_path

    seen: list[str] = []
    for m in _PATH.finditer(text or ""):
        if m.group(1) not in seen:
            seen.append(m.group(1))
    if not seen:
        return ""
    parts, missing, total = [], [], 0
    for rel in seen[:MAX_NAMED_FILES]:
        try:
            p = _validate_path(rel)
        except ValueError:
            missing.append(rel)
            continue
        if not p.is_file():
            missing.append(rel)
            continue
        body = p.read_text(encoding="utf-8", errors="replace")
        room = min(FILE_EXCERPT_CHARS, FILES_TOTAL_CHARS - total)
        if room <= 200:
            missing.append(f"{rel}(맥락 상한으로 생략, read_file로 읽을 것)")
            continue
        cut = body[:room] + ("\n...(이하 생략, 전체는 read_file로)" if len(body) > room else "")
        total += len(cut)
        parts.append(f"### `{p}`\n```\n{cut}\n```")
    head = "[지시에 나온 파일 — 코드가 읽어 넣음. 근거로 쓸 때는 이 내용만 사실로 쓴다]"
    tail = (f"\n못 읽은 경로(없거나 범위 밖): {', '.join(missing)}" if missing else "")
    return head + "\n" + "\n\n".join(parts) + tail if parts else head + tail
