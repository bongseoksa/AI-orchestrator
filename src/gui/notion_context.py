"""작업 전 노션 사전 검토 — 오케스트레이터가 일을 시작하기 전에 관련 노션 자료의 주제, 위치, 내용을 확인한다.

지시 채팅의 회의와 단독 작업은 시작 전에 이 모듈을 거친다(`src/gui/dispatch.py`).
  1. 지시에서 검색어를 뽑는다(코드 규칙, LLM 안 씀)
  2. 기준 위치(`에이전트 작업 기록` 묶음과 그 하위 페이지)와 등록 페이지(`config/notion_pages.json`),
     노션 검색 결과에서 후보를 모은다
  3. 후보의 위치(상위 페이지 경로)와 본문을 읽고 검색어가 맞는 순으로 고른다
  4. 고른 자료를 에이전트 프롬프트에 넣을 맥락 문장으로 만든다

세션(GUI 프로세스) 안에서 같은 주제를 이미 검토했으면 다시 찾지 않는다. 재시작하면 기준을 모르는 상태이므로 다시 찾는다.
노션 구조는 바꾸지 않는다. 읽기 API(검색, 페이지와 블록 조회)만 쓴다.
`config/notion_pages.json`의 `AI-orchestrator` 상위 페이지(Projects) 밖의 페이지는 쓰지 않는다.
회사 영역과 개인 영역을 잇지 않는다는 워크스페이스 규칙(노션 `0. 워크스페이스 안내`) 때문이다.
끄려면 셸 환경변수 `ORCH_NOTION_PREREVIEW=0`.
"""

from __future__ import annotations

import os
import re
import threading
from dataclasses import dataclass, field
from typing import Any, Callable

from src.tools import notion_tools as nt

BASE_PAGE = "에이전트 작업 기록"     # 오케스트레이터 작업 기록 묶음 (CLAUDE.md "레포 변경 시 노션 반영")
SCOPE_ANCHOR = "AI-orchestrator"     # 이 페이지의 상위 페이지 아래만 검토 범위로 본다

MAX_KEYWORDS = 6
MAX_SEARCH_QUERIES = 3
MAX_BODY_READS = 8
MAX_HITS = 4
EXCERPT_CHARS = 600
CONTEXT_CHARS = 3000
REUSE_OVERLAP = 0.6                  # 세션 캐시 재사용: 검색어 겹침 비율

_STOP = {
    "그리고", "그래서", "하지만", "관련", "대한", "대해", "위한", "위해", "작업", "진행", "검토", "정리", "확인",
    "해줘", "해주세요", "하라", "한다", "합니다", "주세요", "내용", "방안", "부분", "이번", "지금", "기존", "새로",
    "어떻게", "무엇", "있는", "없는", "the", "and", "for", "with",
}
_JOSA = re.compile(r"(으로써|으로서|에서는|에게서|이라는|라는|으로|에서|에게|까지|부터|처럼|보다|하고|이랑|"
                   r"과의|와의|에는|에도|은|는|이|가|을|를|의|에|와|과|도|로|만)$")
_ENDING = re.compile(r"(해주세요|해줘요|해줘|해라|하라|하자|하기|한다|합니다|해서|하고|하는|하면)$")
_WORD = re.compile(r"[0-9A-Za-z가-힣][0-9A-Za-z가-힣._+-]*")


def enabled() -> bool:
    """켜져 있고, 현재 워크스페이스가 노션을 쓸 때만 돈다(`work`는 노션 읽기도 끈다, docs/renewal.md 5-8)."""
    from src.core.workspace import current
    if not current().notion_enabled:
        return False
    return os.getenv("ORCH_NOTION_PREREVIEW", "1").strip().lower() not in ("0", "false", "no", "off")


def keywords(*texts: str, limit: int = MAX_KEYWORDS) -> list[str]:
    """지시 → 검색어. 조사를 떼고 불용어와 한 글자를 뺀다. 나온 순서를 지킨다."""
    out: list[str] = []
    for text in texts:
        for w in _WORD.findall(text or ""):
            w = w.strip("._+-")
            if re.fullmatch(r"[가-힣]+", w) and len(w) > 2:
                w = _JOSA.sub("", _ENDING.sub("", w)) if len(_ENDING.sub("", w)) >= 2 else w
            if len(w) < 2 or w.lower() in _STOP or w.isdigit():
                continue
            if w.lower() not in (o.lower() for o in out):
                out.append(w)
            if len(out) >= limit:
                return out
    return out


@dataclass
class Hit:
    title: str
    location: str
    score: int
    excerpt: str


@dataclass
class Review:
    keywords: list[str]
    base_location: str = ""
    hits: list[Hit] = field(default_factory=list)
    cached: bool = False
    error: str | None = None

    def context(self) -> str:
        """에이전트 프롬프트에 넣을 맥락. 검토를 못 했으면 빈 문자열."""
        if self.error and not self.hits:
            return ""
        lines = ["[노션 사전 검토 — 작업 전에 확인한 기존 노션 자료]"]
        if self.base_location:
            lines.append(f"- 이 작업의 기록 위치(기준): {self.base_location}")
        lines.append(f"- 검색어: {', '.join(self.keywords) or '(없음)'}")
        if not self.hits:
            lines.append("- 관련된 기존 자료: 없음. 새 주제로 보고 진행한다")
        for h in self.hits:
            lines.append(f"\n## {h.title}\n위치: {h.location}\n{h.excerpt}")
        lines.append(
            "\n위 자료와 같은 주제이면 기존 결정을 전제로 이어서 논의하고, 바뀌는 점은 '변경'이라고 밝혀라. "
            "위 자료에 없는 내용을 노션에 있다고 말하지 마라."
        )
        text = "\n".join(lines)
        return text if len(text) <= CONTEXT_CHARS else text[:CONTEXT_CHARS].rstrip() + " …(이하 생략)"

    def summary(self) -> str:
        """GUI 채팅에 띄울 한 덩어리 문장."""
        if self.error and not self.hits:
            return f"노션 사전 검토를 하지 못했습니다: {self.error}. 노션 자료 없이 진행합니다."
        head = "노션 사전 검토" + (" (이 세션에서 확인한 기준 재사용)" if self.cached else "")
        head += f" — 검색어: {', '.join(self.keywords) or '없음'}"
        if self.base_location:
            head += f"\n· 기록 위치: {self.base_location}"
        if not self.hits:
            return head + "\n· 관련된 기존 자료 없음. 새 주제로 진행합니다."
        return head + "".join(f"\n· {h.title} ({h.location})" for h in self.hits)


# ── 노션 읽기 (quiet: 검토 실패가 GUI 오류 훅으로 번지지 않게) ──

def _get(path: str) -> dict[str, Any]:
    return nt._api_request("GET", path, quiet=True)


def _title_of(obj: dict[str, Any]) -> str:
    if obj.get("object") == "database":
        return "".join(t.get("plain_text", "") for t in obj.get("title", []))
    for p in obj.get("properties", {}).values():
        if p.get("type") == "title":
            return "".join(t.get("plain_text", "") for t in p.get("title", []))
    return ""


class _Reader:
    """한 번의 검토 안에서 페이지 정보와 본문을 캐시한다."""

    def __init__(self) -> None:
        self.pages: dict[str, dict[str, Any]] = {}
        self.bodies: dict[str, str] = {}

    def page(self, pid: str) -> dict[str, Any]:
        if pid not in self.pages:
            self.pages[pid] = _get(f"/pages/{pid}")
        return self.pages[pid]

    def ancestors(self, pid: str, depth: int = 8) -> list[tuple[str, str]]:
        """[(id, 제목)] 위에서 아래 순. 자기 자신 포함. 읽지 못하는 상위에서 멈춘다."""
        chain: list[tuple[str, str]] = []
        cur = pid
        for _ in range(depth):
            info = self.page(cur)
            if "error" in info:
                break
            chain.append((info.get("id", cur), _title_of(info)))
            parent = info.get("parent", {})
            nxt = parent.get("page_id")
            if not nxt:
                break
            cur = nxt
        return list(reversed(chain))

    def body(self, pid: str, limit_blocks: int = 200) -> str:
        if pid in self.bodies:
            return self.bodies[pid]
        lines: list[str] = []
        cursor = None
        while len(lines) < limit_blocks:
            q = f"/blocks/{pid}/children?page_size=100" + (f"&start_cursor={cursor}" if cursor else "")
            r = _get(q)
            if "error" in r:
                break
            for b in r.get("results", []):
                t = b.get("type", "")
                if t == "child_page":
                    lines.append(f"(하위 페이지) {b['child_page'].get('title', '')}")
                elif t == "table_row":
                    cells = b[t].get("cells", [])
                    lines.append(" | ".join("".join(c.get("plain_text", "") for c in cell) for cell in cells))
                else:
                    txt = nt._block_text(b)
                    if txt:
                        lines.append(txt)
                # 표는 행이 하위 블록이다. 한 단계만 내려간다
                if b.get("has_children") and t in ("table", "toggle", "callout", "bulleted_list_item"):
                    cr = _get(f"/blocks/{b['id']}/children?page_size=100")
                    for c in cr.get("results", []):
                        ct = c.get("type", "")
                        if ct == "table_row":
                            cells = c[ct].get("cells", [])
                            lines.append(" | ".join("".join(x.get("plain_text", "") for x in cell) for cell in cells))
                        elif nt._block_text(c):
                            lines.append(nt._block_text(c))
            if not r.get("has_more"):
                break
            cursor = r.get("next_cursor")
        self.bodies[pid] = "\n".join(lines)
        return self.bodies[pid]

    def child_pages(self, pid: str, depth: int = 2) -> list[str]:
        out: list[str] = []
        r = _get(f"/blocks/{pid}/children?page_size=100")
        for b in r.get("results", []):
            if b.get("type") == "child_page":
                out.append(b["id"])
                if depth > 1:
                    out += self.child_pages(b["id"], depth - 1)
        return out


def _norm(pid: str) -> str:
    return pid.replace("-", "")


def _score(title: str, body: str, kws: list[str]) -> int:
    t, b = title.lower(), body.lower()
    return sum(3 * (k.lower() in t) + min(b.count(k.lower()), 5) for k in kws)


def _excerpt(body: str, kws: list[str], limit: int = EXCERPT_CHARS) -> str:
    """검색어가 든 줄과 앞뒤 한 줄을 모은다. 없으면 앞부분."""
    lines = [ln for ln in body.splitlines() if ln.strip()]
    keep: list[int] = []
    for i, ln in enumerate(lines):
        if any(k.lower() in ln.lower() for k in kws):
            keep += [j for j in (i - 1, i, i + 1) if 0 <= j < len(lines)]
    picked = [lines[i] for i in sorted(set(keep))] or lines[:6]
    text = "\n".join(picked)
    return text if len(text) <= limit else text[:limit].rstrip() + " …"


# ── 세션 캐시 ──

_lock = threading.Lock()
_session: list[Review] = []


def reset_session() -> None:
    with _lock:
        _session.clear()


def _cached(kws: list[str]) -> Review | None:
    ks = {k.lower() for k in kws}
    if not ks:
        return None
    with _lock:
        for rv in reversed(_session):
            prev = {k.lower() for k in rv.keywords}
            if prev and len(ks & prev) / len(ks | prev) >= REUSE_OVERLAP:
                return rv
    return None


def review(agenda: str, instruction: str = "", emit: Callable[[str], None] | None = None) -> Review:
    """작업 전 노션 검토. 예외를 던지지 않는다 — 노션을 못 읽어도 작업은 이어 간다."""
    kws = keywords(agenda, instruction)
    hit = _cached(kws)
    if hit is not None:
        rv = Review(hit.keywords, hit.base_location, hit.hits, cached=True, error=hit.error)
        if emit:
            emit(rv.summary())
        return rv
    try:
        rv = _review_fresh(kws)
    except Exception as e:  # 검토 실패가 작업을 막지 않게
        rv = Review(kws, error=str(e)[:200])
    if not rv.error:
        with _lock:
            _session.append(rv)
    if emit:
        emit(rv.summary())
    return rv


def _project_page() -> str:
    """현재 워크스페이스 설정의 `notion.project_page`(노션 페이지 이름). 없으면 빈 문자열."""
    try:
        from src.core.workspace import current
        return str((current().notion or {}).get("project_page") or "")
    except Exception:
        return ""


def _review_fresh(kws: list[str]) -> Review:
    if not nt._get_token():
        return Review(kws, error="NOTION_TOKEN이 없습니다")
    rd = _Reader()

    # 범위: AI-orchestrator의 상위 페이지(Projects) 아래만
    anchor = nt.PAGE_ID_MAP.get(SCOPE_ANCHOR)
    if not anchor:
        return Review(kws, error=f"`config/notion_pages.json`에 `{SCOPE_ANCHOR}`가 없습니다")
    anchor_chain = rd.ancestors(anchor)
    if len(anchor_chain) < 2:
        return Review(kws, error=f"`{SCOPE_ANCHOR}` 페이지나 그 상위 페이지를 읽지 못했습니다")
    scope_id = _norm(anchor_chain[-2][0])

    # 워크스페이스에 프로젝트 페이지가 있으면 그 페이지와 하위 페이지만 본다(다른 프로젝트 기록이 섞이지 않게)
    project_page = _project_page()
    base_id = nt.PAGE_ID_MAP.get(project_page or BASE_PAGE)
    if project_page:
        if not base_id:
            return Review(kws, error=f"`config/notion_pages.json`에 프로젝트 페이지 `{project_page}`가 없습니다")
        scope_id = _norm(base_id)
    base_location = ""
    candidates: list[str] = []
    if base_id:
        chain = rd.ancestors(base_id)
        if chain:
            base_location = " > ".join(t for _, t in chain)
            if project_page:
                candidates.append(base_id)  # 프로젝트 페이지 본문이 핵심 자료다
            candidates += rd.child_pages(base_id, depth=2)  # 묶음 페이지 자체는 안내문이라 뺀다
    base_set = {_norm(c) for c in candidates}

    # 등록 페이지 중 제목이 검색어와 맞는 것
    for name, pid in nt.PAGE_ID_MAP.items():
        if any(k.lower() in name.lower() for k in kws):
            candidates.append(pid)

    # 노션 검색
    for k in kws[:MAX_SEARCH_QUERIES]:
        r = nt._api_request("POST", "/search", {"query": k, "page_size": 10,
                                                 "filter": {"property": "object", "value": "page"}}, quiet=True)
        for obj in r.get("results", []):
            if not (obj.get("archived") or obj.get("in_trash")):
                rd.pages.setdefault(obj["id"], obj)
                candidates.append(obj["id"])

    seen: set[str] = set()
    scored: list[tuple[int, int, str, str]] = []
    for pid in candidates:
        key = _norm(pid)
        if key in seen:
            continue
        seen.add(key)
        chain = rd.ancestors(pid)
        if not chain or scope_id not in {_norm(i) for i, _ in chain}:
            continue  # 범위 밖(회사 영역 등)은 쓰지 않는다
        title = chain[-1][1]
        location = " > ".join(t for _, t in chain[:-1])
        scored.append((_score(title, "", kws), key in base_set, pid, f"{title}\x00{location}"))

    # 제목 점수 순(같으면 기준 위치의 페이지 먼저)으로 본문을 읽어 다시 점수를 매긴다
    scored.sort(key=lambda x: (-x[0], not x[1]))
    hits: list[Hit] = []
    for _, _, pid, meta in scored[:MAX_BODY_READS]:
        title, location = meta.split("\x00")
        body = rd.body(pid)
        s = _score(title, body, kws)
        if s > 0:
            hits.append(Hit(title, location, s, _excerpt(body, kws)))
    hits.sort(key=lambda h: -h.score)
    return Review(kws, base_location, hits[:MAX_HITS])
