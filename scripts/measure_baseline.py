"""리뉴얼 R0 — 기준 측정 (docs/renewal.md 6장 R0, 관문 비교용)

지금 라운드 회의(최대 3라운드)를 실제 로컬 모델로 한 번 돌려
발언 호출 수, 쟁점 정리 호출 수, 시간, 쟁점 JSON 실패 수를 잰다.
노션 사전 검토, 확인함 저장은 하지 않는다(회의 함수만 부른다).

산출물: output/renewal/r0-baseline.json
실행: python scripts/measure_baseline.py
"""

from __future__ import annotations

import json
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src.config.llm import HIGH_PERF_MODEL, get_llm  # noqa: E402
from src.gui import dispatch  # noqa: E402

AGENTS = ["product-manager", "fullstack-architect", "qa-engineer"]
AGENDA = "지시 채팅에서 진행 중이던 작업을 이어 할 때 이전 결정을 어떻게 다시 넣을지"
INSTRUCTION = "작업 레지스트리 없이 지금 구조에서 가능한 방법과 한계를 정리해 주세요."


def main() -> None:
    calls: list[dict] = []
    notices: list[str] = []
    cat = dispatch._catalog()
    base_speak = dispatch._speak_with_crewai(cat)
    llm = get_llm(HIGH_PERF_MODEL)

    def speak(aid: str, desc: str, expected: str) -> str:
        t = time.monotonic()
        try:
            return base_speak(aid, desc, expected)
        finally:
            calls.append({"kind": "speak", "agent": aid, "sec": round(time.monotonic() - t, 1)})

    def extract(prompt: str) -> str:
        t = time.monotonic()
        try:
            return str(llm.call(prompt))
        finally:
            calls.append({"kind": "extract", "sec": round(time.monotonic() - t, 1)})

    def emit(kind: str, **kw) -> None:
        if kind in ("meeting.notice", "agent.error"):
            notices.append(f"{kind}: {kw.get('text') or kw.get('error')}")

    t0 = time.monotonic()
    m = dispatch.run_meeting(f"baseline_{datetime.now():%Y%m%d_%H%M%S}", AGENTS, AGENDA, INSTRUCTION,
                             speak=speak, extract=extract, emit=emit)
    total = round(time.monotonic() - t0, 1)

    result = {
        "measured_at": datetime.now().isoformat(timespec="seconds"),
        "model": HIGH_PERF_MODEL,
        "agents": AGENTS,
        "agenda": AGENDA,
        "rounds": len(m["rounds"]),
        "total_sec": total,
        "speak_calls": sum(c["kind"] == "speak" for c in calls),
        "extract_calls": sum(c["kind"] == "extract" for c in calls),
        "issues_json_failures": sum("쟁점 정리에 실패" in n for n in notices),
        "empty_utterances": sum(not u.text for u in m["utterances"]),
        "calls": calls,
        "notices": notices,
    }
    out = ROOT / "output" / "renewal" / "r0-baseline.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    (out.parent / "r0-baseline-decisions.md").write_text(str(m["decisions"]), encoding="utf-8")
    print(json.dumps({k: v for k, v in result.items() if k != "calls"}, ensure_ascii=False, indent=2))
    print("산출물:", out)


if __name__ == "__main__":
    main()
