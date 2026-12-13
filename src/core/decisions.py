"""쟁점 분류, 결정안, 사람 컨펌, 기록 대조 (docs/renewal.md 5-5, 5-6 "기록 대조", 목표 7)

회의가 끝나도 쟁점이 남으면:
  쟁점 분류(개발 / 비개발 / 둘 다) → 개발은 아키텍처 부서, 비개발은 기획 부서가 결정안
  (쟁점별: 선택안, 근거, 버린 안, 위험) → 기획 결정안은 strategy 그룹의 시장성 검토
  → 쟁점마다 사람 "결정 컨펌" 카드(승인 / 수정 / 반려(재논의))
반려된 쟁점만 작업의 미결("재논의")로 남아 다음 회의 맥락에 들어간다.
에이전트가 사람 컨펌 없이 미합의 쟁점을 확정하지 않는다(10장).

기록 대조: 같은 대상, 같은 키워드(백틱 식별자)의 다른 부서 기록을 코드가 나란히 놓는다.
충돌인지 판정하지 않고 사람에게 방향성 확인 카드를 올린다. 같은 두 출처는 한 번만 보낸다.
실행 부서(쓰기 권한) 기록은 결정된 계약을 따른 것이라 대조하지 않는다.
"""

from __future__ import annotations

import re
from typing import Any, Callable

from src.core import human as H
from src.core import storage
from src.core import tasks as T
from src.core.departments import ask_json
from src.core.workspace import Workspace

DOMAINS = ("개발", "비개발", "둘 다")
Llm = Callable[[str], str]


def classify_issues(llm: Llm, agenda: str, issues: list[dict[str, Any]],
                    stats: dict[str, int] | None = None) -> list[dict[str, Any]]:
    if not issues:
        return []
    listing = "\n".join(f"{i}. {x['topic']}" for i, x in enumerate(issues))
    prompt = (f"[안건] {agenda}\n[남은 쟁점]\n{listing}\n"
              "쟁점마다 종류를 정한다. 개발: 코드, 구조, API, 데이터, 인프라. 비개발: 범위, 일정, 사용자, 시장, 운영.\n"
              '둘 다면 개발 부분과 비개발 부분을 나눠 적는다. JSON 한 줄: {"items": [{"i": 0, "domain": "개발|비개발|둘 다", '
              '"dev": "<개발 부분>", "nondev": "<비개발 부분>"}]}')
    data = ask_json(llm, prompt, lambda d: isinstance(d, dict) and isinstance(d.get("items"), list)
                    and all(isinstance(x, dict) and x.get("domain") in DOMAINS for x in d["items"]), stats)
    out = []
    got = {x.get("i"): x for x in (data or {}).get("items", []) if isinstance(x.get("i"), int)}
    for i, iss in enumerate(issues):
        x = got.get(i)
        if not x:  # 분류 실패 → 둘 다로 보고 나란히 올린다(사람이 본다)
            out.append({**iss, "domain": "둘 다", "dev": iss["topic"], "nondev": iss["topic"], "unclassified": True})
        else:
            out.append({**iss, "domain": x["domain"], "dev": str(x.get("dev") or iss["topic"]),
                        "nondev": str(x.get("nondev") or iss["topic"])})
    return out


def _proposal_prompt(dept_name: str, role: str, agenda: str, topic: str, transcript_hint: str) -> str:
    return (f"당신은 {dept_name} 부서 리더({role})이고 이 쟁점의 결정안을 낸다. 최종 결정은 사람이 컨펌한다.\n"
            f"[안건] {agenda}\n[쟁점] {topic}\n[회의 요약]\n{transcript_hint[:2500]}\n"
            'JSON 한 줄: {"choice": "<선택안>", "basis": "<근거>", "rejected": "<버린 안과 이유>", "risk": "<위험>"}')


def _valid_proposal(d: Any) -> bool:
    return isinstance(d, dict) and all(str(d.get(k, "")).strip() for k in ("choice", "basis"))


def propose(llm_for: Callable[[str], Llm], roles: dict[str, str], agenda: str, issue: dict[str, Any],
            hint: str, stats: dict[str, int] | None = None) -> list[dict[str, Any]]:
    """쟁점 1건 → 결정안 1~2개(둘 다면 개발, 비개발 각각)."""
    jobs = []
    if issue["domain"] in ("개발", "둘 다"):
        jobs.append(("개발", "architecture", "아키텍처", "fullstack-architect", issue.get("dev") or issue["topic"]))
    if issue["domain"] in ("비개발", "둘 다"):
        jobs.append(("비개발", "planning", "기획", "product-manager", issue.get("nondev") or issue["topic"]))
    out = []
    for domain, dept, name, leader, topic in jobs:
        data = ask_json(llm_for(dept), _proposal_prompt(name, roles.get(leader, leader), agenda, topic, hint),
                        _valid_proposal, stats)
        prop = {"domain": domain, "dept": dept, "topic": topic, "ok": data is not None, **(data or {})}
        if domain == "비개발" and data is not None:  # 확정 전 시장성 검토(agents/strategy-manager.yaml)
            review = ask_json(llm_for("planning"),
                              f"당신은 전략 관리자다. 아래 비개발 결정안의 시장성을 검토한다.\n[쟁점] {topic}\n"
                              f"[결정안] {data.get('choice')}\n[근거] {data.get('basis')}\n"
                              'JSON 한 줄: {"market": "<시장성 검토 한두 줄>", "concern": "<걱정되는 점, 없으면 빈 문자열>"}',
                              lambda d: isinstance(d, dict) and "market" in d, stats)
            prop["market_review"] = review or {"market": "검토 실패", "concern": ""}
        out.append(prop)
    return out


def confirm_cards(ws: Workspace, task_id: str, run_id: str, agenda: str,
                  proposals: list[dict[str, Any]]) -> list[dict[str, Any]]:
    cards = []
    for p in proposals:
        if not p.get("ok"):
            why = (f"[{p['domain']}] {p['topic']} — {p['dept']} 부서가 결정안을 내지 못했습니다"
                   + (f"({p['error']})" if p.get("error") else "") + ". 사람이 정해 주세요.")
            opts = [{"key": "rediscuss", "label": "회의에서 재논의"}, {"key": "free", "label": "직접 결정(메모에 적기)"}]
        else:
            why = (f"[{p['domain']}] {p['topic']}\n선택안: {p.get('choice')}\n근거: {p.get('basis')}\n"
                   f"버린 안: {p.get('rejected', '-')}\n위험: {p.get('risk', '-')}"
                   + (f"\n시장성 검토: {p['market_review'].get('market')}"
                      + (f" / 걱정: {p['market_review'].get('concern')}" if p["market_review"].get("concern") else "")
                      if p.get("market_review") else ""))
            opts = [{"key": "approve", "label": "승인"}, {"key": "free", "label": "수정(메모에 고친 결정)"},
                    {"key": "rediscuss", "label": "반려(재논의)"}]
        cards.append(H.ask(ws, "decision", f"결정 컨펌: {agenda}", why, opts, refs=[f"run:{run_id}"],
                           run_id=run_id, task_id=task_id, payload={"proposal": p, "agenda": agenda}))
    return cards


def on_decision(item: dict[str, Any]) -> dict[str, Any]:
    """사람 답 → 작업 기록. 승인/수정은 결정, 반려는 '재논의' 미결로 다음 회의에 넘긴다."""
    from src.core.workspace import registry
    ws = registry().get(item["workspace"])
    tid, p = item.get("task_id"), item["payload"].get("proposal", {})
    ans = item["answer"]
    if not tid:
        return {"error": "작업 없음"}
    if ans["choice"] == "approve":
        T.append(ws, tid, "decisions", {"run_id": item.get("run_id"), "text": f"{p.get('topic')}: {p.get('choice')}",
                                        "by": "사람 컨펌", "dept": p.get("dept")})
        return {"recorded": "결정"}
    if ans["choice"] == "free":
        T.append(ws, tid, "decisions", {"run_id": item.get("run_id"),
                                        "text": f"{p.get('topic')}: {ans.get('note') or '(메모 없음)'}",
                                        "by": "사람 수정", "dept": p.get("dept")})
        return {"recorded": "사람 수정"}
    T.append(ws, tid, "open_items", {"run_id": item.get("run_id"), "kind": "미결",
                                     "text": f"재논의: {p.get('topic')}", "done": False, "rediscuss": True})
    return {"recorded": "재논의"}


# ── 기록 대조 (5-6) ──

_IDENT = re.compile(r"`([A-Za-z_][\w.-]{1,60})`")


def identifiers(text: str) -> set[str]:
    return set(_IDENT.findall(text or ""))


def _norm_depts(ids: list[str]) -> list[str]:
    """원장에는 리더 id가 남는다. 부서 id로 맞춘다(부서가 없는 에이전트는 id 그대로)."""
    from src.core.departments import by_leader, load
    try:
        by = by_leader(load())
    except Exception:
        return sorted(set(ids))
    return sorted({by[i].id if i in by else i for i in ids})


def _executors() -> set[str]:
    """실행 부서(쓰기 권한, 예: 코드 생성)의 부서 id와 구성원 id. 실행은 결정된 계약을 따르므로 기록 대조에서 뺀다."""
    from src.core.departments import load
    try:
        deps = load()
    except Exception:
        return set()
    out: set[str] = set()
    for d in deps.values():
        if d.write:
            out |= {d.id, *d.mention_only, *(m.persona_id for m in d.all_members())}
    return out


def compare_records(ws: Workspace, task: dict[str, Any], rec: dict[str, Any],
                    departments: list[str]) -> list[dict[str, Any]]:
    """방금 끝난 실행 기록(rec)과, 같은 대상의 다른 부서 종료 기록을 같은 식별자로 나란히 놓는다.
    판정하지 않는다. 같은 대상, 같은 부서 쌍, 같은 식별자 묶음은 한 번만 보낸다(재논의 실행이 카드를 되풀이하지 않게)."""
    from src.core import followup as F
    departments = _norm_depts(departments)
    executors = _executors()
    if departments and set(departments) <= executors:
        return []  # 실행 기록은 대조하지 않는다
    target = task.get("target")
    mine = identifiers(rec.get("excerpt", "")) | identifiers(" ".join(rec.get("decisions", [])))
    if not target or not mine:
        return []
    sent_path = ws.storage / "_orchestration" / "alerts" / "sent.json"
    sent = set((storage.read_json(sent_path, {}) or {}).get("pairs", []))
    cards = []
    for t in T.all_tasks(ws):
        if t.get("target") != target:
            continue
        for other in F.ledger(ws, t["task_id"]):
            if other["type"] != "done" or other.get("run_id") == rec.get("run_id"):
                continue
            other_deps = _norm_depts(next((r.get("departments", []) for r in F.ledger(ws, t["task_id"])
                                           if r["type"] == "assigned" and r.get("run_id") == other.get("run_id")), []))
            if not other_deps or set(other_deps) <= set(departments) or set(other_deps) <= executors:
                continue  # 같은 부서끼리, 실행 기록과는 대조하지 않는다
            common = mine & (identifiers(other.get("excerpt", "")) | identifiers(" ".join(other.get("decisions", []))))
            if not common:
                continue
            pair = "|".join([str(target), ",".join(sorted(set(departments) | set(other_deps))), ",".join(sorted(common))])
            if pair in sent:
                continue
            sent.add(pair)
            why = (f"같은 대상 `{target}`에서 같은 식별자({', '.join(sorted(common)[:5])})를 다룬 두 기록입니다. "
                   "충돌인지는 판정하지 않았습니다.\n"
                   f"A ({', '.join(departments)}, run:{rec['run_id']}): {rec.get('excerpt', '')[:300]}\n"
                   f"B ({', '.join(other_deps)}, run:{other['run_id']}): {other.get('excerpt', '')[:300]}")
            cards.append(H.ask(ws, "direction", "방향성 확인(기록 대조)", why,
                               [{"key": "A", "label": "A 기준"}, {"key": "B", "label": "B 기준"},
                                {"key": "both", "label": "둘 다 유지"}, {"key": "rediscuss", "label": "회의에서 재논의"}],
                               refs=[f"run:{rec['run_id']}", f"run:{other['run_id']}"], task_id=task["task_id"],
                               payload={"target": target, "departments": sorted(set(departments) | set(other_deps)),
                                        "a": rec.get("run_id"), "b": other.get("run_id"), "held": []}))
    if cards:
        storage.write_json(sent_path, {"pairs": sorted(sent)})
    return cards


def holding_direction(ws: Workspace, target: str | None, departments: list[str]) -> dict[str, Any] | None:
    """같은 대상, 같은 부서가 걸린 방향 확인 대기 항목이 있으면 그 항목. 다른 실행은 계속된다."""
    if not target:
        return None
    for item in H.pending(ws):
        if item["kind"] == "direction" and item["payload"].get("target") == target \
                and set(item["payload"].get("departments", [])) & set(departments):
            return item
    return None


def hold(ws: Workspace, item_id: str, text: str) -> None:
    """방향 확인을 기다리는 동안 들어온 지시를 그 항목에 걸어 둔다. 답이 오면 다시 낸다."""
    p = ws.storage / "_human" / f"{item_id}.json"

    def fn(d: dict[str, Any]) -> None:
        d.setdefault("payload", {}).setdefault("held", []).append(text)
    storage.update_json(p, fn)
