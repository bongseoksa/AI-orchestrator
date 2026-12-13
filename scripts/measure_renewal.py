"""리뉴얼 효과 측정 (docs/renewal.md 6장 "효과 지표", 관문 비교)

실제 로컬 모델(Ollama)로 두 가지를 잰다. 기록은 임시 워크스페이스 저장소(output/renewal/_live)에만 남긴다.
1. 리더 자기 배정: 정답을 붙인 지시 표본 → 배정 정확도, JSON 실패율, PM/사람 위임 수, 시간
2. 리뉴얼 회의 1건: R0 기준 측정과 같은 안건, 같은 3개 부서로 부서 안 토의 → 라운드 회의(5라운드/20분)
   → 남은 쟁점 결정안 → 호출 수, 시간, 멈춘 이유, 위임 보고서 여부, 시간 초과 발언 비율

산출물: output/renewal/effects.json, output/renewal/effects.md (R0 기준값과 나란히)
실행: python scripts/measure_renewal.py [--assign-only | --meeting-only]
"""

from __future__ import annotations

import json
import shutil
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src.core import departments as DP  # noqa: E402
from src.core import workspace as W  # noqa: E402
from src.gui import dispatch as D  # noqa: E402

OUT = ROOT / "output" / "renewal"
LIVE = OUT / "_live"

# 정답 표본(사람이 붙인 기대 부서). 정답 집합과 배정 집합이 같으면 맞음, 정답을 모두 포함하면 부분 맞음
SAMPLES = [
    ("면접 결과 화면에 점수 추이 그래프를 넣고 싶다. 화면 구성을 잡아줘", {"frontend"}),
    ("질문 생성 API 응답이 느리다. 원인 후보와 개선 방향을 정리해줘", {"backend"}),
    ("회원 학습 기록 테이블 인덱스를 점검해줘", {"data"}),
    ("다음 분기 MVP 범위를 정하고 일정을 잡자", {"planning"}),
    ("배포 파이프라인에 비밀값이 새는 곳이 없는지 봐줘", {"infra"}),
    ("결제 기능을 붙이려는데 API 계약과 화면 흐름을 같이 정하자", {"architecture", "frontend"}),
]

AGENDA = "지시 채팅에서 진행 중이던 작업을 이어 할 때 이전 결정을 어떻게 다시 넣을지"
INSTRUCTION = "작업 레지스트리 없이 지금 구조에서 가능한 방법과 한계를 정리해 주세요."
MEETING_LEADERS = ["product-manager", "fullstack-architect", "qa-engineer"]


def live_registry() -> None:
    shutil.rmtree(LIVE, ignore_errors=True)
    base = W.Registry()
    p = base.default
    p.storage = LIVE / "personal"
    p.sessions = LIVE / "personal" / "sessions"
    W.set_registry(base)


def measure_assign() -> dict:
    stats: dict[str, int] = {}
    calls = {"n": 0}
    base = D.dept_llm

    def counting(dep=None):
        f = base(dep)

        def g(p):
            calls["n"] += 1
            return f(p)
        return g
    D.dept_llm = counting
    rows = []
    t0 = time.monotonic()
    try:
        depts = DP.load()
        cat = D._catalog()
        roles = {i: cat[i].get("role", i) for i in cat}
        for text, expect in SAMPLES:
            t = time.monotonic()
            routed = D.route(text)  # 관문 결정: 라우터 후보 부서의 리더만 답한다
            cand = routed.get("agents") or []
            only = sorted({d.id for d in depts.values() if d.leader in cand}) or None
            ans = DP.leader_answers(depts, roles, text, None, "", lambda d: D.dept_llm(d), stats=stats, only=only)
            chosen = DP.chosen(ans)
            why = DP.needs_pm(ans)
            by = "리더"
            if why:
                picked = DP.pm_decide(D.dept_llm(depts["planning"]), depts, ans, text, why, stats)
                chosen, by = (picked, "PM") if picked else ([], "사람")
            plan = DP.plan_run(ans, chosen, [], text) if chosen else None
            got = set(chosen)
            rows.append({"text": text, "expect": sorted(expect), "got": sorted(got), "by": by, "why": why,
                         "exact": got == expect, "covers": expect <= got,
                         "mode": plan.mode if plan else "사람", "sec": round(time.monotonic() - t, 1),
                         "router": cand,
                         "answers": {a.dept: a.answer for a in ans}})
            print(f"  [assign] {text[:30]} → {sorted(got)} ({by}, {rows[-1]['sec']}초)", flush=True)
    finally:
        D.dept_llm = base
    n = len(rows)
    return {"samples": n, "exact": sum(r["exact"] for r in rows), "covers": sum(r["covers"] for r in rows),
            "by_pm": sum(r["by"] == "PM" for r in rows), "by_human": sum(r["by"] == "사람" for r in rows),
            "meetings_opened": sum(r["mode"] == "meeting" for r in rows),
            "json_fail": stats.get("json_fail", 0), "llm_calls": calls["n"],
            "total_sec": round(time.monotonic() - t0, 1), "rows": rows}


def measure_meeting() -> dict:
    calls: list[dict] = []
    notices: list[str] = []
    base_dept = D.dept_llm
    cat = D._catalog()
    base_speak = D._speak_with_crewai(cat)
    llm = D.get_llm(D.HIGH_PERF_MODEL)

    def dept_llm(dep=None):
        f = base_dept(dep)

        def g(p):
            t = time.monotonic()
            try:
                return f(p)
            finally:
                calls.append({"kind": "dept", "sec": round(time.monotonic() - t, 1)})
        return g

    def speak(aid, desc, expected):
        t = time.monotonic()
        try:
            return base_speak(aid, desc, expected)
        finally:
            calls.append({"kind": "speak", "agent": aid, "sec": round(time.monotonic() - t, 1)})

    def extract(p):
        t = time.monotonic()
        try:
            return str(llm.call(p))
        finally:
            calls.append({"kind": "extract", "sec": round(time.monotonic() - t, 1)})

    def emit(kind, **kw):
        if kind in ("meeting.notice", "agent.error", "dept.position"):
            notices.append(f"{kind}: {(kw.get('text') or kw.get('error') or '')[:200]}")

    D.dept_llm = dept_llm
    ws = W.registry().default
    run_id = f"effects_{datetime.now():%Y%m%d_%H%M%S}"
    t0 = time.monotonic()
    try:
        with W.run_scope(ws):
            pos = D.dept_discussion(MEETING_LEADERS, AGENDA, INSTRUCTION, "", D.TIME_LIMIT_SEC / 3, emit)
            t_dept = round(time.monotonic() - t0, 1)
            left = max(60.0, D.TIME_LIMIT_SEC - (time.monotonic() - t0))
            m = D.run_meeting(run_id, MEETING_LEADERS, AGENDA, INSTRUCTION, context=pos, speak=speak,
                              extract=extract, emit=emit, time_limit=left)
            t_meet = round(time.monotonic() - t0, 1)
            from src.core import tasks as TK
            task = TK.create(ws, AGENDA)
            cards = D.decide_open_issues(ws, task["task_id"], run_id, AGENDA, m, emit)
    finally:
        D.dept_llm = base_dept
    total = round(time.monotonic() - t0, 1)
    speaks = [c for c in calls if c["kind"] == "speak"]
    timeouts = sum(1 for u in m["utterances"] if (u.error or "").startswith(D.TIMEOUT_TEXT))
    return {"rounds": len(m["rounds"]), "stop_reason": m.get("stop_reason"), "dept_sec": t_dept,
            "meeting_end_sec": t_meet, "total_sec": total, "within_20min": t_meet <= D.TIME_CAP_SEC + 5,
            "dept_calls": sum(c["kind"] == "dept" for c in calls), "speak_calls": len(speaks),
            "extract_calls": sum(c["kind"] == "extract" for c in calls),
            "timeout_utterances": timeouts, "open_issues": len(m.get("open_issues") or []),
            "decision_cards": len(cards), "delegation_report": "위임 보고" in str(m["decisions"]),
            "has_dept_positions": bool(pos), "notices": notices[-30:], "calls": calls}


def report(res: dict) -> str:
    base = json.loads((OUT / "r0-baseline.json").read_text(encoding="utf-8"))
    lines = [f"# 리뉴얼 효과 측정 ({res['measured_at']}, {res['model']})", "",
             "R0 기준값과 비교한다. 정답 표본이 작아(6건) 배정 정확도는 방향만 본다.", ""]
    a = res.get("assign")
    if a:
        lines += ["## 리더 자기 배정", "", "| 지표 | 값 |", "|------|------|",
                  f"| 정답과 같음 | {a['exact']}/{a['samples']} |", f"| 정답 포함 | {a['covers']}/{a['samples']} |",
                  f"| PM이 정함 / 사람에게 | {a['by_pm']} / {a['by_human']} |",
                  f"| 회의가 열린 표본 | {a['meetings_opened']} |",
                  f"| JSON 실패(재시도 포함) / 호출 | {a['json_fail']} / {a['llm_calls']} |",
                  f"| 지시 1건 평균 배정 시간 | {round(a['total_sec'] / max(1, a['samples']), 1)}초 |", "",
                  "| 지시 | 기대 | 배정 | 누가 |", "|------|------|------|------|"]
        lines += [f"| {r['text'][:28]} | {', '.join(r['expect'])} | {', '.join(r['got']) or '-'} | {r['by']} |"
                  for r in a["rows"]]
        lines.append("")
    m = res.get("meeting")
    if m:
        lines += ["## 회의 비용 (같은 안건, 같은 3개 부서)", "", "| 지표 | R0 | 리뉴얼 |", "|------|------|------|",
                  f"| 라운드 | {base['rounds']} | {m['rounds']} |",
                  f"| 회의 시간 | {base['total_sec']}초 | {m['meeting_end_sec']}초(부서 토의 {m['dept_sec']}초 포함) |",
                  f"| 발언 호출 | {base['speak_calls']} | {m['speak_calls']} |",
                  f"| 쟁점 정리 호출 | {base['extract_calls']} | {m['extract_calls']} |",
                  f"| 부서 토의 호출 | - | {m['dept_calls']} |",
                  f"| 시간 초과 발언 | - | {m['timeout_utterances']} |",
                  f"| 20분 안에 끝남 | - | {'예' if m['within_20min'] else '아니오'} |",
                  f"| 멈춘 이유 | - | {m['stop_reason'] or '쟁점 정리 완료 또는 라운드 상한'} |",
                  f"| 남은 쟁점 → 결정 카드 | - | {m['open_issues']} → {m['decision_cards']} |", ""]
    return "\n".join(lines)


def main() -> None:
    only = sys.argv[1] if len(sys.argv) > 1 else ""
    live_registry()
    res = {"measured_at": datetime.now().isoformat(timespec="seconds"), "model": str(D.get_llm(D.HIGH_PERF_MODEL).model)}
    if only != "--meeting-only":
        res["assign"] = measure_assign()
    if only != "--assign-only":
        res["meeting"] = measure_meeting()
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "effects.json").write_text(json.dumps(res, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    (OUT / "effects.md").write_text(report(res), encoding="utf-8")
    print(report(res))


if __name__ == "__main__":
    main()
