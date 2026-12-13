"""실행 환경 점검 — 로컬 Ollama와 노션 연동 접근을 확인해 GUI에 알린다.

사용자가 알아야 대응할 수 있는 문제(Ollama 꺼짐, 모델 없음, 노션 토큰 없음, 연동이 페이지를 못 읽음)를
문장으로 돌려준다. GUI는 시작할 때와 노션 문서 작업 전에 이 결과를 채팅에 띄운다(`health.warning`).
LLM을 쓰지 않는다.
"""

from __future__ import annotations

from typing import Any

from src.config.llm import LocalLLMUnavailable, ensure_ollama
from src.tools import notion_tools as nt


def check_ollama() -> dict[str, Any]:
    try:
        return {"ok": True, "models": sorted(ensure_ollama(auto_start=False))}
    except LocalLLMUnavailable as e:
        return {"ok": False, "error": str(e)}


def check_notion() -> dict[str, Any]:
    """config/notion_pages.json의 모든 페이지를 연동 토큰으로 열어 본다. 페이지가 아니면 데이터베이스로 다시 본다."""
    if not nt._get_token():
        return {"ok": False, "token": False, "pages": [],
                "error": "NOTION_TOKEN이 없습니다. `.env`에 연동 토큰을 넣으세요."}
    names: dict[str, list[str]] = {}
    for name, pid in nt.PAGE_ID_MAP.items():
        names.setdefault(pid, []).append(name)

    pages = []
    for pid, alias in names.items():
        r = nt._api_request("GET", f"/pages/{pid}", quiet=True)
        if "error" in r and ("404" in r["error"] or "is a database" in r["error"]):
            r = nt._api_request("GET", f"/databases/{pid}", quiet=True)
        err = r.get("error")
        pages.append({"names": alias, "ok": not err,
                      "error": None if not err else ("찾을 수 없음(404): 지워졌거나 옮겨졌거나 연동에 연결되지 않음" if "404" in err else err[:200])})
    return {"ok": all(p["ok"] for p in pages), "token": True, "pages": pages}


def check_all() -> dict[str, Any]:
    return {"ollama": check_ollama(), "notion": check_notion()}


def problems(h: dict[str, Any]) -> list[str]:
    """점검 결과 → 사용자에게 보일 경고 문장 목록. 문제가 없으면 빈 목록."""
    out = []
    o = h.get("ollama", {})
    if not o.get("ok"):
        out.append(f"로컬 LLM: {o.get('error')}")
    n = h.get("notion", {})
    if n.get("error"):
        out.append(f"노션: {n['error']}")
    bad = [p for p in n.get("pages", []) if not p["ok"]]
    shared = [p for p in bad if "404" in (p["error"] or "")]
    if shared:
        out.append(
            "노션 연동이 읽지 못하는 페이지: " + ", ".join(p["names"][0] for p in shared)
            + ". 페이지가 지워졌거나 옮겨졌으면 `config/notion_pages.json`의 ID를 지금 페이지로 고치세요."
            " 페이지가 그대로 있으면 노션에서 그 페이지(또는 상위 페이지)의 ••• → 더 보기 → 연결에서 연동을 추가하세요."
            " 그 전까지 에이전트는 이 페이지 본문을 보지 못합니다."
        )
    for p in bad:
        if p not in shared:
            out.append(f"노션 페이지 `{p['names'][0]}` 점검 실패: {p['error']}")
    return out
