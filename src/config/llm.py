"""LLM 설정 — Ollama 로컬 모델만 사용 (무료, 전부 Apache 2.0)

모델 선정 기준 (M4 Pro 48GB, 273 GB/s 대역폭):
- 라이선스: Apache 2.0 (상업적 사용 무제한)
- Tool-call 신뢰도: 에이전트 프레임워크 호환성
- 응답 속도: Ollama+MLX 기준 tok/s
- RAM 사용량: 48GB 내에서 여유 확보

모델 비교 (2026-07):
| 모델              | 타입  | 활성   | RAM    | 속도       | Tool-call | 용도                               |
|-------------------|-------|--------|--------|------------|-----------|------------------------------------|
| gemma4:26b        | MoE   | 4B     | ~15GB  | ~70-80t/s  | ~90%      | 선택, ORCH_HIGH_PERF_MODEL로 지정  |
| gemma4:12b        | Dense | 12B    | ~6.6GB | ~80-90t/s  | ~90%      | 기본, 모든 Crew, GUI (두 슬롯 모두)|
| qwen3:8b          | Dense | 8B     | ~5.2GB | ~120+t/s   | ~85%      | 빠른 반복 (FAST_MODEL, 미사용)     |
| qwen3.5:35b-a3b   | MoE   | 3B     | ~20GB  | ~70-80t/s  | 85%       | 코딩 특화 (후보, 미사용)           |
| qwen3:14b         | Dense | 14B    | ~9GB   | ~60-70t/s  | 85-90%    | 범용 대안 (후보, 미사용)           |

참고: https://huggingface.co/blog/daya-shankar/open-source-llms
"""

import json
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict

import httpx
from crewai import LLM
from crewai.llms.hooks.base import BaseInterceptor

# 기본 모델: Gemma 4 12B (Tier 2) — get_llm()의 기본값이자 미설치 모델의 대체, GUI 라우터가 사용
DEFAULT_MODEL = "ollama/gemma4:12b"

# 고성능 슬롯 (Tier 1) — 모든 Crew와 GUI 회의가 사용.
# 기본은 gemma4:12b다(개발 장비에서 26b를 쓰지 않는다). 26b를 쓸 수 있는 장비에서는
# 셸 환경변수로 바꾼다: ORCH_HIGH_PERF_MODEL=gemma4:26b python main.py gui
HIGH_PERF_MODEL = "ollama/" + (os.environ.get("ORCH_HIGH_PERF_MODEL") or "gemma4:12b").removeprefix("ollama/")

# 빠른 반복 모델: Qwen3 8B — 간단한 태스크, 최고 속도 (현재 쓰는 곳 없음)
FAST_MODEL = "ollama/qwen3:8b"

# 로컬 Ollama 서버만 쓴다. CrewAI는 Ollama를 OpenAI 호환 클라이언트(`/v1`)로 부르므로
# 서버가 꺼져 있으면 "Failed to connect to OpenAI API"로 보인다. 실제 OpenAI 호출이 아니다.
OLLAMA_BASE_URL = "http://localhost:11434"

# `ollama serve` 자동 기동 후 기다리는 시간(초)
OLLAMA_START_WAIT_SEC = 20

# 호출 1건의 상한. 로컬 모델이 같은 말을 끝없이 이어 쓰면 실행이 멈춘 것처럼 보이므로 막는다.
# 셸 환경변수로 바꾼다: ORCH_MAX_TOKENS, ORCH_LLM_TIMEOUT_SEC
MAX_TOKENS = int(os.environ.get("ORCH_MAX_TOKENS") or 4096)
LLM_TIMEOUT_SEC = int(os.environ.get("ORCH_LLM_TIMEOUT_SEC") or 600)

# gemma4는 기본으로 생각(thinking)을 켠다. 생각이 max_tokens를 다 써 버리면 본문이 비어 돌아온다
# ("The provider returned no content", 호출마다 약 2분). 기본은 끈다(reasoning_effort="none").
# `think: false`는 Ollama OpenAI 호환 경로에서 듣지 않는다. 켜려면 셸 환경변수 ORCH_THINKING=1
THINKING = (os.environ.get("ORCH_THINKING") or "").lower() in ("1", "true", "yes")

# ── 응답 수신 신호 ──
# get_llm()은 응답을 스트리밍으로 받고, Ollama에서 응답 조각이 들어올 때마다 아래 훅을 부른다.
# 생각(reasoning) 단계의 조각도 센다. CrewAI 이벤트는 본문(content) 조각만 내보내서
# 생각하는 동안에는 아무 신호가 없기 때문이다. GUI 진행 표시가 쓴다(`src/gui/progress.py`).
# 훅은 (url 경로) 하나를 받는다. 훅의 예외는 삼킨다(LLM 호출을 멈추면 안 된다).
ACTIVITY_HOOKS: list[Callable[[str], None]] = []


def _notify_activity(path: str) -> None:
    for hook in list(ACTIVITY_HOOKS):
        try:
            hook(path)
        except Exception:
            pass


class _ActivityStream(httpx.SyncByteStream):
    def __init__(self, inner: Any, path: str) -> None:
        self._inner, self._path = inner, path

    def __iter__(self):
        for chunk in self._inner:
            _notify_activity(self._path)
            yield chunk

    def close(self) -> None:
        self._inner.close()


class _AsyncActivityStream(httpx.AsyncByteStream):
    def __init__(self, inner: Any, path: str) -> None:
        self._inner, self._path = inner, path

    async def __aiter__(self):
        async for chunk in self._inner:
            _notify_activity(self._path)
            yield chunk

    async def aclose(self) -> None:
        await self._inner.aclose()


def _path_of(response: httpx.Response) -> str:
    """응답의 요청 경로. 전송 계층에서는 response.request가 아직 비어 있을 수 있어 접근하면 RuntimeError가 난다."""
    try:
        return response.request.url.path
    except RuntimeError:
        return ""


class ActivityInterceptor(BaseInterceptor[httpx.Request, httpx.Response]):
    """Ollama 응답 본문이 조각으로 들어올 때마다 ACTIVITY_HOOKS를 부른다. 요청과 응답 내용은 바꾸지 않는다."""

    def on_outbound(self, message: httpx.Request) -> httpx.Request:
        return message

    def on_inbound(self, message: httpx.Response) -> httpx.Response:
        message.stream = _ActivityStream(message.stream, _path_of(message))
        return message

    async def aon_outbound(self, message: httpx.Request) -> httpx.Request:
        return message

    async def aon_inbound(self, message: httpx.Response) -> httpx.Response:
        message.stream = _AsyncActivityStream(message.stream, _path_of(message))
        return message


# 자동 기동할 때 Ollama 컨텍스트 길이 (16GB 장비 기준). 이미 떠 있는 서버에는 적용되지 않는다
OLLAMA_CONTEXT_LENGTH = os.environ.get("OLLAMA_CONTEXT_LENGTH") or "16384"

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent

# Ollama에 설치된 모델 캐시 (프로세스 내, 조회에 성공했을 때만 채운다)
_available_models: set[str] | None = None


class LocalLLMUnavailable(RuntimeError):
    """로컬 Ollama를 쓸 수 없을 때. 외부 API로 대체하지 않고 이 오류로 멈춘다."""


def _fetch_models(timeout: float = 5) -> set[str] | None:
    """Ollama 서버의 설치 모델 목록. 서버에 닿지 못하면 None."""
    try:
        req = urllib.request.Request(f"{OLLAMA_BASE_URL}/api/tags")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read())
        return {m["name"] for m in data.get("models", [])}
    except (urllib.error.URLError, OSError):
        return None
    except (json.JSONDecodeError, KeyError) as e:
        print(f"  [LLM] Ollama 응답 파싱 실패: {e}", file=sys.stderr)
        return None


def _start_ollama() -> bool:
    """`ollama serve`를 백그라운드로 띄운다. 실행 파일이 없으면 False."""
    exe = shutil.which("ollama")
    if not exe:
        return False
    log_dir = PROJECT_ROOT / "logs"
    log_dir.mkdir(exist_ok=True)
    log = open(log_dir / "ollama-serve.log", "ab")  # noqa: SIM115 — 자식 프로세스가 계속 쓴다
    env = {**os.environ, "OLLAMA_CONTEXT_LENGTH": OLLAMA_CONTEXT_LENGTH}
    subprocess.Popen([exe, "serve"], stdout=log, stderr=log, stdin=subprocess.DEVNULL,
                     start_new_session=True, env=env)
    print("  [LLM] Ollama 서버가 꺼져 있어 `ollama serve`를 띄웠습니다", file=sys.stderr)
    return True


def ensure_ollama(auto_start: bool = True) -> set[str]:
    """로컬 Ollama 서버가 떠 있고 모델이 하나 이상 있는지 확인한다. 반환: 설치 모델 이름 집합.

    서버가 꺼져 있으면 auto_start일 때 `ollama serve`를 띄우고 기다린다.
    끝내 쓸 수 없으면 LocalLLMUnavailable. 외부 LLM으로 넘어가지 않는다.
    """
    global _available_models
    # 캐시가 있어도 서버가 살아 있는지는 매번 본다(가볍다). 실행 중에 서버가 내려가면 다시 띄운다
    models = _fetch_models(timeout=2)
    if models is None and auto_start and _start_ollama():
        deadline = time.monotonic() + OLLAMA_START_WAIT_SEC
        while models is None and time.monotonic() < deadline:
            time.sleep(1)
            models = _fetch_models(timeout=2)

    if models is None:
        raise LocalLLMUnavailable(
            f"로컬 Ollama 서버({OLLAMA_BASE_URL})에 연결할 수 없습니다. "
            "터미널에서 `ollama serve`를 실행한 뒤 다시 시도하세요. "
            "(CrewAI가 Ollama를 OpenAI 호환 방식으로 불러 'OpenAI API' 오류로 보일 수 있습니다. 외부 API는 쓰지 않습니다)"
        )
    if not models:
        raise LocalLLMUnavailable(
            f"Ollama에 설치된 모델이 없습니다. `ollama pull {DEFAULT_MODEL.removeprefix('ollama/')}`로 받으세요."
        )
    _available_models = models
    return models


def _get_available_models() -> set[str]:
    """설치 모델 목록. 서버에 닿지 못하면 빈 집합(예외 없음)."""
    try:
        return ensure_ollama(auto_start=False)
    except LocalLLMUnavailable:
        return set()


def _is_model_available(model: str) -> bool:
    """Ollama에 해당 모델이 설치되어 있는지 확인한다."""
    ollama_name = model.removeprefix("ollama/")
    return ollama_name in _get_available_models()


def resolve_model(requested: str, available: set[str]) -> str:
    """요청 모델 → 실제로 쓸 모델. 미설치면 DEFAULT_MODEL, 그것도 없으면 LocalLLMUnavailable."""
    if not requested.startswith("ollama/"):
        raise ValueError(f"로컬 Ollama 모델만 쓸 수 있습니다(ollama/ 접두사): {requested}")
    if requested.removeprefix("ollama/") in available:
        return requested
    default_name = DEFAULT_MODEL.removeprefix("ollama/")
    if default_name in available:
        print(f"  [LLM fallback] {requested.removeprefix('ollama/')} 미설치 → {default_name} 사용")
        return DEFAULT_MODEL
    raise LocalLLMUnavailable(
        f"{requested.removeprefix('ollama/')}와 대체 모델 {default_name}이 모두 Ollama에 없습니다. "
        f"`ollama pull {default_name}`로 받으세요. (설치된 모델: {', '.join(sorted(available))})"
    )


def get_llm(model: str | None = None, model_type_map: Dict[str, str] | None = None) -> LLM:
    """
    로컬 Ollama LLM 인스턴스 반환. Ollama를 쓸 수 없으면 LocalLLMUnavailable (외부 API 대체 없음).

    Args:
        model: 요청할 모델명 (e.g., 'ollama/gemma4:12b')
        model_type_map: 특정 타입(high_perf)을 매핑하는 사전.
                        예: {'high_perf': 'ollama/gemma4:26b'}
    """
    requested = model or DEFAULT_MODEL

    # 타입 기반 매핑 처리 (Dependency Injection Interface)
    if model_type_map and not requested.startswith("ollama/"):
        # 만약 요청된 것이 단순 식별자라면(예: 'high_perf') 맵에서 찾음
        requested = model_type_map.get(requested, DEFAULT_MODEL)

    resolved = resolve_model(requested, ensure_ollama())

    # provider와 api_key를 명시한다: OPENAI_API_KEY 같은 환경변수가 있어도 로컬 Ollama로만 간다
    # provider를 주면 CrewAI가 접두사를 떼지 않으므로 모델 이름만 넘긴다
    return LLM(
        model=resolved.removeprefix("ollama/"),
        provider="ollama",
        base_url=OLLAMA_BASE_URL,
        api_key="ollama",
        max_tokens=MAX_TOKENS,
        timeout=LLM_TIMEOUT_SEC,
        **({} if THINKING else {"reasoning_effort": "none"}),
        # 스트리밍으로 받아야 응답 조각이 도착하는 대로 진행 신호를 낼 수 있다(ACTIVITY_HOOKS)
        stream=True,
        interceptor=ActivityInterceptor(),
    )


def get_llm_factory(model_type_map: Dict[str, str] | None = None) -> Callable[[str], LLM]:
    """
    특정 모델 타입을 주면 LLM을 반환하는 Factory 함수를 생성합니다.
    이 방식은 Crew의 의존성 주입(DI)를 용이하게 합니다.
    """
    def factory(model_type: str) -> LLM:
        # 전달받은 model_type이 맵에 있으면 해당 모델로, 없으면 기본값으로 호출
        return get_llm(model=model_type, model_type_map=model_type_map)
    return factory
