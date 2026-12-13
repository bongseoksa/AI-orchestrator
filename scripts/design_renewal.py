"""리뉴얼 R0 — 에이전트 설계 산출물 (docs/renewal.md 6장 R0)

CLAUDE.md 규칙: 마일스톤별 전용 스크립트(scripts/design_*.py)로 관련 Crew 실행.
참여 에이전트(agents/*.yaml 원본): 풀스택 아키텍트, PM, QA 엔지니어, 외부인사.

로컬 모델 맥락(16384)에 맞추려고 계획서 전체가 아니라 태스크마다 필요한 절만 잘라 넣고,
태스크를 서로 다른 Crew로 하나씩 돌린다(앞 산출물을 다음 프롬프트에 이어 붙이지 않는다).

산출물: output/renewal/r0-*.md
실행: python scripts/design_renewal.py [architecture|departments|tests|review ...]
"""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import yaml  # noqa: E402
from crewai import Agent, Crew, Process, Task  # noqa: E402

from src.config.llm import HIGH_PERF_MODEL, get_llm  # noqa: E402

PLAN = ROOT / "docs" / "renewal.md"
OUT = ROOT / "output" / "renewal"
SECTION_CHARS = 5500  # 절 하나당 상한. 맥락 16384 안에 프롬프트와 답이 들어가게 한다


def section(heading: str, limit: int = SECTION_CHARS) -> str:
    """계획서에서 heading으로 시작하는 절(같은 수준의 다음 제목 전까지)을 잘라 온다."""
    text = PLAN.read_text(encoding="utf-8")
    m = re.search(rf"^(#+) {re.escape(heading)}.*$", text, re.M)
    if not m:
        raise KeyError(heading)
    level = len(m.group(1))
    nxt = re.search(rf"^#{{1,{level}}} ", text[m.end():], re.M)
    body = text[m.start(): m.end() + (nxt.start() if nxt else len(text))].strip()
    return body if len(body) <= limit else body[:limit] + "\n…(이하 생략)"


def agent(agent_id: str) -> Agent:
    spec = yaml.safe_load((ROOT / "agents" / f"{agent_id}.yaml").read_text(encoding="utf-8"))
    rules = "\n".join(f"- {c}" for c in spec.get("constraints", []))
    return Agent(
        role=spec["role"],
        goal=spec["goal"].strip(),
        backstory=(spec["backstory"].strip() + "\n\n[원칙]\n" + rules
                   + "\n- 안의 약점, 빠진 근거, 위험을 먼저 찾는다. 비판은 안과 근거에만 하고 사람이나 부서를 탓하지 않는다."),
        llm=get_llm(HIGH_PERF_MODEL),
        allow_delegation=False,
        verbose=True,
    )


COMMON = """[공통 조건]
- 한국어. 이 장비는 로컬 Ollama gemma4:12b(맥락 16384)만 쓴다. 외부 LLM, 유료 API, DB 서버는 쓰지 않는다.
- 계획서에 이미 정해진 결정(방 하나, 20분 상한, 워크스페이스 분리, 오케스트 부서는 기록만)은 뒤집지 않는다. 문제가 보이면 '위험'으로 적는다.
- 지금 코드 사실은 아래 발췌에 나온 것만 쓴다. 모르는 것은 '확인 필요'로 적는다.
"""

TASKS = {
    "architecture": dict(
        agent="fullstack-architect",
        title="R1~R4 구현 설계",
        sections=["4. 용어", "5-1. 지시부터 실행까지", "5-2. 맥락과 문서 위치", "5-8. 확장 구조와 업무 분리"],
        ask="""R1~R4를 구현할 수 있는 수준의 설계를 쓴다.
1. `config/workspaces.yaml` 스키마(키, 타입, 예시). 예시는 가짜 경로만 쓴다(회사 이름, 실제 경로 금지).
2. 작업 레지스트리 `output/_tasks/<task_id>.json` 스키마(필드, 타입, 상태 전이)와 파일 저장 규약(원자적 쓰기).
3. 대상 판별, 작업 구분 알고리즘을 의사코드로. 판별이 하나로 안 정해지는 경우와 사람에게 묻는 경우를 표로.
4. 워크스페이스 분리를 코드에서 강제하는 지점(파일 도구, 노션 도구, 저장 경로)과 각 지점의 함수 시그니처.
5. `dispatch.py` 모듈 분리안(router, meeting, followup, prompts, tasks)과 옮길 순서. R1~R4에 필요한 것만.
6. 위험과 확인 필요 목록.""",
        expected="## 1~6 번호 제목을 가진 마크다운 설계 문서",
    ),
    "departments": dict(
        agent="product-manager",
        title="부서 정의 형식과 구성원(R5 준비)",
        sections=["5-3. 부서 구조", "5-4. 회의 운영"],
        ask="""부서 정의 형식과 부서별 구성원을 정한다.
1. `agents/<부서>.yaml` 형식(부서 공통 키, members 키). YAML 예시 1개(아키텍처 부서).
2. 부서별 구성원 표: 부서, persona_id, role, focus(한 줄), lead 여부. focus는 부서 안에서 겹치지 않게.
3. 비판적 페르소나 문구: 구성원 backstory 끝에 붙일 공통 문장 3~5줄(비판은 안과 근거에, 비난 금지, 반대 시 대안).
4. 기획 부서 역할 그룹(product, project, strategy) 운영 순서.
5. 위험과 확인 필요 목록.""",
        expected="## 1~5 번호 제목을 가진 마크다운 문서",
    ),
    "tests": dict(
        agent="qa-engineer",
        title="완료 기준 테스트 케이스(R1~R4, 20분 상한, 대기열)",
        sections=["6. 단계별 진행", "5-7. 실행 방과 GUI"],
        ask="""완료 기준 테스트를 `tests/test_dispatch.py` 스타일(LLM, 노션 호출 없는 스텁 테스트)로 구체화한다.
범위: R1(워크스페이스 누출, 작업 레지스트리, 작업 구분, 대상 판별), R4(맥락 요약 주입), 20분 상한, 대기열.
1. 테스트 케이스 표: ID, 단계, 준비(스텁), 동작, 기대 결과.
2. 20분 상한 테스트는 가짜 시계로 라운드 중 초과, 정리 시간 확보, 발언 타임아웃을 나눠 쓴다.
3. 누출 테스트는 `work` 작업에서 노션 도구 호출, 허용 경로 밖 파일 읽기, 브리핑 혼입을 각각 쓴다.
4. 테스트로 확인할 수 없는 것과 이유.""",
        expected="## 1~4 번호 제목을 가진 마크다운 문서",
    ),
    "review": dict(
        agent="external-advisor",
        title="리뉴얼 계획 Devil's Advocate 리뷰",
        sections=["2. 목적과 목표", "8. 리스크"],
        ask="""리뉴얼 계획을 외부인 관점에서 비판적으로 검토한다.
1. 목적 A~F 중 1인, 단일 장비 조건에서 이득보다 비용이 클 수 있는 것과 이유.
2. 목표 중 확인 방법이 약한 것.
3. 리스크 표에 빠진 리스크 3개 이내와 대응안.
4. R5 관문에서 '보류'를 고르게 될 신호.""",
        expected="## 1~4 번호 제목을 가진 마크다운 리뷰",
    ),
}


def run(key: str) -> Path:
    t = TASKS[key]
    excerpt = "\n\n".join(section(h) for h in t["sections"])
    out = OUT / f"r0-{key}.md"
    a = agent(t["agent"])
    task = Task(
        description=f"""[안건] AI Orchestrator 리뉴얼 R0 — {t['title']}

{COMMON}
[계획서 발췌: docs/renewal.md]
{excerpt}

[할 일]
{t['ask']}""",
        expected_output=t["expected"],
        agent=a,
        output_file=str(out.relative_to(ROOT)),  # CrewAI는 절대 경로의 앞 '/'를 떼고 cwd 기준으로 쓴다
    )
    Crew(agents=[a], tasks=[task], process=Process.sequential, verbose=True).kickoff()
    return out


if __name__ == "__main__":
    os.chdir(ROOT)
    OUT.mkdir(parents=True, exist_ok=True)
    keys = sys.argv[1:] or list(TASKS)
    print(f"모델: {HIGH_PERF_MODEL} / 태스크: {', '.join(keys)}")
    for k in keys:
        print(f"\n=== {k}: {TASKS[k]['title']} ({TASKS[k]['agent']}) ===")
        print("산출물:", run(k))
