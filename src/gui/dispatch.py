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
import threading
import time
import uuid
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from crewai import Agent, Crew, Process, Task

from src.config.llm import DEFAULT_MODEL, HIGH_PERF_MODEL, get_llm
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
_history: deque[str] = deque(maxlen=10)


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


def _existing_names() -> set[str]:
    if not MEETINGS_DIR.exists():
        return set()
    return {p.stem for p in MEETINGS_DIR.glob("*.md")}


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
    ctx = "\n".join(f"- {h}" for h in _history) or "(없음)"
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
              if a in valid and a != SECRETARY_ID and a not in WRITER_IDS]
    if not agents:
        ask = (parsed or {}).get("ask") or "누구에게 시킬까요? @멘션으로 지정해 주세요."
        return {"agents": [], "agenda": "", "ask": ask}

    return {"agents": agents[:4], "agenda": agenda, "design": False, "ask": None}


# ── Crew 조립 (07 §5) ──

# 기본은 읽기 전용 — 회의는 논의지 실행이 아니다.
_DISCUSS_TOOLS = [list_directory, list_directory_recursive, read_file]

# 쓰기 권한은 명시적으로 준 에이전트만. file_tools의 PROJECT_BASE가 AI-Interview/라
# 크로스 레포(web/server) 쓰기가 열린다 — CLI CodegenCrew와 동일한 권한이다.
WRITER_IDS = {"codegen-developer"}

# 노션 도구는 노션 편집 에이전트에만 준다. 읽기와 쓰기(덧붙임, 블록 수정, 삽입, 하위 페이지) 모두.
# 블록 삭제는 주지 않는다 — 채팅 오타 한 번에 지식베이스가 지워지면 안 된다(삭제는 CLI `main.py notion delete`).
_NOTION_TOOLS = {"notion-editor": [read_notion_page, search_notion_blocks, append_to_notion_page,
                                        update_notion_block, insert_after_notion_block,
                                        create_notion_child_page]}


def _make_agent(spec: dict[str, Any]) -> Agent:
    aid = spec.get("agent_id", "")
    tools = _DISCUSS_TOOLS + ([write_file] if aid in WRITER_IDS else [])
    tools += _NOTION_TOOLS.get(aid, [])
    return Agent(
        role=spec.get("role") or aid,
        goal=str(spec.get("goal") or "맡은 관점에서 안건을 검토한다").strip(),
        backstory=str(spec.get("backstory") or spec.get("role") or "").strip() or "전문가",
        llm=get_llm(HIGH_PERF_MODEL),
        tools=tools,
        allow_delegation=False,
        verbose=True,
    )


REPO_HINT = (
    "레포 경로 — web: ../AI-Interview-web, server: ../AI-Interview-server, "
    "orchestrator: (현재 레포). 경로는 AI-Interview/ 기준 상대경로로 쓴다."
)


def _task_for(aid: str, agent: Agent, agenda: str, instruction: str, ctx: str, first: bool = True,
              focus: str = "") -> Task:
    """쓰기 권한이 있는 에이전트에겐 '의견'이 아니라 '실행'을 시킨다.

    지시 원문(instruction)을 그대로 넣는다. agenda는 40자 제목이라 조건·제약이
    날아간다 — 제목과 지시를 겸하게 두면 에이전트가 뭘 하라는 건지 알 수 없다.
    """
    detail = f"[지시 원문]\n{instruction}\n" if instruction else ""
    if aid in WRITER_IDS:
        return Task(
            description=(
                f"[작업] {agenda}\n{detail}{ctx}\n"
                f"{REPO_HINT}\n"
                f"1) list_directory/read_file로 대상 레포의 기존 구조와 컨벤션을 먼저 파악하라.\n"
                f"2) 기존 코드 스타일에 맞춰 write_file로 파일을 실제로 생성/수정하라.\n"
                f"의견만 내지 말고 반드시 write_file을 호출하라. "
                f"마지막에 생성·수정한 파일 경로 목록을 한국어로 보고하라."
            ),
            expected_output="생성·수정한 파일 경로 목록과 각 파일의 역할 요약",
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
                  focus=DESIGN_PANEL.get(aid, "") if design else "")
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


MAX_ROUNDS = min(3, _env_int("MEETING_MAX_ROUNDS", 3))
PARALLEL = _env_int("MEETING_PARALLEL", 1)
TIME_LIMIT_SEC = _env_int("MEETING_TIME_LIMIT_SEC", 45 * 60)
CTX_CLIP = 600  # 다른 참석자에게 넘길 때 발언 1건의 길이 상한. 전문은 회의록에 남는다
FINAL_CLIP = 900  # 서기 최종 정리에 넘길 때의 상한
ROUND_CHARS = {1: 900, 2: 600, 3: 400}  # 라운드별 발언 길이 지시
ROUND_KIND = {1: "독립 발언", 2: "교차 토론", 3: "쟁점 토론"}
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
        else:
            parts.append("[3라운드 · 쟁점 토론] 남은 쟁점마다 최종 입장을 밝혀라: "
                         "수용 / 조건부 수용(조건을 적는다) / 반대(대안을 적는다).")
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
        agent = _make_agent(cat[aid])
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
    issues: list[dict[str, Any]] = []
    prior: list[Utterance] = []
    try:
        for r in range(1, max(1, min(max_rounds, 3)) + 1):
            if r == 3 and not issues:
                break
            if r > 1 and clock() - t0 > time_limit:
                emit("meeting.notice", text=f"시간 상한({int(time_limit // 60)}분)에 닿아 최종 정리로 넘어갑니다.")
                break
            related = {a for i in issues for a in i["agents"]}
            speakers = ids if r < 3 else ([i for i in ids if i in related] or ids)
            notes = _take_notes(run_id)
            log = RoundLog(r, ROUND_KIND[r], speakers, notes)
            emit("meeting.round", text=f"{r}라운드 {ROUND_KIND[r]} — {', '.join(roles[i] for i in speakers)}"
                 + (f" (사용자 의견 {len(notes)}건 반영)" if notes else ""))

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
                    return Utterance(r, aid, roles[aid], speak(aid, desc, expected))
                except Exception as e:  # 한 사람이 실패해도 회의는 이어 간다
                    emit("agent.error", agent=roles[aid], error=f"{r}라운드 발언 실패: {e}")
                    return Utterance(r, aid, roles[aid], "", str(e))

            with ThreadPoolExecutor(max_workers=max(1, parallel), thread_name_prefix="meeting") as ex:
                round_utts = list(ex.map(one, speakers))  # 순서는 speakers 순서로 유지된다
            if not any(u.text for u in round_utts):
                raise RuntimeError(f"{r}라운드 발언이 모두 실패했습니다: {round_utts[0].error}")
            utts += round_utts
            prior = [u for u in round_utts if u.text]

            if r < max_rounds:
                try:
                    log.agreed, issues = parse_issues(extract(_issues_prompt(agenda, prior, roles)), set(ids))
                except Exception as e:
                    emit("meeting.notice", text=f"쟁점 정리에 실패해 쟁점 없음으로 봅니다: {e}")
                    log.agreed, issues = [], []
                log.issues = issues
                emit("meeting.issues", text=(
                    f"{r}라운드 정리 — 합의 {len(log.agreed)}건, 쟁점 {len(issues)}건"
                    + "".join(f"\n· 쟁점: {i['topic']}" for i in issues)))
            logs.append(log)

        final = speak(
            SECRETARY_ID, _final_prompt(agenda, design, utts, logs, context),
            "## 관점별 요약 / ## 결정사항 / ## 미결 / ## 액션아이템 4개 섹션의 마크다운" if design
            else "## 결정사항 / ## 미결 / ## 액션아이템 3개 섹션의 마크다운",
        )
    finally:
        with _meeting_lock:
            _active_meeting = None
            _notes.pop(run_id, None)
    return {"utterances": utts, "rounds": logs, "decisions": final, "agent_ids": ids}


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


def dispatch(text: str, on_event: Callable[[str, dict], None] | None = None) -> dict[str, Any]:
    """메시지 → {run_id, agents, agenda, run} 또는 {ask}. run()은 runner가 워커에서 호출."""
    decision = route(text)
    if decision["ask"]:
        return {"ask": decision["ask"]}
    if "interject" in decision:
        if not decision["interject"]:
            return {"ask": "회의에 보탤 의견을 @meeting 뒤에 써 주세요."}
        rid = interject(decision["interject"])
        if rid is None:
            return {"ask": "진행 중인 회의가 없습니다. 회의가 열린 뒤 @meeting으로 의견을 보내 주세요."}
        return {"interjected": rid, "note": decision["interject"]}

    _history.append(f"사용자: {text}")
    agent_ids, agenda, design = decision["agents"], decision["agenda"], decision.get("design", False)
    instruction = _MENTION.sub("", text).strip()  # 멘션만 뺀 지시 원문 — 절단하지 않는다
    run_id = f"chat_{datetime.now():%Y%m%d_%H%M%S}_{uuid.uuid4().hex[:6]}"

    def _run() -> Any:
        if decision.get("notion_docs"):
            result = run_notion_docs(instruction)
            _history.append(f"결과({agenda}): 노션 편집안 작성")
            return result
        rv = notion_prereview(agenda, instruction)
        ctx = rv.context() if rv else ""
        if design or len(agent_ids) >= 2:
            from src.gui.listener import gui_listener
            with gui_listener.meeting_scope(run_id, f"회의: {agenda}"):
                m = run_meeting(run_id, agent_ids, agenda, instruction, design, context=ctx,
                                emit=gui_listener.emit)
            m["notion_review"] = rv
            _history.append(f"결과({agenda}): {str(m['decisions'])[:200]}")
            _save_meeting_docs(run_id, agenda, build_round_transcript(agenda, m), str(m["decisions"]), on_event,
                               local_only=is_local_only(text))
            return m["decisions"]
        crew, _ = build_crew(agent_ids, agenda, instruction, context=ctx)
        result = crew.kickoff()
        _history.append(f"결과({agenda}): {str(result)[:200]}")
        return result

    return {"run_id": run_id, "agents": agent_ids, "agenda": agenda, "design": design,
            "notion_docs": bool(decision.get("notion_docs")), "run": _run}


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
) -> None:
    """초안 2건 저장 + 확인함 등록. 노션 쓰기는 승인 후(`src/gui/review.py`의 approve). local_only면 쓰지 않는다."""
    from src.gui.review import enqueue

    MEETINGS_DIR.mkdir(parents=True, exist_ok=True)
    date = f"{datetime.now():%Y-%m-%d}"
    taken = _existing_names()

    docs = []
    for kind, body in (
        ("회의록", transcript),
        ("결정사항", f"# {agenda} — 결정사항\n\n- **일시**: {date}\n\n{decisions.strip()}\n"),
    ):
        name = doc_name(date, agenda, kind, taken)
        taken.add(name)
        path = MEETINGS_DIR / f"{name}.md"
        path.write_text(body, encoding="utf-8")
        docs.append({"kind": kind, "title": name, "path": str(path)})

    enqueue(run_id, agenda, date, docs, local_only=local_only)
    if on_event:
        on_event("review.pending", {"run_id": run_id, "agenda": agenda, "docs": docs,
                                    "local_only": local_only})
