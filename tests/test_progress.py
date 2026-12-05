"""진행 판정 자가검증 — 실행: python tests/test_progress.py

LLM, Ollama, 노션 호출 없음. 시계와 Ollama 점검을 가짜로 바꿔 상태 규칙만 본다(src/gui/progress.py).
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.config.llm import LLM_TIMEOUT_SEC
from src.gui import progress as P

PASS = []


def check(name, fn):
    fn()
    PASS.append(name)
    print(f"  ok  {name}")


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def make(up=True):
    c = Clock()
    state = {"up": up}
    tr = P.ProgressTracker(ping=lambda: state["up"], clock=c)
    return tr, c, state


def st(tr):
    return tr.snapshot(True)["state"]


def t_idle_when_not_busy():
    tr, c, _ = make()
    tr.llm_started("a"); tr.llm_token()
    assert tr.snapshot(False)["state"] == "idle"


def t_waiting_until_first_token():
    # 호출은 나갔지만 응답 조각이 아직 없다(Ollama 대기열, 프롬프트 처리) → 진행중이 아니다
    tr, c, _ = make()
    tr.llm_started("a")
    c.t += 30
    assert st(tr) == "waiting"


def t_active_on_token_then_expires():
    tr, c, _ = make()
    tr.llm_started("a")
    c.t += 5; tr.llm_token("/v1/chat/completions")
    assert st(tr) == "active"
    c.t += P.LIVE_SEC + 1  # 호출은 열려 있는데 조각이 끊겼다
    assert st(tr) == "waiting"


def t_non_generation_request_is_not_progress():
    tr, c, _ = make()
    tr.llm_started("a")
    tr.llm_token("/api/tags")
    assert st(tr) == "waiting", "모델 목록 조회는 진행 증거가 아니다"


def t_tool_running_is_active_until_limit():
    tr, c, _ = make()
    tr.tool_started("PM:read_file")
    assert st(tr) == "active"
    c.t += P.TOOL_MAX_SEC + 1
    assert st(tr) == "stalled"
    tr.tool_ended("PM:read_file")
    c.t += 1
    assert st(tr) == "waiting"


def t_ollama_down_is_stalled_even_with_recent_token():
    tr, c, s = make()
    tr.llm_started("a"); tr.llm_token()
    s["up"] = False
    c.t += P.OLLAMA_CHECK_SEC + 1  # 점검 캐시가 지나야 다시 본다
    tr.llm_token()
    snap = tr.snapshot(True)
    assert snap["state"] == "stalled" and "Ollama" in snap["reason"]


def t_call_over_timeout_is_stalled():
    tr, c, _ = make()
    tr.llm_started("a")
    c.t += LLM_TIMEOUT_SEC + 31
    assert st(tr) == "stalled"


def t_quiet_without_calls_is_stalled():
    tr, c, _ = make()
    c.t += P.QUIET_MAX_SEC - 1
    assert st(tr) == "waiting"
    c.t += 2
    assert st(tr) == "stalled"


def t_ended_call_does_not_count():
    tr, c, _ = make()
    tr.llm_started("a"); tr.llm_ended("a")
    c.t += P.QUIET_MAX_SEC + 1
    assert st(tr) == "stalled"


def t_reset_drops_previous_run():
    tr, c, _ = make()
    tr.llm_started("old")
    c.t += LLM_TIMEOUT_SEC + 100
    assert st(tr) == "stalled"
    tr.reset()
    assert st(tr) == "waiting"


def t_hook_registered():
    from src.config.llm import ACTIVITY_HOOKS
    assert P.tracker.llm_token in ACTIVITY_HOOKS


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("t_") and callable(fn):
            check(name[2:], fn)
    print(f"\n{len(PASS)} passed")
