# AI Interview - Orchestrator

프론트엔드 엔지니어를 위한 AI 기반 모의 인터뷰 연습 서비스의 에이전트 오케스트레이션 레포지토리.

## Overview

12개 에이전트 페르소나(YAML, 11개는 Crew용, UX 리드는 GUI 부서용)를 정의하고, CrewAI + Ollama로 자율 실행하는 멀티에이전트 시스템. 에이전트 작업 과정을 보고 지시하는 웹 GUI("에이전트 사무실")를 포함한다.

- **Framework**: CrewAI 1.15.x (MIT, self-hosted)
- **LLM**: Ollama local, 기본 `gemma4:12b` (선택 `gemma4:26b`, Apache 2.0)
- **GUI**: FastAPI + WebSocket SPA (`src/gui/`)
- **Cost**: $0 (fully local inference). 런타임 LLM 호출은 로컬 Ollama로만 간다(`src/config/llm.py`)

설치, 실행, 모델 선정 근거 상세는 [`ONBOARDING.md`](ONBOARDING.md)를 본다.

## Quick Start

### 순서대로 실행하면 끝나는 준비 (Python 3.13, Ollama 설치 전제)

```bash
./scripts/setup.sh              # 1. 훅 연결, .venv, 의존성, .env, Ollama 서버 기동, 모델 받기 (재실행해도 안전)
source .venv/bin/activate       # 2. 가상환경
python main.py gui              # 3. 에이전트 사무실 GUI (http://127.0.0.1:8765)
```

- 모델은 기본 `gemma4:12b` 하나만 받아 모든 Crew와 GUI가 쓴다. `gemma4:26b`(~15GB)를 쓸 수 있는 장비는 `./scripts/setup.sh --with-26b`로 받고 `ORCH_HIGH_PERF_MODEL=gemma4:26b python main.py gui`처럼 실행한다.
- `python main.py <command>`는 Ollama 서버가 꺼져 있으면 `ollama serve`를 직접 띄운다(`src/config/llm.py`의 `ensure_ollama`). 그래도 쓸 수 없으면 외부 API로 넘어가지 않고 이유를 출력하고 멈춘다.
- 노션 도구를 쓰려면 `.env`의 `NOTION_TOKEN`을 채운다.

### 종료

```bash
# 1. GUI 서버, Crew 실행: 실행한 터미널에서 Ctrl+C (Crew는 끝나면 스스로 종료)
deactivate                      # 2. 가상환경 비활성화
pkill -f "ollama serve"         # 3. (선택) 백그라운드 Ollama 서버 종료
```

- `setup.sh`와 `main.py`가 띄운 Ollama 서버는 터미널과 분리된 백그라운드 프로세스라 Ctrl+C로 꺼지지 않는다(`scripts/setup.sh`의 `nohup`, `src/config/llm.py`의 `start_new_session=True`). 3번으로 끈다. 다음 `python main.py` 실행 때 다시 자동으로 뜬다.
- macOS Ollama 앱으로 띄운 서버는 메뉴바 Ollama 아이콘 → Quit으로 끈다.

### 수동 준비 (단계별)

```bash
git config core.hooksPath .githooks          # pre-commit 훅 (최초 1회)
python3.13 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env                         # NOTION_TOKEN 설정 (노션 도구 사용 시)

ollama pull gemma4:12b                       # 기본 모델 (모든 Crew, GUI)
ollama serve                                 # 생략 가능: main.py가 꺼져 있으면 띄운다

python main.py gui                           # 에이전트 사무실 GUI (http://127.0.0.1:8765)
python main.py research                      # Crew 직접 실행 (명령어 목록: python main.py)
```

## Agents (11)

| Agent | Role | Crew |
|-------|------|------|
| Strategy Manager | 시장조사, 경쟁사 분석 | ResearchCrew |
| Product Manager | PRD, 기능 기획 | PlanningCrew |
| Project Manager | 스프린트 계획, 태스크 분배 | PlanningCrew |
| Fullstack Architect | 시스템 아키텍처 설계 | ArchitectCrew |
| Backend Senior | API 서버, AI/LLM 파이프라인 | ArchitectCrew |
| Frontend Senior | FE 아키텍처, 컴포넌트 설계 | FrontendCrew |
| QA Engineer | 테스트 전략, 테스트 케이스 | QACrew |
| Infrastructure Expert | CI/CD, 배포 전략 | InfraCrew |
| Data Engineer | 스키마 최적화, 데이터 파이프라인 | DataCrew |
| Doc Secretary | 문서 감사, CHANGELOG, 노션 편집안 초안 | DocumentationCrew |
| External Advisor | 외부 관점 리뷰, Devil's Advocate | ReviewCrew |

이 밖에 `CodegenCrew`(타 레포 코드 생성)와 `NotionEditCrew`(노션 편집안)는 각 Crew 안에 인라인으로 정의한 에이전트를 쓴다.

## Project Structure

```
agents/          # Agent YAML definitions (11, SSOT)
config/          # notion_pages.json (노션 페이지 이름 ↔ ID)
src/
  config/        # llm.py (Ollama 2-Tier), crew_logger.py
  tools/         # file_tools.py, notion_tools.py
  crews/         # 11 Crews (each: config/agents.yaml + config/tasks.yaml + crew.py)
  gui/           # 에이전트 사무실 GUI (FastAPI 서버 + web/ SPA)
scripts/         # Milestone design scripts, sync/translate utilities
tests/           # test_dispatch.py, test_llm.py (python tests/<file>)
docs/            # 설계 문서 (docs/gui/: GUI 설계)
.claude/         # Claude Code sub-agents (7), Stop hook
main.py          # CLI entry point
```

## Security

`.githooks/pre-commit` 훅이 커밋 시 민감 파일(`.env`, 인증서, 모델 파일 등)과 시크릿 패턴을 차단한다. 활성화: `git config core.hooksPath .githooks`

## Related Repositories

- [AI-Interview-web](https://github.com/bongseoksa/AI-Interview-web) - Frontend (Next.js 16)
- [AI-Interview-server](https://github.com/bongseoksa/AI-Interview-server) - Backend (Python)
