"""지시 채팅 디스패처 — 메시지 → 라우팅 → 실행 (docs/gui/07-chat-and-meeting.md)

참석자 수가 곧 모드다:
  1명  → 채팅 답변. 회의록/결정사항 없음
  2명+ → 회의. 서기 Task 추가 + 문서 2건 생성 → 확인함
  디자인 회의 → 고정 패널 5명 + 서기. `@design` 또는 라우터의 design 판정 (07 §5-2)
  노션 문서 작업 → 서기에이전트 섹션별 편집안(src/gui/notion_docs.py). `@docs` 또는 '노션'+갱신 낱말 (CLAUDE.md "노션 작성 원칙")

모든 LLM 호출은 로컬 Ollama(`get_llm`)다. 쓰기 권한 에이전트는 @멘션으로만 부른다.

회의(2명+)는 라운드 회의로 진행한다 (07 §5-3). 진행은 코드 규칙, 발언과 정리는 로컬 모델.
회의 중 사용자 의견은 `@meeting 내용`으로 받아 다음 라운드에 넣는다.

회의와 단독 작업은 시작 전에 노션 사전 검토를 거친다(src/gui/notion_context.py). 관련 노션 자료의
주제, 위치, 내용을 읽어 에이전트 프롬프트의 [노션 사전 검토] 맥락으로 넣고, 회의록에 참고 자료로 남긴다.
"""

from __future__ import annotations

import json
import os
import re
import sys
import threading
import time
import uuid
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FuturesTimeout
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from crewai import Agent, Crew, Process, Task

from src.config.llm import DEFAULT_MODEL, HIGH_PERF_MODEL, get_llm
from src.core.departments import CRITICAL
from src.gui.roster import load_roster
from src.tools.notion_tools import (
    append_to_notion_page,
    create_notion_child_page,
    insert_after_notion_block,
    read_notion_page,
    search_notion_blocks,
    update_notion_block,
)
from src.tools.file_tools import (
    list_directory,
    list_directory_recursive,
    read_file,
    write_file,
)

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
MEETINGS_DIR = PROJECT_ROOT / "output" / "meetings"

SECRETARY_ID = "doc-secretary"

# ── 디자인 회의 (07 §5-2) ──
# 화면·UI·UX 안건은 디자이너 에이전트 대신 아래 패널이 함께 논의한다.
# 딕셔너리 순서가 곧 발언 순서다: 화면 제안 → 서비스 적합성 → 기능 UX → 데이터 → 검증.
# 서기는 회의 규칙대로 마지막에 자동 참석해 진행 내용을 기록한다.
DESIGN_TAG = "design"
DESIGN_PANEL: dict[str, str] = {
    "frontend-senior": "화면 관점, 사용자 관점에서 화면 구성과 상호작용을 구체적으로 제안한다",
    "product-manager": "상품 전체의 일관성, 적합성, 목적성을 서비스 관점에서 검토한다",
    "project-manager": "이 기능의 UX/UI를 사용자 관점에서 다듬는다(사용 흐름, 화면 상태, 예외 화면)",
    "backend-senior": "데이터 관점에서 화면이 요구하는 데이터, API, 이벤트에 대한 대응 사항을 검토한다",
    "qa-engineer": "TC, 기능 시나리오, 서비스 시나리오를 검토한다",
}
DESIGN_SECRETARY_FOCUS = "진행 내용을 기록한다. 참석자별 관점을 남기고 결정사항, 미결, 액션아이템을 정리한다"

# ── 노션 문서 작업 (CLAUDE.md "노션 작성 원칙") ──
# 노션 문서를 고치거나 최신화하라는 지시는 서기에이전트 관문으로 보낸다.
# 결과는 편집안 파일(output/notion-update-draft.md)이다. 반영은 노션 편집 에이전트가 한다(main.py notion-edit, @notion-editor).
# 실행은 src/gui/notion_docs.py: 코드가 레포 사실과 노션 본문을 모으고, 서기에이전트가 섹션별로 대조한다.
# `@docs`로 강제할 수 있다. 다른 @멘션이 있으면 멘션을 따른다.
DOCS_TAG = "docs"
_NOTION_WORD = re.compile(r"노션|notion", re.I)
_DOC_UPDATE_WORD = re.compile(r"최신화|반영|업데이트|갱신|동기화|보완|수정|편집|정리|고쳐|고치")


def is_notion_docs_request(text: str) -> bool:
    return bool(_NOTION_WORD.search(text) and _DOC_UPDATE_WORD.search(text))

# 최근 대화 — 라우터 프롬프트에 주입. CrewAI Memory/벡터 DB 안 쓴다 (07 §11)
# 워크스페이스마다 따로 둔다 — 회사 업무 대화가 개인 라우터 프롬프트에 섞이지 않게(docs/renewal.md 5-8)
_histories: dict[str, deque[str]] = {}


def _hist() -> deque[str]:
    from src.core.workspace import current
    return _histories.setdefault(current().id, deque(maxlen=10))


# ── 문서 명명 (07 §6) — 파일명과 노션 페이지 제목의 단일 소스 ──

_SLUG_STRIP = re.compile(r'[/\\:*?"<>|_\n\r\t]')
_SLUG_SPACE = re.compile(r"\s+")


AGENDA_LIMIT = 40


def trim(s: str, limit: int = AGENDA_LIMIT) -> str:
    """어절 경계에서 자른다. 이 문자열이 곧 노션 페이지 제목이라 중간에서 끊기면 안 읽힌다.

    @멘션 경로는 지시 원문을 그대로 안건으로 쓰므로 절단이 항상 걸린다.
    끊을 어절 경계가 너무 앞이면(제목의 절반 미만) 그냥 자른다 — 빈 제목 방지.
    """
    s = (s or "").strip()
    if len(s) <= limit:
        return s
    cut = s[:limit]
    i = max(cut.rfind(" "), cut.rfind("-"))
    return (cut[:i] if i > limit // 2 else cut).strip(" -")


def slugify(agenda: str, limit: int = AGENDA_LIMIT) -> str:
    """안건 → 파일명 안전 슬러그. 한글 유지, 공백→'-', 구분자 '_' 제거."""
    s = _SLUG_STRIP.sub("", agenda or "").strip()
    s = _SLUG_SPACE.sub("-", s).strip("-")
    return trim(s, limit) or "무제"


def doc_name(date: str, agenda: str, kind: str, taken: set[str] | None = None) -> str:
    """{일자}_{타이틀}_{종류}. 충돌 시 _2, _3... (시간 안 붙인다 — 이름이 길어진다)"""
    base = f"{date}_{slugify(agenda)}_{kind}"
    if not taken or base not in taken:
        return base
    n = 2
    while f"{base}_{n}" in taken:
        n += 1
    return f"{base}_{n}"


def meetings_dir(ws: Any = None) -> Path:
    from src.core.workspace import current
    return (ws or current()).storage / "meetings"


def _existing_names(mdir: Path | None = None) -> set[str]:
    mdir = mdir or meetings_dir()
    if not mdir.exists():
        return set()
    return {p.stem for p in mdir.glob("*.md")}


# ── 라우팅 (07 §4) — 3단 폴백 ──

_MENTION = re.compile(r"@([a-zA-Z][a-zA-Z0-9-]+)")


def _catalog() -> dict[str, dict[str, Any]]:
    return {a["agent_id"]: a for a in load_roster() if a.get("agent_id")}


def parse_mentions(text: str, valid_ids: set[str]) -> list[str]:
    """폴백 1 — @멘션이 있으면 LLM을 건너뛴다."""
    seen: list[str] = []
    for m in _MENTION.findall(text):
        if m in valid_ids and m not in seen:
            seen.append(m)
    return seen


def _router_prompt(text: str, cat: dict[str, dict]) -> str:
    roster_lines = "\n".join(
        f"- {aid}: {a.get('role', aid)} — {str(a.get('goal', '')).strip()[:70]}"
        for aid, a in cat.items()
    )
    ctx = "\n".join(f"- {h}" for h in _hist()) or "(없음)"
    return f"""당신은 사내 메신저의 업무 라우터다. 사용자 지시를 읽고 담당 에이전트를 배정한다.

[에이전트 목록]
{roster_lines}

[최근 대화]
{ctx}

[사용자 지시]
{text}

[규칙]
- 단순 질문/단일 작업이면 agents에 1명만 넣는다.
- 여러 관점의 논의·결정이 필요하면 2~4명을 넣는다 (그러면 회의가 된다).
- {SECRETARY_ID}는 회의 시 자동 참석하므로 agents에 넣지 마라.
- 화면, UI, UX, 디자인, 레이아웃을 정하거나 고치는 안건이면 "design": true로 둔다.
  그러면 디자인 회의 패널이 자동 구성되므로 agents는 비워도 된다.
- agenda는 회의/작업 제목이다. 20자 이내 한국어 명사구로 쓴다.
- 판단이 불가능하면 agents를 빈 배열로 두고 ask에 되물을 질문을 넣는다.

[출력 — JSON만. 설명·마크다운 금지]
{{"agents": ["agent_id", ...], "agenda": "제목", "design": false, "ask": null}}"""


def _extract_json(raw: str) -> dict | None:
    m = re.search(r"\{.*\}", raw or "", re.S)
    if not m:
        return None
    try:
        d = json.loads(m.group(0))
        return d if isinstance(d, dict) else None
    except json.JSONDecodeError:
        return None


def route(text: str, llm_call: Callable[[str], str] | None = None) -> dict[str, Any]:
    """메시지 → {agents, agenda, design, ask}. ask가 있으면 실행하지 않고 되묻는다."""
    cat = _catalog()
    valid = set(cat)

    tags = _MENTION.findall(text)
    if INTERJECT_TAG in tags:  # @meeting — 진행 중인 회의에 의견 추가. 새 실행이 아니다
        note = _MENTION.sub("", text).strip()
        return {"agents": [], "agenda": "", "design": False, "ask": None, "interject": note}

    if DESIGN_TAG in tags:  # @design — 패널 고정, LLM 스킵
        agenda = _MENTION.sub("", text).strip() or "디자인 회의"
        return {"agents": list(DESIGN_PANEL), "agenda": trim(agenda), "design": True, "ask": None}

    mentioned = parse_mentions(text, valid)
    if mentioned:
        agenda = _MENTION.sub("", text).strip() or "지시"
        return {"agents": mentioned, "agenda": trim(agenda), "design": False, "ask": None}

    plain = _MENTION.sub("", text).strip()
    if DOCS_TAG in tags or is_notion_docs_request(plain):  # 노션 문서 작업 — 서기 관문, LLM 스킵
        return {"agents": [SECRETARY_ID], "agenda": trim(" ".join(plain.split()) or "노션 문서 편집안"),
                "design": False, "ask": None, "notion_docs": True}

    if llm_call is None:
        llm = get_llm(DEFAULT_MODEL)
        llm_call = lambda p: str(llm.call(p))  # noqa: E731

    try:
        parsed = _extract_json(llm_call(_router_prompt(text, cat)))
    except Exception as e:
        return {"agents": [], "agenda": "", "ask": f"라우터 오류: {e}. 누구에게 시킬지 @멘션으로 지정해 주세요."}

    agenda = trim(str((parsed or {}).get("agenda") or text))
    if (parsed or {}).get("design") is True:
        return {"agents": list(DESIGN_PANEL), "agenda": agenda, "design": True, "ask": None}

    # 쓰기 권한 에이전트(WRITER_IDS)는 @멘션으로만 부른다. 라우터 판단으로 레포에 파일을 쓰지 않게 한다
    agents = [a for a in (parsed or {}).get("agents", [])
              if a in valid and a != SECRETARY_ID and a not in MENTION_ONLY]
    if not agents:
        ask = (parsed or {}).get("ask") or "누구에게 시킬까요? @멘션으로 지정해 주세요."
        return {"agents": [], "agenda": "", "ask": ask}

    return {"agents": agents[:4], "agenda": agenda, "design": False, "ask": None, "routed": True}


# ── 부서 배정: 리더 자기 배정 + 회의 필요 판단 (docs/renewal.md 5-1) ──

def dept_discussion_enabled() -> bool:
    return os.environ.get("ORCH_DEPT_DISCUSS", "1") != "0"


def self_assign_enabled() -> bool:
    return os.environ.get("ORCH_SELF_ASSIGN", "1") != "0"


def dept_llm(_dept: Any = None) -> Callable[[str], str]:
    """부서 리더, 구성원, 결정안 호출. 테스트는 이 함수를 바꿔 끼운다.
    부서의 `model_tier`(high → Tier 1 `HIGH_PERF_MODEL`, default → Tier 2 `DEFAULT_MODEL`)를 따른다."""
    tier = getattr(_dept, "model_tier", "high")
    llm = get_llm(DEFAULT_MODEL if tier == "default" else HIGH_PERF_MODEL)
    return lambda p: str(llm.call(p))


def assign_departments(ws: Any, text: str, target: str | None, task: dict[str, Any] | None,
                       stats: dict[str, int] | None = None, candidates: list[str] | None = None) -> dict[str, Any]:
    """후보 부서 리더가 필요/불필요/모호와 주관/지원으로 답 → 모호하면 PM이 정함 → 그래도 안 되면 사람.
    candidates는 라우터가 고른 에이전트 id다. 그 부서 리더만 답한다(관문 결정 "후보 좁히기", 2026-12-13).
    후보가 부서로 이어지지 않으면 전 부서 리더가 답한다. PM은 전 부서 중에서 고를 수 있다.
    → {"plan": Plan} | {"human": item, "ask": str} | {"brief": str}"""
    from src.core import departments as DP
    from src.core import human as H
    depts = DP.load()
    cat = _catalog()
    roles = {i: cat[i].get("role", i) for i in cat}
    only = sorted({d.id for d in depts.values() if d.leader in (candidates or [])}) or None
    from src.core import project as PJ
    answers = DP.leader_answers(depts, roles, text, target, PJ.brief(ws), lambda d: dept_llm(d), parallel=PARALLEL,
                                stats=stats, only=only)
    chosen = DP.chosen(answers)
    why = DP.needs_pm(answers)
    by_pm = False
    if why:
        picked = DP.pm_decide(dept_llm(depts.get("planning")), depts, answers, text, why, stats)
        if picked is None:
            table = "\n".join(f"- {depts[a.dept].name}: {a.answer} ({a.reason})" for a in answers)
            item = H.ask(ws, "assignment", "부서 배정 확인", f"{why}. PM도 정하지 못했습니다.\n{table}",
                         [{"key": d.id, "label": d.name} for d in DP.assignable(depts)]
                         + [{"key": "free", "label": "여러 부서(메모에 부서 id를 쉼표로)"}],
                         task_id=(task or {}).get("task_id"), payload={"text": text})
            return {"human": item, "ask": f"어느 부서가 맡을지 정해 주세요: {why}"}
        chosen, by_pm = picked, True
        H.self_confirmed(ws, "assignment", "부서 배정(PM)", ", ".join(chosen), why, by="기획 리더(PM)",
                         task_id=(task or {}).get("task_id"), payload={"text": text})
    decided = [d.get("text", "") for d in (task or {}).get("decisions", [])]
    plan = DP.plan_run(answers, chosen, decided, text)
    if plan.mode == "brief":
        lines = "\n".join(f"- {d}" for d in decided[-8:])
        return {"brief": f"같은 작업에서 이미 결정된 안건입니다({plan.reason}). 다시 논의하려면 '재논의'를 붙여 주세요.\n{lines}"}
    plan.reason += " (PM이 배정)" if by_pm else ""
    return {"plan": plan, "depts": depts, "answers": answers}


def leaders_of(depts: dict[str, Any], dept_ids: list[str]) -> list[str]:
    return [depts[d].leader for d in dept_ids if d in depts and depts[d].leader]


# ── Crew 조립 (07 §5) ──

# 기본은 읽기 전용 — 회의는 논의지 실행이 아니다.
_DISCUSS_TOOLS = [list_directory, list_directory_recursive, read_file]

# 쓰기 권한은 명시적으로 준 에이전트만. 쓸 수 있는 경로는 워크스페이스 설정의 roots다
# (`config/workspaces.yaml`) — CLI CodegenCrew와 동일한 권한이다.
WRITER_IDS = {"codegen-developer"}
# 실행 부서(쓰기 권한). 라우터나 리더 자기 배정이 고르지 않고 @멘션으로만 부른다(docs/renewal.md 5-1)
MENTION_ONLY = WRITER_IDS | {"notion-editor"}

# 노션 도구는 노션 편집 에이전트에만 준다. 읽기와 쓰기(덧붙임, 블록 수정, 삽입, 하위 페이지) 모두.
# 블록 삭제는 주지 않는다 — 채팅 오타 한 번에 지식베이스가 지워지면 안 된다(삭제는 CLI `main.py notion delete`).
_NOTION_TOOLS = {"notion-editor": [read_notion_page, search_notion_blocks, append_to_notion_page,
                                        update_notion_block, insert_after_notion_block,
                                        create_notion_child_page]}


def agent_tools(aid: str, discuss_only: bool = False) -> list[Any]:
    """도구 레지스트리(5-8): 부서가 선언한 도구 이름 + 워크스페이스 정책 → 도구 객체.
    부서가 없는 에이전트는 읽기 도구. 실행 부서(@멘션 전용)는 쓰기, 노션 도구를 받는다."""
    from src.core import departments as DP
    from src.core.workspace import current
    from src.tools.web_tools import web_fetch, web_search
    registry_ = {"list_directory": list_directory, "list_directory_recursive": list_directory_recursive,
                 "read_file": read_file, "write_file": write_file, "web_search": web_search, "web_fetch": web_fetch}
    if aid in MENTION_ONLY:
        if discuss_only:  # 회의 발언에는 쓰기를 주지 않는다 — 다른 참석자가 웹에서 가져온 내용을 보는 자리다(5-8)
            return list(_DISCUSS_TOOLS) + ([read_notion_page, search_notion_blocks] if aid in _NOTION_TOOLS
                                           and current().notion_enabled else [])
        tools = _DISCUSS_TOOLS + ([write_file] if aid in WRITER_IDS and current().allows("file_write") else [])
        return tools + (_NOTION_TOOLS.get(aid, []) if current().notion_enabled else [])
    try:
        dep = DP.by_leader(DP.load()).get(aid)
    except Exception:
        dep = None
    names = DP.tool_names(dep, current(), aid)
    return [registry_[n] for n in names if n in registry_]


def _make_agent(spec: dict[str, Any], discuss_only: bool = False) -> Agent:
    aid = spec.get("agent_id", "")
    tools = agent_tools(aid, discuss_only)
    back = str(spec.get("backstory") or spec.get("role") or "").strip() or "전문가"
    if aid not in MENTION_ONLY:
        back += "\n\n" + CRITICAL  # 리더도 비판적 페르소나(5-3)
    return Agent(
        role=spec.get("role") or aid,
        goal=str(spec.get("goal") or "맡은 관점에서 안건을 검토한다").strip(),
        backstory=back,
        llm=get_llm(HIGH_PERF_MODEL),
        tools=tools,
        allow_delegation=False,
        verbose=True,
    )


def repo_hint() -> str:
    """현재 워크스페이스 설정의 대상 레포(키 → 절대 경로). 파일 도구에는 절대 경로를 쓰게 한다."""
    from src.core.workspace import current
    repos = current().repos
    if not repos:
        return "대상 레포 설정이 없다. 파일 경로는 절대 경로로 쓴다."
    return "레포 경로 — " + ", ".join(f"{k}: {p}" for k, p in repos.items()) + ". 파일 경로는 절대 경로로 쓴다."


def _task_for(aid: str, agent: Agent, agenda: str, instruction: str, ctx: str, first: bool = True,
              focus: str = "", solo: bool = False) -> Task:
    """쓰기 권한이 있는 에이전트에겐 '의견'이 아니라 '실행'을 시킨다.

    지시 원문(instruction)을 그대로 넣는다. agenda는 40자 제목이라 조건·제약이
    날아간다 — 제목과 지시를 겸하게 두면 에이전트가 뭘 하라는 건지 알 수 없다.
    """
    detail = f"[지시 원문]\n{instruction}\n" if instruction else ""
    if aid in WRITER_IDS:
        return Task(
            description=(
                f"[작업] {agenda}\n{detail}{ctx}\n"
                f"{repo_hint()}\n"
                f"1) list_directory/read_file로 대상 레포의 기존 구조와 컨벤션을 먼저 파악하라.\n"
                f"2) 기존 코드 스타일에 맞춰 write_file로 파일을 실제로 생성/수정하라.\n"
                f"의견만 내지 말고 반드시 write_file을 호출하라. "
                f"마지막에 생성·수정한 파일 경로 목록을 한국어로 보고하라."
            ),
            expected_output="생성·수정한 파일 경로 목록과 각 파일의 역할 요약",
            agent=agent,
        )
    if solo:  # 단독 작업은 의견이 아니라 지시한 산출물을 낸다(입장만 쓰고 끝나는 것을 막는다)
        return Task(
            description=(
                f"[작업] {agenda}\n{detail}{ctx}\n"
                f"당신은 '{agent.role}'로서 이 작업을 혼자 끝까지 수행한다. 다른 직군을 흉내내지 마라.\n"
                f"{repo_hint()}\n"
                f"1) 지시에 나온 파일은 read_file/list_directory로 직접 읽어 확인한다. 경로는 위 절대 경로를 붙여 쓴다.\n"
                f"2) 계획, 입장, 다음 단계 제안만 쓰고 끝내지 마라. 지시가 요구한 산출물(표, 숫자, 목록)을 이 답변 안에서 완성한다.\n"
                f"3) 확인한 사실에는 근거(파일 경로, URL)를, 확인 못 한 값에는 '가정'을 붙인다.\n"
                f"한국어로 답하고, 마크다운 제목(#)은 쓰지 말고 굵은 글씨, 불릿, 표로 구조화하라."
            ),
            expected_output="지시가 요구한 산출물 자체(표, 숫자, 목록)와 근거. 계획이나 입장 표명만으로는 안 된다",
            agent=agent,
        )
    # 순차 릴레이라 앞 발언이 context로 들어온다. 지시가 모두 같으면 뒤 발언자가
    # 앞 발언을 그대로 고쳐 쓴다 — 회의가 아니라 에코가 된다.
    turn = (
        "먼저 발언한다. 안건에 대한 당신의 입장을 세우라.\n"
        if first
        else (
            "앞선 참석자들의 발언이 맥락으로 주어진다.\n"
            "- 이미 나온 논거를 다시 쓰지 마라. 요약도 하지 마라.\n"
            "- 동의/반박을 먼저 한 줄로 밝히고, 당신 역할에서만 나올 수 있는 논점을 더하라.\n"
        )
    )
    return Task(
        description=(
            f"[안건] {agenda}\n{detail}{ctx}\n"
            f"당신은 '{agent.role}'로서 발언한다. 다른 직군을 흉내내지 마라.\n"
            + (f"[이번 회의에서 당신이 맡은 관점] {focus}\n" if focus else "")
            + f"{turn}"
            f"필요하면 read_file/list_directory로 레포를 직접 확인하라. 한국어로 답하라.\n"
            f"마크다운 제목(#)은 쓰지 말고 굵은 글씨와 불릿으로만 구조화하라."
        ),
        expected_output="입장과 근거가 담긴 의견 (앞 발언과 중복 없이)",
        agent=agent,
    )


def build_crew(
    agent_ids: list[str], agenda: str, instruction: str = "", context: str = "", design: bool = False
) -> tuple[Crew, bool]:
    """참석자 2명+ → 서기 Task를 마지막에 붙인다. 반환: (crew, is_meeting)

    design=True면 agent_ids를 무시하고 DESIGN_PANEL을 그 순서대로 쓴다.
    지시 채팅의 회의는 이 한 바퀴 릴레이 대신 run_meeting(라운드 회의)을 쓴다.
    이 함수의 회의 경로는 한 바퀴 Crew가 필요한 호출(테스트 등)을 위해 남겨 둔다.
    """
    if design:
        agent_ids = list(DESIGN_PANEL)
    cat = _catalog()
    member_ids = [i for i in agent_ids if i in cat]
    members = [_make_agent(cat[i]) for i in member_ids]
    if not members:
        raise ValueError(f"유효한 에이전트 없음: {agent_ids}")

    is_meeting = len(members) >= 2
    ctx = f"\n[참고 맥락]\n{context}\n" if context else ""

    tasks = [
        _task_for(aid, m, agenda, instruction, ctx, first=(i == 0),
                  focus=DESIGN_PANEL.get(aid, "") if design else "", solo=not is_meeting)
        for i, (aid, m) in enumerate(zip(member_ids, members))
    ]

    if not is_meeting:
        return Crew(agents=members, tasks=tasks, process=Process.sequential, verbose=True), False

    secretary = _make_agent(cat[SECRETARY_ID])
    tasks.append(
        Task(
            description=(
                f"[안건] {agenda}\n"
                + (f"[디자인 회의 서기] {DESIGN_SECRETARY_FOCUS}\n"
                   f"## 관점별 요약에는 참석자마다 한 줄씩, 그 사람이 낸 제안과 우려를 적어라.\n"
                   if design else "")
                + f"위 참석자들의 논의에서 결정사항·미결·액션아이템을 추출하라.\n"
                f"논의에 없는 내용을 지어내지 마라. 한국어로 작성하라."
            ),
            expected_output=("## 관점별 요약 / ## 결정사항 / ## 미결 / ## 액션아이템 4개 섹션의 마크다운"
                             if design else "## 결정사항 / ## 미결 / ## 액션아이템 3개 섹션의 마크다운"),
            agent=secretary,
            context=list(tasks),
        )
    )
    return Crew(agents=members + [secretary], tasks=tasks, process=Process.sequential, verbose=True), True


# ── 라운드 회의 (07 §5-3) ──
# 진행은 코드 규칙이 맡고, 로컬 모델은 발언과 쟁점 정리만 한다. LLM 진행자는 두지 않는다
# (로컬 모델의 진행 판단이 흔들리면 같은 말이 되풀이된다).
#   R1 독립 발언(서로 못 봄) → 서기 쟁점 추출 → R2 교차 토론(전원) → 서기 쟁점 추출
#   → 쟁점이 남고 상한 미만이면 R3(쟁점 관련자만) → 서기 최종 정리
# 병렬은 속도 설정일 뿐이다. MEETING_PARALLEL=1(순차)이어도 R1에는 남의 발언을 넘기지
# 않으므로 '서로 안 보고 낸 의견'이라는 성격은 같다. OLLAMA_NUM_PARALLEL에 맞춰 올린다.

def _env_int(name: str, default: int) -> int:
    try:
        return max(1, int(os.environ.get(name, default)))
    except ValueError:
        return default


# 상한: 5라운드 또는 20분 중 먼저 닿는 쪽(docs/renewal.md 5-4). 20분은 고정 최대값이라 환경변수로 줄이기만 한다.
# 20분에는 회의 시작 때 전체 팔로업, 라운드, 쟁점 정리, 서기 정리가 모두 들어간다.
# 노션 사전 검토, 배정, 대기열 대기는 넣지 않는다.
ROUND_CAP = 5
TIME_CAP_SEC = 20 * 60
MAX_ROUNDS = min(ROUND_CAP, _env_int("MEETING_MAX_ROUNDS", ROUND_CAP))
PARALLEL = _env_int("MEETING_PARALLEL", 1)
TIME_LIMIT_SEC = min(TIME_CAP_SEC, _env_int("MEETING_TIME_LIMIT_SEC", TIME_CAP_SEC))
CLOSE_RESERVE_SEC = 180  # 서기 정리 몫으로 먼저 떼어 두는 시간(9장 시작값)
CTX_CLIP = 600  # 다른 참석자에게 넘길 때 발언 1건의 길이 상한. 전문은 회의록에 남는다
FINAL_CLIP = 900  # 서기 최종 정리에 넘길 때의 상한
ROUND_CHARS = {1: 900, 2: 600, 3: 400, 4: 300, 5: 250}  # 라운드별 발언 길이 지시
ROUND_KIND = {1: "독립 발언", 2: "교차 토론", 3: "쟁점 토론", 4: "쟁점 좁히기", 5: "최종 입장"}
TIMEOUT_TEXT = "시간 초과로 발언 없음"
INTERJECT_TAG = "meeting"

_meeting_lock = threading.Lock()
_active_meeting: str | None = None
_notes: dict[str, list[str]] = {}


def interject(note: str) -> str | None:
    """진행 중인 회의에 사용자 의견을 넣는다. 반환: 회의 run_id, 회의가 없으면 None."""
    with _meeting_lock:
        if _active_meeting is None:
            return None
        _notes[_active_meeting].append(note)
        return _active_meeting


def _take_notes(run_id: str) -> list[str]:
    with _meeting_lock:
        taken, _notes[run_id] = _notes.get(run_id, []), []
        return taken


@dataclass
class Utterance:
    round: int
    agent_id: str
    role: str
    text: str = ""
    error: str | None = None


@dataclass
class RoundLog:
    round: int
    kind: str
    speakers: list[str]
    notes: list[str] = field(default_factory=list)
    agreed: list[str] = field(default_factory=list)
    issues: list[dict[str, Any]] = field(default_factory=list)


def clip(s: str, n: int = CTX_CLIP) -> str:
    s = (s or "").strip()
    return s if len(s) <= n else s[:n].rstrip() + " …(이하 생략)"


def _round_prompt(round_no: int, role: str, agenda: str, instruction: str, focus: str,
                  prior: list[Utterance], issues: list[dict[str, Any]], notes: list[str],
                  context: str = "") -> str:
    parts = [f"[안건] {agenda}"]
    if instruction:
        parts.append(f"[지시 원문]\n{instruction}")
    if context:
        parts.append(context)
    if notes:
        parts.append("[사용자 의견 — 회의 중 추가됨. 반드시 반영하라]\n" + "\n".join(f"- {n}" for n in notes))
    parts.append(f"당신은 '{role}'로서 발언한다. 다른 직군을 흉내내지 마라.")
    parts.append(CRITICAL)  # 같은 모델이라 의견이 비슷해지는 것을 막는다(5-3, 2026-12-13 사용자 결정)
    if focus:
        parts.append(f"[이번 회의에서 당신이 맡은 관점] {focus}")
    if round_no == 1:
        parts.append("[1라운드 · 독립 발언] 다른 참석자의 의견은 아직 모른다. 안건에 대한 당신의 입장과 근거를 세우라.")
    else:
        said = [f"- {u.role}: {clip(u.text)}" for u in prior if u.text]
        parts.append("[지난 라운드 발언]\n" + ("\n\n".join(said) or "(없음)"))
        if issues:
            parts.append("[서기가 정리한 쟁점]\n" + "\n".join(f"- {i['topic']}" for i in issues))
        if round_no == 2:
            parts.append("[2라운드 · 교차 토론] 쟁점마다 동의 또는 반박을 먼저 한 줄로 밝히고, "
                         "당신 역할에서만 나올 근거를 더하라. 남의 발언을 요약하거나 되풀이하지 마라.")
        elif round_no == 3:
            parts.append("[3라운드 · 쟁점 토론] 남은 쟁점마다 최종 입장을 밝혀라: "
                         "수용 / 조건부 수용(조건을 적는다) / 반대(대안을 적는다).")
        elif round_no == 4:
            parts.append("[4라운드 · 쟁점 좁히기] 남은 쟁점마다 상대 안에서 받아들일 수 있는 부분과 "
                         "끝까지 남는 차이 한 가지만 적어라. 새 쟁점을 만들지 마라.")
        else:
            parts.append("[5라운드 · 최종 입장] 마지막 발언이다. 쟁점마다 수용 / 조건부 수용 / 반대 중 하나와 "
                         "이유 한 줄만 적어라. 합의되지 않은 쟁점은 결정 부서에 위임된다.")
    parts.append(f"{ROUND_CHARS.get(round_no, 600)}자 이내, 한국어. 마크다운 제목(#) 없이 굵은 글씨와 불릿만 쓴다. "
                 f"필요하면 read_file/list_directory로 레포를 직접 확인하라.")
    return "\n\n".join(parts)


def _issues_prompt(agenda: str, utts: list[Utterance], members: dict[str, str]) -> str:
    roster = "\n".join(f"- {aid}: {role}" for aid, role in members.items())
    said = "\n\n".join(f"[{u.agent_id}] {clip(u.text, FINAL_CLIP)}" for u in utts if u.text)
    return f"""당신은 회의 서기다. 이번 라운드 발언에서 합의된 것과 쟁점을 뽑는다.

[안건] {agenda}

[참석자]
{roster}

[이번 라운드 발언]
{said}

[규칙]
- 쟁점은 참석자 의견이 갈렸거나 결론이 나지 않은 것만 넣는다. 최대 3개.
- 쟁점마다 그 쟁점에 의견을 낸 참석자 id를 agents에 넣는다(위 목록의 id만).
- 발언에 없는 내용을 지어내지 마라.

[출력 — JSON만. 설명·마크다운 금지]
{{"agreed": ["합의 1", ...], "issues": [{{"topic": "쟁점", "agents": ["agent_id", ...]}}]}}"""


def parse_issues(raw: str, valid: set[str]) -> tuple[list[str], list[dict[str, Any]]]:
    """서기 응답 → (합의, 쟁점). 파싱 실패는 '쟁점 없음'으로 본다 — 회의가 끝없이 돌지 않게."""
    d = _extract_json(raw) or {}
    agreed = [str(a).strip() for a in d.get("agreed", []) if str(a).strip()] if isinstance(d.get("agreed"), list) else []
    issues = []
    for it in d.get("issues", []) if isinstance(d.get("issues"), list) else []:
        if not isinstance(it, dict) or not str(it.get("topic", "")).strip():
            continue
        agents = [a for a in it.get("agents", []) if a in valid] if isinstance(it.get("agents"), list) else []
        issues.append({"topic": str(it["topic"]).strip(), "agents": agents})
    return agreed[:10], issues[:3]


def _final_prompt(agenda: str, design: bool, utts: list[Utterance], logs: list[RoundLog],
                  context: str = "") -> str:
    body = []
    for lg in logs:
        body.append(f"[{lg.round}라운드 · {lg.kind}]")
        body += [f"- {u.role}: {clip(u.text, FINAL_CLIP)}" for u in utts if u.round == lg.round and u.text]
        if lg.notes:
            body += [f"- (사용자 의견) {n}" for n in lg.notes]
    open_issues = logs[-1].issues if logs else []
    return (
        f"[안건] {agenda}\n"
        + (f"[디자인 회의 서기] {DESIGN_SECRETARY_FOCUS}\n"
           f"## 관점별 요약에는 참석자마다 한 줄씩, 그 사람이 낸 제안과 우려를 적어라.\n" if design else "")
        + (f"\n{context}\n" if context else "")
        + "\n[회의 발언]\n" + "\n".join(body)
        + ("\n\n[마지막까지 남은 쟁점]\n" + "\n".join(f"- {i['topic']}" for i in open_issues) if open_issues else "")
        + "\n\n위 라운드 회의에서 결정사항·미결·액션아이템을 정리하라. 라운드를 거치며 바뀐 입장은 마지막 입장을 따른다. "
          "끝까지 합의되지 않은 쟁점은 미결에 넣는다. 논의에 없는 내용을 지어내지 마라. 한국어로 작성하라."
        + (" 노션 사전 검토 자료의 기존 결정과 달라진 결정은 결정사항에 '변경'이라고 밝혀라." if context else "")
    )


def _speak_with_crewai(cat: dict[str, dict[str, Any]]) -> Callable[[str, str, str], str]:
    def speak(aid: str, description: str, expected: str) -> str:
        agent = _make_agent(cat[aid], discuss_only=True)
        task = Task(description=description, expected_output=expected, agent=agent)
        return str(Crew(agents=[agent], tasks=[task], process=Process.sequential, verbose=True).kickoff()).strip()
    return speak


def run_meeting(
    run_id: str,
    agent_ids: list[str],
    agenda: str,
    instruction: str = "",
    design: bool = False,
    *,
    context: str = "",
    speak: Callable[[str, str, str], str] | None = None,
    extract: Callable[[str], str] | None = None,
    emit: Callable[..., None] | None = None,
    max_rounds: int = MAX_ROUNDS,
    parallel: int = PARALLEL,
    time_limit: float = TIME_LIMIT_SEC,
    clock: Callable[[], float] = time.monotonic,
) -> dict[str, Any]:
    """라운드 회의 1건. 반환: {utterances, rounds, decisions}.

    speak(agent_id, description, expected) / extract(prompt)는 바꿔 끼울 수 있다
    (기본: 로컬 모델 CrewAI 발언 / 로컬 모델 직접 호출). 테스트는 스텁을 넣는다.
    """
    global _active_meeting
    from src.core.workspace import bind
    if design:
        agent_ids = list(DESIGN_PANEL)
    cat = _catalog()
    ids = [i for i in agent_ids if i in cat and i != SECRETARY_ID]
    if len(ids) < 2:
        raise ValueError(f"회의는 참석자 2명 이상이어야 한다: {agent_ids}")
    roles = {i: cat[i].get("role", i) for i in ids}
    speak = speak or _speak_with_crewai(cat)
    if extract is None:
        llm = get_llm(HIGH_PERF_MODEL)
        extract = lambda p: str(llm.call(p))  # noqa: E731
    emit = emit or (lambda *a, **k: None)
    focus = {i: (DESIGN_PANEL.get(i, "") if design else "") for i in ids}

    with _meeting_lock:
        _active_meeting = run_id
        _notes[run_id] = []

    utts: list[Utterance] = []
    logs: list[RoundLog] = []
    t0 = clock()
    limit = min(float(time_limit), float(TIME_CAP_SEC))
    reserve = min(float(CLOSE_RESERVE_SEC), limit / 4)

    def remaining() -> float:
        return limit - (clock() - t0)

    def timed(fn: Callable[[], str], budget: float) -> str:
        """남은 시간 안에서만 기다린다. 넘으면 TimeoutError. 로컬 모델 호출은 끊을 수 없어 뒤에서 끝난다."""
        if budget <= 0:
            raise TimeoutError("남은 시간 없음")
        ex = ThreadPoolExecutor(max_workers=1, thread_name_prefix="speak")
        fut = ex.submit(bind(fn))  # 남아 도는 스레드도 이 실행의 워크스페이스로 돈다
        try:
            return fut.result(timeout=budget)
        except FuturesTimeout:
            if not fut.done():
                raise TimeoutError(f"{int(budget)}초 안에 끝나지 않음") from None
            # 호출 자체가 TimeoutError를 냈다(소켓, 모델 타임아웃) — 시간 상한이 아니라 실패다
            raise RuntimeError(f"호출 오류: {fut.exception()}") from None
        finally:
            ex.shutdown(wait=False)

    issues: list[dict[str, Any]] = []
    prior: list[Utterance] = []
    stop_reason = ""
    last_round_sec = 0.0
    try:
        for r in range(1, max(1, min(max_rounds, ROUND_CAP)) + 1):
            if r >= 3 and not issues:
                break
            # 정리 시간을 떼어 두고, 지난 라운드만큼 남지 않았으면 다음 라운드를 열지 않는다
            if r > 1 and remaining() - reserve < max(last_round_sec, 1.0):
                stop_reason = f"시간 상한({int(limit // 60)}분)"
                emit("meeting.notice", text=f"{stop_reason}에 닿기 전에 정리로 넘어갑니다"
                     f"(남은 {max(0, int(remaining() // 60))}분, 정리 몫 {int(reserve // 60)}분).")
                break
            related = {a for i in issues for a in i["agents"]}
            speakers = ids if r < 3 else ([i for i in ids if i in related] or ids)
            notes = _take_notes(run_id)
            log = RoundLog(r, ROUND_KIND[r], speakers, notes)
            emit("meeting.round", text=f"{r}라운드 {ROUND_KIND[r]} — {', '.join(roles[i] for i in speakers)}"
                 + (f" (사용자 의견 {len(notes)}건 반영)" if notes else "")
                 + f" · 남은 시간 {max(0, int(remaining() // 60))}분")
            r_start = clock()

            def one(aid: str, r: int = r, notes: list[str] = notes) -> Utterance:
                if r == 1 and aid in WRITER_IDS:  # 코드젠은 1라운드에서 실행을 맡는다(기존 회의와 같다)
                    t = _task_for(aid, _make_agent(cat[aid]), agenda, instruction,
                                  f"\n{context}\n" if context else "", focus=focus[aid])
                    desc, expected = t.description, t.expected_output
                else:
                    desc = _round_prompt(r, roles[aid], agenda, instruction, focus[aid], prior, issues, notes,
                                         context)
                    expected = "입장과 근거 (지난 라운드와 중복 없이)"
                try:
                    text = timed(lambda: speak(aid, desc, expected), remaining() - reserve)
                    return Utterance(r, aid, roles[aid], text)
                except TimeoutError as e:
                    emit("meeting.notice", text=f"{roles[aid]}: {TIMEOUT_TEXT} ({e})")
                    return Utterance(r, aid, roles[aid], "", f"{TIMEOUT_TEXT}: {e}")
                except Exception as e:  # 한 사람이 실패해도 회의는 이어 간다
                    emit("agent.error", agent=roles[aid], error=f"{r}라운드 발언 실패: {e}")
                    return Utterance(r, aid, roles[aid], "", str(e))

            with ThreadPoolExecutor(max_workers=max(1, parallel), thread_name_prefix="meeting") as ex:
                round_utts = list(ex.map(bind(one), speakers))  # 순서는 speakers 순서로 유지된다
            utts += round_utts
            if not any(u.text for u in round_utts):
                if all((u.error or "").startswith(TIMEOUT_TEXT) for u in round_utts):
                    log.issues = issues  # 열린 쟁점을 잃지 않는다
                    logs.append(log)
                    stop_reason = f"시간 상한({int(limit // 60)}분)"
                    break
                raise RuntimeError(f"{r}라운드 발언이 모두 실패했습니다: {round_utts[0].error}")
            prior = [u for u in round_utts if u.text]

            if r < max_rounds and remaining() > reserve:
                try:
                    raw = timed(lambda: extract(_issues_prompt(agenda, prior, roles)), remaining() - reserve)
                    log.agreed, issues = parse_issues(raw, set(ids))
                except Exception as e:
                    emit("meeting.notice", text=f"쟁점 정리에 실패해 쟁점 없음으로 봅니다: {e}")
                    log.agreed, issues = [], []
                log.issues = issues
                emit("meeting.issues", text=(
                    f"{r}라운드 정리 — 합의 {len(log.agreed)}건, 쟁점 {len(issues)}건"
                    + "".join(f"\n· 쟁점: {i['topic']}" for i in issues)))
            else:  # 마지막 라운드는 쟁점 정리를 하지 않는다. 남은 쟁점은 직전 정리 그대로 넘긴다
                log.issues = issues
            logs.append(log)
            last_round_sec = clock() - r_start
        else:
            if issues and len(logs) >= min(max_rounds, ROUND_CAP):
                stop_reason = f"라운드 상한({min(max_rounds, ROUND_CAP)}라운드)"

        open_issues = logs[-1].issues if logs else []
        try:
            final = timed(lambda: speak(
                SECRETARY_ID, _final_prompt(agenda, design, utts, logs, context),
                "## 관점별 요약 / ## 결정사항 / ## 미결 / ## 액션아이템 4개 섹션의 마크다운" if design
                else "## 결정사항 / ## 미결 / ## 액션아이템 3개 섹션의 마크다운",
            ), max(remaining(), 1.0))
        except Exception as e:  # 서기 정리가 시간 안에 안 끝나면 코드가 최소 위임 보고서를 만든다
            emit("meeting.notice", text=f"서기 정리가 끝나지 않아 최소 위임 보고서로 대신합니다: {e}")
            final = minimal_report(agenda, logs, open_issues, stop_reason or "서기 정리 실패")
        if stop_reason and open_issues and "위임" not in final:
            final = final.rstrip() + "\n\n" + minimal_report(agenda, logs, open_issues, stop_reason)
    finally:
        with _meeting_lock:
            _active_meeting = None
            _notes.pop(run_id, None)
    return {"utterances": utts, "rounds": logs, "decisions": final, "agent_ids": ids,
            "elapsed_sec": round(clock() - t0, 1), "stop_reason": stop_reason,
            "open_issues": logs[-1].issues if logs else []}


def minimal_report(agenda: str, logs: list[RoundLog], open_issues: list[dict[str, Any]], reason: str) -> str:
    """위임 보고서 최소형(5-4). 모델 없이 쟁점 정리 결과만으로 만든다. 원문은 회의록에 있다."""
    agreed = [a for lg in logs for a in lg.agreed]
    lines = [f"## 위임 보고서 ({reason})", "", f"- 목표: {agenda}"]
    lines += ["", "### 합의된 것"] + ([f"- {a}" for a in agreed[-8:]] or ["- 없음"])
    lines += ["", "### 남은 쟁점"] + ([f"- {i['topic']} (의견: {', '.join(i['agents']) or '-'})" for i in open_issues]
                                    or ["- 없음"])
    lines += ["", "### 필요한 결정", "- 남은 쟁점마다 결정 부서(개발: 아키텍처, 그 밖: 기획)의 결정안과 사람 컨펌",
              "", "### 근거", f"- 회의록 라운드 1~{logs[-1].round if logs else 0}"]
    return "\n".join(lines)


def build_round_transcript(agenda: str, meeting: dict[str, Any]) -> str:
    """라운드 회의록. LLM 안 쓴다 — 발언 원문 무절단 (D8)."""
    cat = _catalog()
    roles = [cat[i].get("role", i) for i in meeting["agent_ids"]]
    lines = [f"# {agenda}", "", f"- **일시**: {datetime.now():%Y-%m-%d %H:%M}",
             f"- **참석자**: {', '.join(roles)}", f"- **진행**: 라운드 {len(meeting['rounds'])}회", "", "## 진행 경과", ""]
    for lg in meeting["rounds"]:
        lines.append(f"- {lg.round}라운드 {lg.kind}: {', '.join(cat[i].get('role', i) for i in lg.speakers)}")
        lines += [f"  - 사용자 의견: {n}" for n in lg.notes]
        lines += [f"  - 쟁점: {i['topic']}" for i in lg.issues]
    refs = meeting.get("notion_review")
    if refs is not None:
        lines += ["", "## 참고한 노션 자료 (사전 검토)", ""]
        if getattr(refs, "base_location", ""):
            lines.append(f"- 기록 위치: {refs.base_location}")
        lines += [f"- {h.title} ({h.location})" for h in getattr(refs, "hits", [])] or ["- 관련된 기존 자료 없음"]
    lines += ["", "## 발언 전문", ""]
    for lg in meeting["rounds"]:
        lines += [f"## {lg.round}라운드 · {lg.kind}", ""]
        for u in meeting["utterances"]:
            if u.round == lg.round:
                lines += ["---", "", f"### {u.role}", "",
                          _demote(u.text) if u.text else f"_(발언 실패: {u.error})_", ""]
    lines += ["---", "", "## 서기 정리", "", _demote(str(meeting["decisions"]).strip()), ""]
    return "\n".join(lines)


# ── 회의록 조립 (07 §6) — LLM 안 쓴다. task 출력 원문 = 속기록 (D8 무절단) ──


_MD_HEADING = re.compile(r"^(#{1,6})\s", re.M)


def _demote(md: str) -> str:
    """발언 본문의 제목을 h4 이하로 낮춘다.

    화자를 '### 이름'으로 찍는데 본문에도 '###'가 있으면 화자 구분이 묻힌다.
    실제로 회의록에서 화자 3명이 헤딩 11개에 섞여 읽을 수 없었다.
    """
    return _MD_HEADING.sub(lambda m: "#" * min(6, max(4, len(m.group(1)) + 1)) + " ", md)


def build_transcript(agenda: str, agent_ids: list[str], crew_output: Any) -> str:
    cat = _catalog()
    roles = [cat[i].get("role", i) for i in agent_ids if i in cat]
    outs = list(getattr(crew_output, "tasks_output", []) or [])

    lines = [
        f"# {agenda}",
        "",
        f"- **일시**: {datetime.now():%Y-%m-%d %H:%M}",
        f"- **참석자**: {', '.join(roles)}",
        "",
        "## 발언 전문",
        "",
    ]
    for i, out in enumerate(outs):
        speaker = getattr(getattr(out, "agent", None), "role", None) or (
            roles[i] if i < len(roles) else "서기관리 에이전트"
        )
        raw = getattr(out, "raw", None) or str(out)
        lines += ["---", "", f"### {speaker}", "", _demote(raw.strip()), ""]
    return "\n".join(lines)


# ── 실행 (07 §7) ──


def _target_llm() -> Callable[[str], str] | None:
    """대상 판별의 마지막 단계(로컬 모델). ORCH_TARGET_LLM=0이면 끈다(테스트, 빠른 응답)."""
    if os.getenv("ORCH_TARGET_LLM", "1").strip().lower() in ("0", "false", "no", "off"):
        return None
    llm = get_llm(DEFAULT_MODEL)
    return lambda p: str(llm.call(p))


def _options_for_tasks(cands: list[dict[str, Any]]) -> list[dict[str, str]]:
    return ([{"key": c["task_id"], "label": f"이어 하기: {c.get('title')} (대상 {c.get('target') or '없음'})"}
             for c in cands[:5]] + [{"key": "new", "label": "새 작업으로 시작"}])


def dispatch(text: str, on_event: Callable[[str, dict], None] | None = None, task_id: str | None = None,
             target_llm: Callable[[str], str] | None | bool = True, confirmed_target: bool = False) -> dict[str, Any]:
    """메시지 → {run_id, agents, agenda, run} 또는 {ask}. run()은 runner가 워커에서 호출.

    리뉴얼 흐름(docs/renewal.md 5-1): 대상 판별 → 작업 구분 → 담당 배정 → 오케스트 배정 기록과 브리핑
    → 실행 → 끝난 직후 팔로업. 사람이 정해야 하면 사람 확인 항목(내 할 일 탭)을 만들고 멈춘다."""
    from src.core import context as C
    from src.core import human as H
    from src.core import target as TG
    from src.core import tasks as TK
    from src.core.workspace import active, registry, run_scope

    tags = _MENTION.findall(text)
    if INTERJECT_TAG in tags:  # @meeting — 진행 중인 회의에 의견 추가. 대상, 작업 판별 없이 바로 넣는다
        note = _MENTION.sub("", text).strip()
        if not note:
            return {"ask": "회의에 보탤 의견을 @meeting 뒤에 써 주세요."}
        rid = interject(note)
        if rid is None:
            return {"ask": "진행 중인 회의가 없습니다. 회의가 열린 뒤 @meeting으로 의견을 보내 주세요."}
        return {"interjected": rid, "note": note}

    # 1) 대상 판별 — 워크스페이스는 대상 레포 경로로 코드가 정한다
    llm_t = _target_llm() if target_llm is True else (target_llm or None)
    tg = TG.detect(text, llm_call=llm_t)
    reg = registry()
    if tg.status == "ask":
        cands = tg.candidates
        wss = {c.get("workspace") for c in cands if c.get("workspace")}
        # 한 워크스페이스 안의 레포 둘 이상으로 갈리면 카드로 묻는다. 워크스페이스 자체가 불확실하면 저장하지 않는다
        if len(wss) == 1 and len(cands) >= 2 and all(c.get("repo") for c in cands):
            ws = reg.get(next(iter(wss)))
            item = H.ask(ws, "target", "대상 확인", tg.reason,
                         [{"key": c["repo"], "label": f"{c['repo']} ({c.get('source')})"} for c in cands],
                         payload={"text": text})
            return {"ask": f"대상을 정해 주세요: {tg.reason}", "human": item["id"]}
        # 워크스페이스조차 모르면 지시 원문을 어느 워크스페이스 저장소에도 남기지 않는다(누출 방지)
        return {"ask": tg.reason + (" 후보: " + ", ".join(
            f"{c.get('workspace')}/{c.get('repo') or '-'}" for c in cands) if cands else "")}
    ws = reg.get(tg.workspace)

    with active(ws):
        # 자체 확정 끈 워크스페이스는 명시 태그가 아니면 대상을 사람에게 확인받는다(5-5)
        if tg.source not in ("tag", "none") and not ws.allows("self_confirm") and not confirmed_target:
            item = H.ask(ws, "target", "대상 확인", f"코드가 대상을 `{tg.label}`(으)로 판별했습니다({tg.reason}). "
                         "이 워크스페이스는 자체 확정을 끄고 있습니다.",
                         [{"key": tg.label or "none", "label": f"{tg.label}로 진행"},
                          {"key": "cancel", "label": "취소"}], payload={"text": text, "confirmed_target": True})
            return {"ask": f"대상 확인이 필요합니다: {tg.label}", "human": item["id"]}

        decision = route(text)
        if decision["ask"]:
            return {"ask": decision["ask"]}
        if decision.get("notion_docs") and not ws.notion_enabled:
            return {"ask": f"{ws.id} 워크스페이스는 노션을 쓰지 않습니다. 노션 문서 작업은 할 수 없습니다."}

        agent_ids, agenda, design = decision["agents"], decision["agenda"], decision.get("design", False)
        instruction = _MENTION.sub("", text).strip()  # 멘션만 뺀 지시 원문 — 절단하지 않는다

        # 2) 작업 구분
        cls = (TK.Classification("new", reason="사람이 새 작업으로 정함") if task_id == "new"
               else TK.classify(ws, text, tg.label, selected=task_id))
        if cls.kind == "ask":
            item = H.ask(ws, "task", "작업 연결 확인", cls.reason, _options_for_tasks(cls.candidates),
                         refs=[f"task:{c['task_id']}" for c in cls.candidates], payload={"text": text})
            return {"ask": f"어느 작업에 이어 할지 정해 주세요: {cls.reason}", "human": item["id"]}
        if cls.kind == "new":
            task = TK.create(ws, agenda, target=tg.label, kind="개발" if tg.repo else "구상")
        else:
            task = cls.task
            if cls.self_confirmed:
                H.self_confirmed(ws, "task", "작업 연결", task["task_id"], cls.reason, by="작업 레지스트리(코드)",
                                 task_id=task["task_id"], payload={"text": text})
        if tg.source in ("path", "name", "model", "notion"):
            H.self_confirmed(ws, "target", "대상 판별", tg.label or "없음", tg.reason, by="대상 판별(코드)",
                             task_id=task["task_id"], payload={"text": text})

        # 2-1) 담당 배정(5-1): 라우터가 고른 경우에만 리더 자기 배정으로 다시 정한다. @멘션, @design, @docs는 그대로.
        # 모델 호출이 많아 요청 스레드가 아니라 실행 큐 안(방)에서 한다 — 진행 중인 회의와 Ollama를 다투지 않는다
        if decision.get("routed") and self_assign_enabled():
            decision = {**decision, "self_assign": True, "text": text, "target": tg.label}

        # 2-2) 기록 대조로 방향 확인을 기다리는 대상, 부서면 그 실행만 멈춘다(5-6). 다른 실행은 계속된다
        from src.core import decisions as DC
        held = DC.holding_direction(ws, tg.label, _dept_ids(agent_ids))
        if held:
            DC.hold(ws, held["id"], text)
            return {"ask": f"같은 대상의 방향성 확인을 기다리는 중이라 이 지시를 멈춰 두었습니다. "
                           f"내 할 일에서 '{held['title']}'에 답하면 이어서 실행합니다.", "human": held["id"]}

        # 3) 작업 문서 위치(5-2) — 신규 작업은 기다리지 않고 로컬에 쓰며 진행한다
        local_only = is_local_only(text)
        if not task.get("doc_location"):
            loc = C.resolve_doc_location(ws, task, local_only=local_only)
            if loc["status"] == "ask":
                H.ask(ws, "doc_location", "노션 문서 위치 확인", loc["reason"],
                      [{"key": "local", "label": "로컬만 유지"}, {"key": "default", "label": "규칙의 위치로 등록 후 진행"}],
                      task_id=task["task_id"])
            task = TK.update(ws, task["task_id"], doc_location=loc)
            if loc["status"] == "ok":
                H.self_confirmed(ws, "doc_location", "노션 문서 위치", ", ".join(loc["pages"].values()), loc["reason"],
                                 by="문서 위치 규칙(코드)", task_id=task["task_id"])

    mode = ("notion_docs" if decision.get("notion_docs") else "design" if design else
            "assign" if decision.get("self_assign") else
            "parallel_solo" if decision.get("plan_mode") == "parallel_solo" else
            ("meeting" if len(agent_ids) >= 2 else "solo"))
    run_id = f"chat_{datetime.now():%Y%m%d_%H%M%S}_{uuid.uuid4().hex[:6]}"
    TK.append(ws, task["task_id"], "runs", {"run_id": run_id, "agenda": agenda, "agents": agent_ids, "mode": mode})
    _hist_append(ws, f"사용자: {text}")

    def _run() -> Any:
        with run_scope(ws):
            return _execute(ws, task["task_id"], run_id, agent_ids, agenda, instruction, design, mode,
                            local_only, on_event, decision)

    return {"run_id": run_id, "agents": agent_ids, "agenda": agenda, "design": design,
            "notion_docs": bool(decision.get("notion_docs")), "run": _run, "task_id": task["task_id"],
            "workspace": ws.id, "target": tg.label, "task_kind": cls.kind}


def register_human_handlers(submit: Callable[[dict[str, Any]], Any],
                            on_event: Callable[[str, dict], None] | None = None) -> None:
    """사람 확인 항목에 답하면 다음 단계를 잇는다. submit(d)는 dispatch 결과를 실행 큐에 넣는다(server.py)."""
    from src.core import human as H
    from src.core import tasks as TK
    from src.core.context import DEFAULT_DOC_PAGES
    from src.core.workspace import registry

    def rerun(text: str, **kw: Any) -> dict[str, Any]:
        d = dispatch(text, on_event=on_event, **kw)
        if d.get("run"):
            submit(d)
        return {k: v for k, v in d.items() if k != "run"}

    def on_target(item: dict[str, Any]) -> Any:
        choice = item["answer"]["choice"]
        text = item["payload"].get("text", "")
        if choice == "cancel":
            return {"cancelled": True}
        if item["payload"].get("confirmed_target"):
            return rerun(f"{text} #{item['workspace']}", confirmed_target=True)
        # 다른 워크스페이스에 같은 레포 키가 있어도 다시 갈리지 않게 워크스페이스 태그를 함께 붙인다
        return rerun(f"{text} #{item['workspace']} #{choice}", confirmed_target=True)

    def on_task(item: dict[str, Any]) -> Any:
        text = item["payload"].get("text", "")
        return rerun(text, task_id=item["answer"]["choice"], confirmed_target=True)

    def on_doc_location(item: dict[str, Any]) -> Any:
        ws = registry().get(item["workspace"])
        tid = item.get("task_id")
        if not tid:
            return None
        if item["answer"]["choice"] == "local":
            loc = {"status": "local", "pages": {}, "reason": "사람이 로컬만 유지로 정함"}
        else:
            pages = dict(DEFAULT_DOC_PAGES)
            pages.update(ws.notion.get("doc_pages") or {})
            loc = {"status": "ok", "pages": pages, "reason": "사람이 규칙의 위치로 정함"}
        TK.update(ws, tid, doc_location=loc)
        # 위치 대기로 미뤄 둔 승인 항목을 다시 쓴다
        from src.gui import review
        out = []
        approved = ws.storage / "_review" / "approved"
        for p in sorted(approved.glob("*.json")) if approved.exists() else []:
            it = json.loads(p.read_text(encoding="utf-8"))
            if it.get("task_id") == tid:
                out.append(review.republish(it["run_id"]))
        return {"doc_location": loc, "republished": len(out)}

    def on_assignment(item: dict[str, Any]) -> Any:
        from src.core import departments as DP
        depts = DP.load()
        ans = item["answer"]
        ids = ([x.strip() for x in (ans.get("note") or "").split(",")] if ans["choice"] == "free" else [ans["choice"]])
        leaders = leaders_of(depts, [i for i in ids if i in depts])
        if not leaders:
            return {"error": "부서를 알아볼 수 없습니다"}
        return rerun(" ".join(f"@{a}" for a in leaders) + " " + item["payload"].get("text", "")
                     + f" #{item['workspace']}", task_id=item.get("task_id"), confirmed_target=True)

    def on_direction(item: dict[str, Any]) -> Any:
        from src.core import departments as DP
        ws = registry().get(item["workspace"])
        p, ans = item["payload"], item["answer"]
        tid = item.get("task_id")
        if tid and ans["choice"] in ("A", "B", "both"):
            TK.append(ws, tid, "decisions", {"text": f"방향 확인({p.get('target')}): {ans['choice']} 기준"
                                             + (f" — {ans.get('note')}" if ans.get("note") else ""),
                                             "by": "사람 컨펌", "refs": item.get("refs", [])})
        out = []
        if ans["choice"] == "rediscuss":
            leaders = leaders_of(DP.load(), p.get("departments", []))
            if len(leaders) >= 2:
                out.append(rerun(" ".join(f"@{a}" for a in leaders) + f" {p.get('target')} 방향 재논의"
                                 + f" #{item['workspace']}", task_id=tid, confirmed_target=True))
        for text in p.get("held", []):  # 멈춰 둔 지시를 다시 낸다. 자체 확정을 끈 워크스페이스는 대상 확인을 다시 거친다
            out.append(rerun(f"{text} #{item['workspace']}"))
        return {"reruns": len(out)}

    from src.core import decisions as DC
    H.on_resolve("decision", DC.on_decision)
    H.on_resolve("assignment", on_assignment)
    H.on_resolve("direction", on_direction)
    H.on_resolve("target", on_target)
    H.on_resolve("task", on_task)
    H.on_resolve("doc_location", on_doc_location)


def _dept_ids(agent_ids: list[str]) -> list[str]:
    """리더 id → 부서 id. 부서가 없는 에이전트는 id 그대로."""
    from src.core import departments as DP
    try:
        by = DP.by_leader(DP.load())
    except Exception:
        return list(agent_ids)
    return [by[a].id if a in by else a for a in agent_ids]


def dept_discussion(agent_ids: list[str], agenda: str, instruction: str, context: str, budget_sec: float,
                    emit: Callable[..., None], clock: Callable[[], float] = time.monotonic) -> str:
    """2층 회의 1단계: 회의에 들어가는 부서마다 구성원 독립 발언 → 리더 정리. → 부서 입장 맥락 문자열."""
    from src.core import departments as DP
    from src.core.workspace import bind
    by = DP.by_leader(DP.load())
    cat = _catalog()
    t0 = clock()

    def left() -> float:
        return budget_sec - (clock() - t0)

    def timed(fn: Callable[[], str], b: float) -> str:
        if b <= 0:
            raise TimeoutError("부서 토의 시간 없음")
        ex = ThreadPoolExecutor(max_workers=1, thread_name_prefix="dept")
        fut = ex.submit(bind(fn))
        try:
            return fut.result(timeout=b)
        except FuturesTimeout:
            raise TimeoutError(f"{int(b)}초 안에 끝나지 않음") from None
        finally:
            ex.shutdown(wait=False)

    out = []
    for aid in agent_ids:
        dep = by.get(aid)
        if not dep or not dep.all_members() or left() <= 0:
            continue
        r = DP.internal_discussion(dep, cat.get(aid, {}).get("role", aid), agenda, instruction, context,
                                   dept_llm(dep), left, timed, emit=emit)
        if r["position"]:
            out.append(f"- {dep.name}({cat.get(aid, {}).get('role', aid)}): {clip(r['position'], 500)}")
    return ("[부서 안 토의 결과 — 각 부서 리더는 이 입장을 대표해 발언한다]\n" + "\n".join(out)) if out else ""


DECIDE_BUDGET_SEC = 300  # 회의 뒤 결정안 단계의 시간 상한(9장). 넘으면 남은 쟁점은 결정안 없이 사람에게


def decide_open_issues(ws: Any, task_id: str, run_id: str, agenda: str, meeting: dict[str, Any],
                       emit: Callable[..., None], budget_sec: float = DECIDE_BUDGET_SEC,
                       clock: Callable[[], float] = time.monotonic) -> list[dict[str, Any]]:
    """남은 쟁점 → 분류 → 결정 부서 결정안 → 쟁점마다 사람 결정 컨펌 카드(5-5).
    시간 상한을 넘으면 남은 쟁점은 결정안 없이 카드로 올린다(사람이 정한다)."""
    from src.core import decisions as DC
    issues = meeting.get("open_issues") or []
    if not issues:
        return []
    cat = _catalog()
    roles = {i: cat[i].get("role", i) for i in cat}
    hint = clip(str(meeting.get("decisions", "")), 2500)
    t0 = clock()

    def guarded(dept: Any = None) -> Callable[[str], str]:
        f = dept_llm(dept)

        def g(p: str) -> str:
            if clock() - t0 > budget_sec:
                raise TimeoutError("결정안 단계 시간 상한")
            return f(p)
        return g
    classified = DC.classify_issues(guarded(), agenda, issues)
    proposals = [p for iss in classified for p in DC.propose(lambda d: guarded(d), roles, agenda, iss, hint)]
    cards = DC.confirm_cards(ws, task_id, run_id, agenda, proposals)
    emit("meeting.notice", text=f"남은 쟁점 {len(issues)}건 → 결정안 {len(proposals)}건을 내 할 일에 올렸습니다")
    return cards


def _issue_cards_without_proposal(ws: Any, task_id: str, run_id: str, agenda: str, meeting: dict[str, Any],
                                  why: str) -> None:
    from src.core import decisions as DC
    props = [{"domain": "둘 다", "dept": "-", "topic": i["topic"], "ok": False, "error": why}
             for i in meeting.get("open_issues") or []]
    try:
        DC.confirm_cards(ws, task_id, run_id, agenda, props)
    except Exception as e:
        print(f"[decisions] 쟁점 카드 실패: {e}", file=sys.stderr)


def _solo_each(agent_ids: list[str], agenda: str, instruction: str, ctx: str, dept_tasks: dict[str, str],
               roles: dict[str, str], emit: Callable[..., None]) -> str:
    """부서별 단독 작업을 차례로. 한 부서가 실패해도 나머지는 하고, 앞 부서 결과 요약을 다음 부서에 넘긴다."""
    outs: list[str] = []
    for aid in agent_ids:
        t = dept_tasks.get(_dept_ids([aid])[0], "")
        prev = ("\n\n[앞 부서 결과 요약]\n" + "\n".join(clip(o, 400) for o in outs)) if outs else ""
        try:
            crew, _ = build_crew([aid], agenda, instruction + (f"\n\n[당신 부서가 맡은 일] {t}" if t else ""),
                                 context=ctx + prev)
            outs.append(f"## {roles.get(aid, aid)}\n\n{crew.kickoff()}")
        except Exception as e:
            emit("agent.error", agent_id=aid, error=f"단독 작업 실패: {e}")
            outs.append(f"## {roles.get(aid, aid)}\n\n(실패: {e})")
    return "\n\n".join(outs)


def _assign_in_run(ws: Any, task: dict[str, Any], run_id: str, decision: dict[str, Any],
                   emit: Callable[..., None]) -> dict[str, Any]:
    """실행 안에서 리더 자기 배정. → {"agents", "mode", "decision"} 또는 {"stop": 상태, "text": 안내}"""
    from src.core import decisions as DC
    text, target = decision.get("text", ""), decision.get("target")
    emit("meeting.notice", text="부서 리더들이 이 지시에 자기 부서가 필요한지 답하는 중")
    asg = assign_departments(ws, text, target, task, candidates=decision.get("agents"))
    if "brief" in asg:
        emit("meeting.notice", text=asg["brief"])
        _hist_append(ws, f"결과: {asg['brief'][:200]}")
        return {"stop": "브리핑", "text": asg["brief"]}
    if "human" in asg:
        emit("meeting.notice", text=f"{asg['ask']} — 내 할 일에 올렸습니다")
        return {"stop": "사람 대기", "text": asg["ask"]}
    plan, depts = asg["plan"], asg["depts"]
    ids = plan.meeting_departments if plan.mode == "meeting" else plan.departments
    agents = leaders_of(depts, ids)
    held = DC.holding_direction(ws, target, ids)
    if held:
        DC.hold(ws, held["id"], text)
        msg = f"같은 대상의 방향성 확인('{held['title']}')을 기다리는 중이라 이 지시를 멈춰 두었습니다"
        emit("meeting.notice", text=msg)
        return {"stop": "보류", "text": msg}
    rest = leaders_of(depts, [d for d in plan.departments if d not in ids])
    mode = {"meeting": "meeting", "parallel_solo": "parallel_solo"}.get(plan.mode, "solo")
    emit("meeting.notice", text=f"배정: {', '.join(depts[d].name for d in plan.departments)} — {plan.reason}")
    _update_run(ws, task["task_id"], run_id, agents=agents, mode=mode, plan_reason=plan.reason)
    return {"agents": agents, "mode": mode,
            "decision": {**decision, "agents": agents, "plan_mode": plan.mode, "agenda_items": plan.agenda_items,
                         "plan_reason": plan.reason, "dept_tasks": plan.tasks, "rest_agents": rest}}


def _update_run(ws: Any, task_id: str, run_id: str, **fields: Any) -> None:
    from src.core import storage
    from src.core import tasks as TK

    def fn(t: dict[str, Any]) -> None:
        for r in t.get("runs", []):
            if r.get("run_id") == run_id:
                r.update(fields)
    storage.update_json(TK._path(ws, task_id), fn)


def _hist_append(ws: Any, line: str) -> None:
    _histories.setdefault(ws.id, deque(maxlen=10)).append(line)


def _execute(ws: Any, task_id: str, run_id: str, agent_ids: list[str], agenda: str, instruction: str,
             design: bool, mode: str, local_only: bool, on_event: Callable[[str, dict], None] | None,
             decision: dict[str, Any]) -> Any:
    """실행 1건. 배정 기록과 브리핑 → 실행 → 종료 기록. 실패해도 종료 기록이 남는다(5-6)."""
    from src.core import context as C
    from src.core import followup as F
    from src.core import tasks as TK
    from src.gui.listener import gui_listener

    roles: dict[str, str] = {}
    task: dict[str, Any] = {"task_id": task_id}

    def emit(type_: str, **kw: Any) -> None:
        gui_listener.emit(type_, **kw)
        if type_ in ("meeting.issues", "agent.error", "meeting.notice"):
            try:
                F.progress(ws, task_id, run_id, type_, kw.get("text") or kw.get("error") or "",
                           source=f"event:{type_}")
            except Exception:
                pass  # 진행 메모 실패가 실행을 멈추면 안 된다

    status, result_text, error, artifacts = "완료", "", None, []
    try:
        cat = _catalog()
        roles = {i: cat[i].get("role", i) for i in cat}
        task = TK.get(ws, task_id) or task
        try:
            from src.tools.web_tools import reset_run_budget
            reset_run_budget()
        except Exception:
            pass
        if decision.get("self_assign"):
            got = _assign_in_run(ws, task, run_id, decision, emit)
            if "stop" in got:  # 사람 대기, 브리핑, 방향 확인 보류 — 방을 비우고 끝낸다
                status, result_text = got["stop"], got["text"]
                F.assigned(ws, task, run_id, [], agenda, instruction, "assign", roles, emit=emit)
                return result_text
            agent_ids, mode, decision = got["agents"], got["mode"], got["decision"]
        brief = F.assigned(ws, task, run_id, agent_ids, agenda, instruction, mode, roles, emit=emit)
        resume = C.resume_summary(ws, task)
        if decision.get("notion_docs"):
            result = run_notion_docs(instruction)
            result_text = str(result)
            artifacts = [str(PROJECT_ROOT / "output" / "notion-update-draft.md")]
            _hist_append(ws, f"결과({agenda}): 노션 편집안 작성")
            return result
        rv = notion_prereview(agenda, instruction)
        from src.core import project as PJ
        ctx = "\n\n".join(x for x in (PJ.context(ws), resume, brief, rv.context() if rv else "",
                                     C.named_files(ws, instruction)) if x)
        if decision.get("agenda_items"):
            ctx += "\n\n[함께 정할 것 — 리더 자기 배정에서 나온 안건]\n" + "\n".join(
                f"- {x}" for x in decision["agenda_items"])
        if mode == "parallel_solo":  # 여러 부서가 필요하지만 함께 정할 것이 없다 — 부서별 단독 작업을 차례로
            result_text = _solo_each(agent_ids, agenda, instruction, ctx, decision.get("dept_tasks") or {}, roles, emit)
            _hist_append(ws, f"결과({agenda}): {result_text[:200]}")
            C.record_minutes(ws, task_id, run_id, result_text)
            return result_text
        if design or len(agent_ids) >= 2:
            with gui_listener.meeting_scope(run_id, f"회의: {agenda}"):
                t0 = time.monotonic()  # 스냅숏, 부서 토의까지 20분 안에 센다
                F.sweep(ws, emit=emit)  # 회의가 열릴 때마다 전체 스냅숏(5-6)
                if not design and dept_discussion_enabled():
                    pos = dept_discussion(agent_ids, agenda, instruction, ctx, TIME_LIMIT_SEC / 3, emit)
                    ctx = "\n\n".join(x for x in (ctx, pos) if x)
                left = max(1.0, TIME_LIMIT_SEC - (time.monotonic() - t0))
                m = run_meeting(run_id, agent_ids, agenda, instruction, design, context=ctx, emit=emit,
                                time_limit=left)
            m["notion_review"] = rv
            result_text = str(m["decisions"])
            _hist_append(ws, f"결과({agenda}): {result_text[:200]}")
            # 회의록을 먼저 저장한다. 뒤의 결정안 단계가 실패해도 회의 기록은 남는다
            docs = _save_meeting_docs(run_id, agenda, build_round_transcript(agenda, m), result_text, on_event,
                                      local_only=local_only, ws=ws, task_id=task_id)
            artifacts = [d["path"] for d in docs]
            C.record_minutes(ws, task_id, run_id, result_text)
            if not design:
                try:
                    decide_open_issues(ws, task_id, run_id, agenda, m, emit, budget_sec=DECIDE_BUDGET_SEC)
                except Exception as e:  # 결정안을 못 내도 쟁점은 사람 카드로 남긴다
                    emit("meeting.notice", text=f"결정안 단계 실패: {e}. 남은 쟁점은 사람이 정합니다")
                    _issue_cards_without_proposal(ws, task_id, run_id, agenda, m, str(e))
                rest = [a for a in (decision.get("rest_agents") or []) if a not in agent_ids]
                if rest:  # 회의에 들어가지 않은 필요 부서는 회의 결과를 받아 단독 작업을 한다
                    out = _solo_each(rest, agenda, instruction, ctx + "\n\n[회의 결과]\n" + clip(result_text, 1500),
                                     decision.get("dept_tasks") or {}, roles, emit)
                    result_text += "\n\n" + out
                    C.record_minutes(ws, task_id, run_id, out)
            return m["decisions"]
        crew, _ = build_crew(agent_ids, agenda, instruction, context=ctx)
        result = crew.kickoff()
        result_text = str(result)
        _hist_append(ws, f"결과({agenda}): {result_text[:200]}")
        C.record_minutes(ws, task_id, run_id, result_text)
        return result
    except BaseException as e:
        status, error = "실패", str(e) or type(e).__name__
        raise
    finally:
        # 마무리 단계 하나가 실패해도 종료 기록은 남기고, 원래 오류를 가리지 않는다(5-6)
        for step in (lambda: [TK.append(ws, task_id, "artifacts", {"run_id": run_id, "path": a}) for a in artifacts],
                     lambda: _mark_run(ws, task_id, run_id, status)):
            try:
                step()
            except Exception as e:
                print(f"[followup] 마무리 단계 실패: {e}", file=sys.stderr)
        try:
            rec = F.done(ws, TK.get(ws, task_id) or task, run_id, status, result_text, error=error,
                         artifacts=artifacts, roles=roles, departments=agent_ids, emit=emit)
            if status == "완료":
                from src.core import decisions as DC
                for card in DC.compare_records(ws, TK.get(ws, task_id) or task, rec, _dept_ids(agent_ids)):
                    emit("meeting.notice", text=f"기록 대조: {card['title']} — 내 할 일에 올렸습니다")
        except Exception as e:
            print(f"[followup] 종료 기록 실패: {e}", file=sys.stderr)
        try:
            F.flush_notion(ws)
        except Exception:
            pass


def recover_unfinished() -> int:
    """서버가 다시 뜰 때: 큐에 있다가 시작하지 못했거나 도중에 끊긴 실행에 상태와 종료 기록을 남긴다."""
    from src.core import followup as F
    from src.core import tasks as TK
    from src.core.workspace import registry
    n = 0
    for ws in registry().items.values():
        for t in TK.all_tasks(ws):
            for r in t.get("runs", []):
                if r.get("status"):
                    continue
                _mark_run(ws, t["task_id"], r["run_id"], "중단")
                F.done(ws, TK.get(ws, t["task_id"]) or t, r["run_id"], "중단",
                       error="서버 재시작으로 실행되지 않았거나 끊겼다")
                n += 1
    return n


def _mark_run(ws: Any, task_id: str, run_id: str, status: str) -> None:
    from src.core import storage
    from src.core import tasks as TK

    def fn(t: dict[str, Any]) -> None:
        for r in t.get("runs", []):
            if r.get("run_id") == run_id:
                r["status"] = status
                r["finished_at"] = datetime.now().isoformat(timespec="seconds")
    storage.update_json(TK._path(ws, task_id), fn)


_LOCAL_ONLY = re.compile(r"#(로컬|local)\b|노션에\s*(올리지|쓰지|기록하지|남기지)\s*않", re.I)


def is_local_only(text: str) -> bool:
    """회의 결과를 노션에 쓰지 않을 지시인가. `#로컬`/`#local` 태그나 '노션에 올리지 않는다' 같은 문구.

    회사 자료처럼 이 프로젝트 노션에 넣으면 안 되는 회의를 거른다(노션 `0. 워크스페이스 안내`의 회사 영역 분리)."""
    return bool(_LOCAL_ONLY.search(text))


def notion_prereview(agenda: str, instruction: str = ""):
    """작업 전 노션 사전 검토(src/gui/notion_context.py). 결과를 GUI 채팅에 알린다. 꺼져 있으면 None."""
    from src.gui import notion_context
    if not notion_context.enabled():
        return None
    from src.gui.listener import gui_listener
    return notion_context.review(agenda, instruction,
                                 emit=lambda msg: gui_listener.emit("meeting.notice", text=msg))


def run_notion_docs(instruction: str) -> str:
    """노션 문서 작업 → 서기에이전트가 섹션별 편집안을 쓴다(`src/gui/notion_docs.py`). 노션에는 쓰지 않는다."""
    from src.gui import notion_docs
    from src.gui.health import check_notion, problems
    from src.gui.listener import gui_listener

    # 노션을 못 읽으면 편집안이 노션 본문 없이 나온다 — 시작 전에 사용자에게 알린다
    for msg in problems({"ollama": {"ok": True}, "notion": check_notion()}):
        gui_listener.emit("health.warning", text=msg)

    return notion_docs.run(instruction, emit=lambda m: gui_listener.emit("meeting.notice", text=m))


def _save_meeting_docs(
    run_id: str,
    agenda: str,
    transcript: str,
    decisions: str,
    on_event: Callable[[str, dict], None] | None,
    local_only: bool = False,
    ws: Any = None,
    task_id: str | None = None,
) -> list[dict[str, str]]:
    """초안 2건 저장 + 확인함 등록. 노션 쓰기는 승인 후(`src/gui/review.py`의 approve). local_only면 쓰지 않는다.

    저장 위치는 워크스페이스 저장 경로 아래 `meetings/`다(docs/renewal.md 5-8)."""
    from src.core.workspace import current
    from src.gui.review import enqueue

    ws = ws or current()
    mdir = meetings_dir(ws)
    mdir.mkdir(parents=True, exist_ok=True)
    date = f"{datetime.now():%Y-%m-%d}"
    taken = _existing_names(mdir)

    docs = []
    for kind, body in (
        ("회의록", transcript),
        ("결정사항", f"# {agenda} — 결정사항\n\n- **일시**: {date}\n\n{decisions.strip()}\n"),
    ):
        name = doc_name(date, agenda, kind, taken)
        taken.add(name)
        path = mdir / f"{name}.md"
        path.write_text(body, encoding="utf-8")
        docs.append({"kind": kind, "title": name, "path": str(path)})

    local_only = local_only or not ws.notion_enabled
    enqueue(run_id, agenda, date, docs, local_only=local_only, workspace=ws.id, task_id=task_id)
    if on_event:
        on_event("review.pending", {"run_id": run_id, "agenda": agenda, "docs": docs,
                                    "local_only": local_only, "workspace": ws.id})
    return docs
