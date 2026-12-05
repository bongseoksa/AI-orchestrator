# AI Interview - Orchestrator

프론트엔드 엔지니어를 위한 AI 기반 모의 인터뷰 연습 서비스의 에이전트 오케스트레이션 레포지토리.

## Overview

11개 에이전트 페르소나(YAML)를 정의하고, CrewAI + Ollama로 자율 실행하는 멀티에이전트 시스템. 에이전트 작업 과정을 보고 지시하는 웹 GUI("에이전트 사무실")를 포함한다.

- **Framework**: CrewAI 1.15.x (MIT, self-hosted)
- **LLM**: Ollama local (`gemma4:26b` / `gemma4:12b`, Apache 2.0)
- **GUI**: FastAPI + WebSocket SPA (`src/gui/`)
- **Cost**: $0 (fully local inference)

설치, 실행, 모델 선정 근거 상세는 [`ONBOARDING.md`](ONBOARDING.md)를 본다.

## Quick Start

```bash
git config core.hooksPath .githooks          # pre-commit 훅 (최초 1회)
python3.13 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env                         # NOTION_TOKEN 설정 (노션 도구 사용 시)

ollama pull gemma4:26b                       # 모든 Crew가 사용
ollama pull gemma4:12b                       # 26b 미설치 시 대체, GUI 라우터
ollama serve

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
tests/           # test_dispatch.py (python tests/test_dispatch.py)
docs/            # 설계 문서 (docs/gui/: GUI 설계)
.claude/         # Claude Code sub-agents (7), Stop hook
main.py          # CLI entry point
```

## Security

`.githooks/pre-commit` 훅이 커밋 시 민감 파일(`.env`, 인증서, 모델 파일 등)과 시크릿 패턴을 차단한다. 활성화: `git config core.hooksPath .githooks`

## Related Repositories

- [AI-Interview-web](https://github.com/bongseoksa/AI-Interview-web) - Frontend (Next.js 16)
- [AI-Interview-server](https://github.com/bongseoksa/AI-Interview-server) - Backend (Python)
