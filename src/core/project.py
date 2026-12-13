"""프로젝트 맥락 — 워크스페이스 설정의 `project` 파일을 에이전트 프롬프트 맥락으로 넣는다.

지시 한 줄만으로는 에이전트가 어느 사업, 어느 레포 이야기인지 모른다. 노션 사전 검토가 다른 프로젝트의
기록을 끌어오면 회의가 그 프로젝트로 흐른다(2026-12-13 점하나 회의가 AI Interview 결정으로 흐른 사례).
그래서 회의, 단독 작업, 리더 자기 배정 앞에 프로젝트 맥락을 붙인다. 파일이 없으면 빈 문자열이다.
"""

from __future__ import annotations

from typing import Any

from src.core.workspace import ORCH_ROOT, _path

CONTEXT_CHARS = 4000
BRIEF_CHARS = 900


def context(ws: Any, limit: int = CONTEXT_CHARS) -> str:
    rel = getattr(ws, "project", "") or ""
    if not rel:
        return ""
    p = _path(rel)
    if not p.is_file():
        return ""
    text = p.read_text(encoding="utf-8").strip()
    if len(text) > limit:
        text = text[:limit].rsplit("\n", 1)[0] + "\n(이하 생략)"
    return f"[프로젝트 맥락 — `{p.relative_to(ORCH_ROOT) if p.is_relative_to(ORCH_ROOT) else p}`]\n{text}"


def brief(ws: Any) -> str:
    """리더 자기 배정처럼 짧게 넣을 곳에 쓰는 앞부분."""
    return context(ws, BRIEF_CHARS)
