"""로컬 전용 LLM 설정 자가검증 — 실행: python tests/test_llm.py

Ollama 서버, LLM 호출, 노션 호출 없음. 서버 조회와 자동 기동은 스텁으로 바꾼다.
"""

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import src  # noqa: F401 — 외부 전송 차단 환경변수
from src.config import llm as L

PASS = []


def check(name, fn):
    L._available_models = None  # 케이스마다 캐시를 비운다
    fn()
    PASS.append(name)
    print(f"  ok  {name}")


def _stub(models, start=False):
    L._fetch_models = lambda timeout=5: models
    L._start_ollama = lambda: start


def t_telemetry_off():
    for k in ("OTEL_SDK_DISABLED", "CREWAI_DISABLE_TELEMETRY", "CREWAI_DISABLE_TRACKING"):
        assert os.environ.get(k) == "true", k
    assert os.environ.get("CREWAI_TRACING_ENABLED") == "false"


def t_server_down_raises():
    _stub(None, start=False)
    try:
        L.ensure_ollama()
    except L.LocalLLMUnavailable as e:
        assert "ollama serve" in str(e)
    else:
        raise AssertionError("서버가 없으면 LocalLLMUnavailable이어야 한다")
    assert L._available_models is None, "실패는 캐시하지 않는다(서버가 뜨면 다시 조회)"


def t_no_models_raises():
    _stub(set())
    try:
        L.ensure_ollama()
    except L.LocalLLMUnavailable as e:
        assert "ollama pull" in str(e)
    else:
        raise AssertionError("모델이 없으면 LocalLLMUnavailable이어야 한다")


def t_default_is_12b():
    # 개발 장비는 26b를 쓰지 않는다 — ORCH_HIGH_PERF_MODEL이 없으면 두 슬롯 모두 12b
    if not os.environ.get("ORCH_HIGH_PERF_MODEL"):
        assert L.HIGH_PERF_MODEL == L.DEFAULT_MODEL == "ollama/gemma4:12b", L.HIGH_PERF_MODEL


def t_fallback_to_default():
    assert L.resolve_model("ollama/gemma4:26b", {"gemma4:12b"}) == L.DEFAULT_MODEL
    assert L.resolve_model("ollama/gemma4:26b", {"gemma4:26b", "gemma4:12b"}) == "ollama/gemma4:26b"


def t_no_default_raises():
    try:
        L.resolve_model("ollama/gemma4:26b", {"llama3:8b"})
    except L.LocalLLMUnavailable as e:
        assert "gemma4:12b" in str(e)
    else:
        raise AssertionError("대체 모델도 없으면 LocalLLMUnavailable이어야 한다")


def t_non_local_model_rejected():
    for m in ("gpt-4o-mini", "openai/gpt-4o", "anthropic/claude-x"):
        try:
            L.resolve_model(m, {"gemma4:12b"})
        except ValueError:
            continue
        raise AssertionError(f"외부 모델을 막아야 한다: {m}")


def t_get_llm_targets_local_ollama():
    _stub({"gemma4:12b"})
    os.environ["OPENAI_API_KEY"] = "sk-test"
    os.environ["OPENAI_BASE_URL"] = "http://example.invalid"
    try:
        llm = L.get_llm("ollama/gemma4:26b")
    finally:
        os.environ.pop("OPENAI_API_KEY")
        os.environ.pop("OPENAI_BASE_URL")
    assert llm.model == "gemma4:12b", llm.model
    assert llm.base_url == "http://localhost:11434/v1", llm.base_url
    assert llm.api_key == "ollama", "OPENAI_API_KEY를 쓰면 안 된다"


if __name__ == "__main__":
    for name, fn in [(k[2:], v) for k, v in sorted(globals().items()) if k.startswith("t_")]:
        check(name, fn)
    print(f"\n{len(PASS)} passed")
