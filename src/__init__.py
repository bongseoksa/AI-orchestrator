"""AI-orchestrator 패키지.

로컬 전용 실행: `src`를 처음 import할 때 CrewAI의 외부 전송(텔레메트리, 트레이싱, 버전 확인)을 끈다.
LLM 호출은 `src/config/llm.py`의 `get_llm()`이 Ollama(로컬)로만 보낸다.
CrewAI는 호출할 때마다 이 환경변수를 읽으므로, crewai를 먼저 import한 스크립트에도 적용된다.
"""

import os

for _key, _value in (
    ("OTEL_SDK_DISABLED", "true"),
    ("CREWAI_DISABLE_TELEMETRY", "true"),
    ("CREWAI_DISABLE_TRACKING", "true"),
    ("CREWAI_TRACING_ENABLED", "false"),
    ("CREWAI_DISABLE_VERSION_CHECK", "true"),
):
    os.environ[_key] = _value
