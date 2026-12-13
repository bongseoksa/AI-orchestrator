"""부서 구조, 리더 자기 배정, 회의 필요 판단, 부서 안 토의 (docs/renewal.md 5-1, 5-3, 5-4, 목표 5, 6, 11)

부서 정의: `agents/departments/<부서>.yaml`. 리더 페르소나 원본은 기존 `agents/<agent_id>.yaml`이다
(로스터, CLI Crew, `.claude/agents`가 읽는 형식을 그대로 둔다). 구성원은 `members`(기획은 `groups`)에 둔다.

모든 구성원과 리더는 같은 모델을 쓰므로 페르소나를 비판적으로 정의한다(`CRITICAL`, 2026-12-13 사용자 결정).
비판은 안과 근거를 향하고 비난은 하지 않는다.

모델 호출은 인자로 받은 함수(`llm(prompt) -> str`)로만 한다. 테스트는 스텁을 넣는다.
JSON을 받는 곳은 스키마 검증 → 1회 재시도 → 실패하면 None(호출한 쪽이 사람 확인 항목으로 보낸다).
"""

from __future__ import annotations

import json
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import yaml

from src.core.workspace import ORCH_ROOT, Workspace

DEPT_DIR = ORCH_ROOT / "agents" / "departments"

CRITICAL = (
    "[비판적 페르소나] 당신은 자기 관점에서 안의 약점, 빠진 근거, 위험을 먼저 찾는다. "
    "동의할 때도 조건이나 남은 위험을 함께 적는다. 비판은 안과 근거에만 하고, 사람이나 부서를 탓하거나 "
    "깎아내리는 말, 감정 섞인 표현은 쓰지 않는다(비난 금지). 반대할 때는 이유와 대안 또는 확인할 것을 함께 낸다."
)
NO_ECHO = "리더나 다른 구성원 의견에 동의만 하는 발언은 기록되지 않는다. 위험이나 조건을 1개 이상 적는다."
_SUBSTANCE = re.compile(r"위험|우려|조건|반대|대안|확인\s*필요|확인할|약점|빠진|누락|한계|비용|단점|예외|실패")

ANSWERS = ("필요", "불필요", "모호")
Llm = Callable[[str], str]


@dataclass
class Member:
    persona_id: str
    role: str
    focus: str
    backstory: str = ""
    group: str = ""


@dataclass
class Department:
    id: str
    name: str
    leader: str | None
    members: list[Member] = field(default_factory=list)
    groups: list[dict[str, Any]] = field(default_factory=list)
    decision_domain: str = ""
    model_tier: str = "high"
    tools: list[str] = field(default_factory=list)
    write: bool = False
    assignable: bool = True
    role_in_meeting: str = "member"
    mention_only: list[str] = field(default_factory=list)
    goal: str = ""

    def all_members(self) -> list[Member]:
        if self.groups:
            return [m for g in self.groups for m in g["members"]]
        return self.members


def _member(d: dict[str, Any], group: str = "") -> Member:
    return Member(str(d["persona_id"]), str(d.get("role", d["persona_id"])), str(d.get("focus", "")),
                  str(d.get("backstory", "")), group)


def load(path: Path | None = None) -> dict[str, Department]:
    out: dict[str, Department] = {}
    for p in sorted((path or DEPT_DIR).glob("*.yaml")):
        d = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
        groups = [{"id": g["id"], "leader": g.get("leader"), "members": [_member(m, g["id"]) for m in g.get("members", [])]}
                  for g in d.get("groups", [])]
        dep = Department(
            id=d["id"], name=d.get("name", d["id"]), leader=d.get("leader"),
            members=[_member(m) for m in d.get("members", [])], groups=groups,
            decision_domain=d.get("decision_domain", ""), model_tier=d.get("model_tier", "high"),
            tools=list(d.get("tools", [])), write=bool(d.get("write", False)),
            assignable=bool(d.get("assignable", True)) and d.get("role_in_meeting") not in ("secretary", "none"),
            role_in_meeting=d.get("role_in_meeting", "member"), mention_only=list(d.get("mention_only", [])),
            goal=d.get("goal", ""),
        )
        _check_focus(dep)
        out[dep.id] = dep
    return out


def _check_focus(dep: Department) -> None:
    """부서 안 구성원 focus가 겹치면 같은 말이 나온다(8장 리스크). 정의 오류로 멈춘다."""
    seen: dict[str, str] = {}
    for m in dep.all_members():
        key = m.focus.strip()
        if key and key in seen:
            raise ValueError(f"[{dep.id}] 구성원 focus가 겹칩니다: {seen[key]}, {m.persona_id}")
        seen[key] = m.persona_id


def by_leader(depts: dict[str, Department]) -> dict[str, Department]:
    return {d.leader: d for d in depts.values() if d.leader}


def assignable(depts: dict[str, Department]) -> list[Department]:
    return [d for d in depts.values() if d.assignable and d.leader]


# ── 도구 레지스트리와 권한 (5-8) ──

def tool_names(dep: Department | None, ws: Workspace, agent_id: str = "") -> list[str]:
    """부서가 선언한 도구에 워크스페이스 정책을 덮어쓴다. work는 노션, 웹 검색, 쓰기 도구를 뺀다."""
    names = list(dep.tools) if dep else ["list_directory", "list_directory_recursive", "read_file"]
    if dep and dep.mention_only and agent_id and agent_id not in dep.mention_only:
        names = [n for n in names if n != "write_file"]
    if not ws.allows("web_search"):
        names = [n for n in names if n not in ("web_search", "web_fetch")]
    if not ws.allows("file_write"):
        names = [n for n in names if n != "write_file"]
    if not ws.notion_enabled:
        names = [n for n in names if "notion" not in n]
    # 웹 내용을 읽는 실행에는 쓰기 도구를 같이 주지 않는다(5-8 "안전")
    if any(n in names for n in ("web_search", "web_fetch")):
        names = [n for n in names if n != "write_file" and not n.startswith(("append_", "update_", "insert_", "create_"))]
    return names


# ── JSON 검증 ──

def _json(raw: str) -> Any:
    m = re.search(r"\{.*\}", raw or "", re.S)
    if not m:
        return None
    try:
        return json.loads(m.group(0))
    except json.JSONDecodeError:
        return None


def ask_json(llm: Llm, prompt: str, valid: Callable[[Any], bool], stats: dict[str, int] | None = None) -> Any:
    for attempt in range(2):
        try:
            data = _json(llm(prompt if attempt == 0 else prompt + "\n\n앞 답이 형식에 맞지 않았다. JSON 한 줄만 답한다."))
        except Exception:
            data = None
        if data is not None and valid(data):
            return data
        if stats is not None:
            stats["json_fail"] = stats.get("json_fail", 0) + 1
    return None


# ── 리더 자기 배정 (5-1 "부서 배정") ──

@dataclass
class LeaderAnswer:
    dept: str
    answer: str            # 필요 | 불필요 | 모호 | 오류
    reason: str = ""
    task: str = ""
    coordinate: list[str] = field(default_factory=list)
    internal: bool = False  # 부서 안 토의가 필요한가(리더 혼자 답할 수 있으면 False)
    lead: bool = True       # 주관(결과물의 주된 부분이 이 부서 일) / 지원(검토, 조언). 지원은 배정하지 않는다


def chosen(answers: list[LeaderAnswer]) -> list[str]:
    """배정할 부서: 필요이면서 주관인 부서. 주관이 하나도 없으면 필요라고 답한 부서 전부(PM 판단으로 넘어가기 전 기본값)."""
    need = [a for a in answers if a.answer == "필요"]
    leads = [a.dept for a in need if a.lead]
    return leads or [a.dept for a in need]


def _leader_prompt(dep: Department, role: str, text: str, target: str | None, briefing: str) -> str:
    return (
        f"당신은 '{dep.name}' 부서 리더({role})다. 부서 목표: {dep.goal}\n"
        f"[지시] {text[:800]}\n[대상] {target or '없음'}\n"
        + (f"{briefing[:1200]}\n" if briefing else "")
        + "이 지시에 당신 부서가 필요한지 판단한다. 기준:\n"
        "- 필요: 당신 부서가 빠지면 결과물이 틀리거나 한 부분이 통째로 빠진다. 당신 부서 목표 안의 일이어야 한다.\n"
        "- 불필요: 검토, 의견, 조언 정도로만 보탤 수 있다. 다른 부서 목표의 일이다. 대부분의 지시에서 대부분의 부서는 불필요다.\n"
        "- 모호: 지시가 짧아 판단할 수 없다.\n"
        "필요라면 lead도 정한다. lead=true는 지시의 주된 결과물이 당신 부서 목표 안에 있을 때만이다. "
        "다른 부서 결과물을 검토하거나 조언하는 정도면 lead=false다. 한 지시에서 lead=true인 부서는 보통 1~2개다.\n"
        "다른 부서 일을 맡겠다고 하지 마라. coordinate에는 부서 이름이 아니라 다른 부서와 함께 정해야 할 '내용'을 적고, "
        "없으면 빈 목록으로 둔다(함께 정할 내용이 없으면 회의가 열리지 않는다).\n"
        'JSON 한 줄로만 답한다: {"answer": "필요|불필요|모호", "reason": "<한 줄>", "task": "<맡을 일 한 줄, 불필요면 빈 문자열>", '
        '"coordinate": ["<함께 정할 내용>", ...], "internal": true|false, "lead": true|false}'
    )


_DEPT_NAME = re.compile(r"^[\w\s/·,-]{0,12}(부서|팀|파트)(\s*\(.*\))?$")


def _is_item(c: str) -> bool:
    """coordinate 항목이 부서 이름만 적은 것이면 버린다(함께 정할 '내용'만 회의 안건이 된다)."""
    c = c.strip()
    return bool(c) and not _DEPT_NAME.match(c)


def _valid_leader(d: Any) -> bool:
    return isinstance(d, dict) and d.get("answer") in ANSWERS and isinstance(d.get("coordinate", []), list)


def leader_answers(depts: dict[str, Department], roles: dict[str, str], text: str, target: str | None,
                   briefing: str, llm_for: Callable[[Department], Llm], parallel: int = 1,
                   stats: dict[str, int] | None = None, only: list[str] | None = None) -> list[LeaderAnswer]:
    """only: 답할 부서 id 후보(라우터가 고른 부서, 2026-12-13 관문 결정 "후보 좁히기"). 없으면 배정 대상 부서 전부."""
    def one(dep: Department) -> LeaderAnswer:
        data = ask_json(llm_for(dep), _leader_prompt(dep, roles.get(dep.leader or "", dep.name), text, target, briefing),
                        _valid_leader, stats)
        if data is None:
            return LeaderAnswer(dep.id, "오류", "답 형식 오류")
        return LeaderAnswer(dep.id, data["answer"], str(data.get("reason", ""))[:200],
                            str(data.get("task", ""))[:200],
                            [str(c)[:200] for c in data.get("coordinate", []) if _is_item(str(c))][:3],
                            bool(data.get("internal", False)), bool(data.get("lead", True)))
    from src.core.workspace import bind
    deps = [d for d in assignable(depts) if only is None or d.id in only]
    with ThreadPoolExecutor(max_workers=max(1, parallel)) as ex:
        return list(ex.map(bind(one), deps))


_WORD = re.compile(r"[0-9A-Za-z가-힣]{2,}")


def _same_work(a: str, b: str) -> bool:
    wa, wb = set(_WORD.findall(a.lower())), set(_WORD.findall(b.lower()))
    if not wa or not wb:
        return False
    return len(wa & wb) / min(len(wa), len(wb)) >= 0.6


def needs_pm(answers: list[LeaderAnswer]) -> str:
    """PM(기획 리더)이 정해야 하는 경우의 이유. 아니면 빈 문자열."""
    picked = set(chosen(answers))
    need = [a for a in answers if a.dept in picked]
    if not need:
        return "아무 부서도 필요하다고 하지 않았다"
    if any(a.answer in ("모호", "오류") for a in answers):
        return "모호하거나 답하지 못한 부서가 있다"
    for i, a in enumerate(need):
        for b in need[i + 1:]:
            if a.task and b.task and _same_work(a.task, b.task):
                return f"두 부서가 같은 일을 맡겠다고 했다: {a.dept}, {b.dept}"
    return ""


def pm_decide(llm: Llm, depts: dict[str, Department], answers: list[LeaderAnswer], text: str, why: str,
              stats: dict[str, int] | None = None) -> list[str] | None:
    """PM이 리더 답을 보고 필요한 부서를 정한다. 못 정하면 None → 사람에게."""
    ids = [d.id for d in assignable(depts)]
    table = "\n".join(f"- {a.dept}: {a.answer} / {a.reason} / 맡을 일: {a.task or '-'}" for a in answers)
    prompt = (f"당신은 기획 부서 리더(PM)다. 부서 배정이 모호해 당신이 정한다. 이유: {why}\n[지시] {text[:800]}\n"
              f"[리더 답]\n{table}\n부서 id: {', '.join(ids)}\n"
              '정할 수 없으면 departments를 빈 목록으로 둔다. JSON 한 줄: {"departments": ["<부서 id>", ...], "reason": "<한 줄>"}')
    data = ask_json(llm, prompt, lambda d: isinstance(d, dict) and isinstance(d.get("departments"), list)
                    and all(x in ids for x in d["departments"]), stats)
    if not data or not data["departments"]:
        return None
    return list(dict.fromkeys(data["departments"]))


# ── 회의 필요 판단 (5-1 표) ──

@dataclass
class Plan:
    mode: str                                   # "solo" | "parallel_solo" | "meeting" | "brief"
    departments: list[str]                      # 실행에 들어가는 부서
    meeting_departments: list[str] = field(default_factory=list)
    agenda_items: list[str] = field(default_factory=list)
    reason: str = ""
    tasks: dict[str, str] = field(default_factory=dict)


def plan_run(answers: list[LeaderAnswer], chosen: list[str], decided: list[str], text: str) -> Plan:
    """회의는 2개 이상 부서가 함께 정할 것이 있을 때만 연다. 안건이 없는 부서는 들어가지 않는다."""
    by = {a.dept: a for a in answers}
    tasks = {d: by[d].task for d in chosen if d in by}
    if len(chosen) == 1:
        return Plan("solo", chosen, reason="필요한 부서가 1개", tasks=tasks)
    coord = {d: by[d].coordinate for d in chosen if d in by and by[d].coordinate}
    items = list(dict.fromkeys(c for cs in coord.values() for c in cs))
    rediscuss = bool(re.search(r"재논의|다시\s*논의|다시\s*정", text))
    if items and not rediscuss:
        fresh = [c for c in items if not any(_same_work(c, d) for d in decided)]
        if not fresh:
            return Plan("brief", chosen, agenda_items=items, reason="같은 작업에서 이미 결정된 안건 — 기존 결정을 브리핑", tasks=tasks)
        items = fresh
    in_meeting = [d for d in chosen if d in coord]
    if items and len(in_meeting) >= 2:
        return Plan("meeting", chosen, in_meeting, items, reason="2개 이상 부서가 함께 정할 것이 있음", tasks=tasks)
    if items and len(in_meeting) == 1:  # 한 부서만 조율을 원하면 상대가 될 부서를 같이 넣는다
        others = [d for d in chosen if d not in in_meeting][:1]
        return Plan("meeting", chosen, in_meeting + others, items, reason="다른 부서와 정할 것이 있음", tasks=tasks)
    return Plan("parallel_solo", chosen, reason="여러 부서가 필요하지만 함께 정할 것이 없음 — 부서별 단독 작업", tasks=tasks)


# ── 부서 안 토의 (5-4 "2층 회의" 1단계) ──

def member_prompt(dep: Department, m: Member, agenda: str, instruction: str, context: str) -> str:
    return "\n\n".join(x for x in (
        f"당신은 '{dep.name}' 부서의 {m.role}다. 관점: {m.focus}. {m.backstory}".strip(),
        CRITICAL, NO_ECHO,
        f"[안건] {agenda}", f"[지시 원문]\n{instruction[:1200]}" if instruction else "",
        context[:2500] if context else "",
        "[부서 안 토의 · 독립 발언] 리더와 다른 구성원의 의견은 보이지 않는다. 당신 관점의 입장, 근거, 위험을 "
        "300자 이내 한국어 불릿으로 쓴다.",
    ) if x)


def leader_merge_prompt(dep: Department, role: str, agenda: str, said: list[tuple[Member, str]]) -> str:
    body = "\n".join(f"- {m.role}({m.focus}): {t[:500]}" for m, t in said)
    return (f"당신은 '{dep.name}' 부서 리더({role})다. {CRITICAL}\n[안건] {agenda}\n[구성원 독립 발언]\n{body}\n"
            "부서 입장을 400자 이내로 정리한다. 구성원의 비판을 지우지 말고, 리더 입장과 다른 의견은 "
            "'부서 내 이견:' 줄에 누가 무엇을 말했는지 남긴다. 한국어 불릿.")


def substantive(text: str) -> bool:
    """동의만 하는 발언인가를 거른다. 위험, 조건, 반대, 대안 중 하나라도 있어야 기록한다."""
    return bool(text and _SUBSTANCE.search(text))


def internal_discussion(dep: Department, role: str, agenda: str, instruction: str, context: str,
                        llm: Llm, budget: Callable[[], float], timed: Callable[[Callable[[], str], float], str],
                        emit: Callable[..., None] | None = None) -> dict[str, Any]:
    """구성원 독립 발언 → 리더 정리. 기획 부서는 그룹 순서(product → project → strategy)로 돈다.
    → {"position": str, "said": [(persona, text)], "dropped": [persona], "dissent": [str]}"""
    said: list[tuple[Member, str]] = []
    dropped: list[str] = []
    for m in dep.all_members():
        if budget() <= 0:
            break
        try:
            t = timed(lambda m=m: llm(member_prompt(dep, m, agenda, instruction, context)), budget())
        except Exception as e:
            if emit:
                emit("meeting.notice", text=f"{dep.name} {m.role}: 발언 없음 ({e})")
            continue
        if substantive(t):
            said.append((m, t.strip()))
            if emit:
                emit("dept.utterance", text=f"[{dep.name} 부서 안 토의] {m.role}: {t.strip()[:300]}")
        else:
            dropped.append(m.persona_id)
            if emit:
                emit("meeting.notice", text=f"{dep.name} {m.role}: 동의만 하는 발언이라 기록하지 않음")
    if not said:
        return {"position": "", "said": [], "dropped": dropped, "dissent": []}
    try:
        pos = timed(lambda: llm(leader_merge_prompt(dep, role, agenda, said)), budget())
    except Exception:
        pos = "\n".join(f"- {m.role}: {t[:200]}" for m, t in said)  # 리더 정리가 안 되면 원문 발췌
    dissent = [ln.split(":", 1)[1].strip() for ln in pos.splitlines() if "부서 내 이견" in ln and ":" in ln]
    if emit:
        emit("dept.position", text=f"[{dep.name} 부서 입장] {pos.strip()[:400]}")
    return {"position": pos.strip(), "said": [(m.persona_id, t) for m, t in said], "dropped": dropped,
            "dissent": dissent}
