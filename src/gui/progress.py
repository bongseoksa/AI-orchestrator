"""실행 진행 판정 — GUI 상단 '진행중' 표시의 근거.

'진행중'은 지금 일이 실제로 움직인다는 증거가 있을 때만 낸다.
- 증거: Ollama 응답 조각이 최근 LIVE_SEC 안에 들어왔다(`src/config/llm.py`의 ACTIVITY_HOOKS, 생각 단계 포함),
  또는 도구가 실행 중이다(시작했고 아직 끝나지 않았고 TOOL_MAX_SEC를 넘지 않았다).
  조각 신호는 `get_llm()`이 stream=True와 ActivityInterceptor로 부를 때만 온다.
- 끝낼 수 없는 상태는 '진행중'이 아니다(stalled): Ollama 서버에 닿지 않음, LLM 호출이 제한 시간을 넘김,
  도구가 TOOL_MAX_SEC를 넘김, 진행 중인 호출도 도구도 없이 신호가 끊김.
- 그 사이(호출은 나갔지만 토큰이 아직 없음: Ollama 대기열, 프롬프트 처리)는 waiting으로 따로 둔다.

리스너(`src/gui/listener.py`)가 신호를 넣고, 러너(`src/gui/runner.py`)가 실행마다 초기화하고,
서버(`/api/status`)가 snapshot()을 내보낸다. LLM을 쓰지 않는다.
"""

from __future__ import annotations

import threading
import time
from typing import Any, Callable

from src.config.llm import ACTIVITY_HOOKS, LLM_TIMEOUT_SEC, _fetch_models

LIVE_SEC = 15         # 마지막 토큰 뒤 이 시간 안이면 진행중
TOOL_MAX_SEC = 300    # 도구 한 번이 이보다 길면 멈춤으로 본다
QUIET_MAX_SEC = 60    # 호출도 도구도 없이 신호가 이만큼 끊기면 멈춤으로 본다
OLLAMA_CHECK_SEC = 5  # Ollama 서버 점검 주기(캐시)


class ProgressTracker:
    def __init__(self, ping: Callable[[], bool] | None = None, clock: Callable[[], float] = time.monotonic) -> None:
        self._lock = threading.Lock()
        self._clock = clock
        self._ping = ping or (lambda: _fetch_models(timeout=2) is not None)
        self._ollama: tuple[float, bool] | None = None
        self.reset()

    def reset(self) -> None:
        """실행 하나가 시작될 때 부른다. 이전 실행의 신호를 버린다."""
        with self._lock:
            now = self._clock()
            self._run_start = now
            self._calls: dict[str, float] = {}   # call_id → 시작 시각
            self._tools: dict[str, float] = {}   # 도구 키 → 시작 시각
            self._last_token: float | None = None
            self._last_signal = now

    # ── 리스너가 넣는 신호 ──

    def llm_started(self, call_id: str) -> None:
        with self._lock:
            now = self._clock()
            self._calls[call_id or f"_{now}"] = now
            self._last_signal = now

    def llm_token(self, path: str = "") -> None:
        """Ollama 응답 조각 하나가 들어왔다(ACTIVITY_HOOKS). 모델 목록 조회 같은 비생성 요청은 뺀다."""
        if path and not path.endswith(("/chat/completions", "/completions", "/api/chat", "/api/generate")):
            return
        with self._lock:
            self._last_token = self._last_signal = self._clock()

    def llm_ended(self, call_id: str) -> None:
        with self._lock:
            self._calls.pop(call_id, None)
            self._last_signal = self._clock()

    def tool_started(self, key: str) -> None:
        with self._lock:
            now = self._clock()
            self._tools[key] = now
            self._last_signal = now

    def tool_ended(self, key: str) -> None:
        with self._lock:
            self._tools.pop(key, None)
            self._last_signal = self._clock()

    # ── 판정 ──

    def _ollama_up(self, now: float) -> bool:
        if self._ollama is None or now - self._ollama[0] > OLLAMA_CHECK_SEC:
            self._ollama = (now, bool(self._ping()))
        return self._ollama[1]

    def snapshot(self, busy: bool) -> dict[str, Any]:
        """state: idle | active(진행중) | waiting | stalled. reason은 사람이 읽는 문장."""
        if not busy:
            return {"state": "idle", "reason": ""}
        now = self._clock()
        with self._lock:
            calls = list(self._calls.values())
            tools = list(self._tools.values())
            last_token, last_signal, run_start = self._last_token, self._last_signal, self._run_start

        if not self._ollama_up(now):
            return {"state": "stalled", "reason": "Ollama 서버에 연결할 수 없습니다. `ollama serve`가 떠 있는지 확인하세요."}
        oldest_call = min(calls) if calls else None
        if oldest_call is not None and now - oldest_call > LLM_TIMEOUT_SEC + 30:
            return {"state": "stalled", "reason": f"모델 호출이 제한 시간({LLM_TIMEOUT_SEC}초)을 넘겼습니다."}
        oldest_tool = min(tools) if tools else None
        if oldest_tool is not None and now - oldest_tool > TOOL_MAX_SEC:
            return {"state": "stalled", "reason": f"도구 실행이 {int(now - oldest_tool)}초째 끝나지 않았습니다."}

        # 호출과 호출 사이(파싱, 다음 호출 준비)는 짧다. 토큰이 방금 왔으면 그 사이도 진행중으로 둔다
        if last_token is not None and now - last_token <= LIVE_SEC:
            return {"state": "active", "reason": "모델이 응답을 쓰는 중입니다."}
        if tools:
            return {"state": "active", "reason": "도구를 실행하는 중입니다."}
        if calls:
            return {"state": "waiting", "reason": f"모델 응답을 {int(now - oldest_call)}초째 기다리는 중입니다(대기열 또는 프롬프트 처리)."}
        if now - last_signal > QUIET_MAX_SEC:
            what = "시작 뒤" if last_signal == run_start else "마지막 신호 뒤"
            return {"state": "stalled", "reason": f"{what} {int(now - last_signal)}초째 모델 호출도 도구 실행도 없습니다."}
        return {"state": "waiting", "reason": "다음 단계를 준비하는 중입니다."}


tracker = ProgressTracker()
ACTIVITY_HOOKS.append(tracker.llm_token)
