# AI-orchestrator 온보딩 가이드

이 문서는 AI-orchestrator 레포에 처음 참여하는 사람(또는 에이전트)이
환경 설정부터 실행, 종료까지 빠르게 시작할 수 있도록 안내한다.

---

## 1. 필수 개념

- **CrewAI**: Python 기반 멀티에이전트 프레임워크. role/goal/backstory로 에이전트를 정의하고 Task/Crew로 워크플로우를 구성한다
- **Ollama**: 로컬 LLM 실행 도구. 모델을 pull해 로컬에서 추론하고 API 서버(`http://localhost:11434`)를 제공한다
- **YAML 에이전트 정의**: `agents/*.yaml`이 12개 에이전트의 원본 정의(Single Source of Truth). `ux-designer`는 GUI UX 부서 리더 전용(Crew 없음)
- **Claude Code 서브에이전트**: `.claude/agents/*.md`(7개)는 Claude Code가 인식하는 페르소나. CrewAI와 별도
- **Crew**: CrewAI의 실행 단위. 여러 Agent + Task를 묶어 실행한다(이 레포의 Crew는 모두 sequential)
- **에이전트 사무실 GUI**: Crew 실행, 지시 채팅(라운드 회의), 확인함(승인 큐)을 브라우저에서 다루는 화면(`src/gui/`)
- **MoE (Mixture of Experts)**: 전체 파라미터 중 일부만 활성화하는 모델. 빠른 속도 + 높은 품질

## 2. 사전 요구사항

| 항목 | 버전 | 확인 명령어 |
|------|------|-----------|
| Python | 3.13 (`.venv` 기준, `pyproject.toml`은 3.11 이상) | `python3 --version` |
| Ollama | 0.19+ | `ollama --version` |
| Git | 2.x | `git --version` |

## 3. 설치

Python 3.13과 Ollama가 설치돼 있으면 아래 한 줄로 끝난다(재실행해도 안전하다). 하는 일은 아래 수동 단계와 같다.

```bash
./scripts/setup.sh           # 모델은 gemma4:12b만 받는다. 26b도 받으려면 --with-26b
```

수동으로 할 때:

```bash
cd AI-orchestrator

# Git pre-commit 훅 활성화 (최초 1회)
git config core.hooksPath .githooks

# Python 가상환경 (최초 1회, 이미 .venv 존재하면 생략)
python3.13 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt   # crewai, fastapi, uvicorn

# 환경 변수 설정 (최초 1회)
cp .env.example .env
# .env 파일에 NOTION_TOKEN 값 설정 (노션 도구 사용 시, 토큰 취급 규칙: CLAUDE.md "노션 작성 원칙")

# Ollama 모델 다운로드 (최초 1회)
ollama pull gemma4:12b        # 기본 모델, 모든 Crew와 GUI가 사용 (~6.6GB)
# ollama pull gemma4:26b      # 선택 (~15GB). 장비가 감당할 때만, ORCH_HIGH_PERF_MODEL=gemma4:26b로 실행
```

> `git config core.hooksPath .githooks`를 실행하면 커밋 시 민감 파일(`.env`, 인증서, 모델 파일 등) 차단과 시크릿 패턴 스캔이 자동으로 돈다(`.githooks/pre-commit`).

> Tier 1 슬롯(`HIGH_PERF_MODEL`)의 기본값은 `gemma4:12b`다. 셸 환경변수 `ORCH_HIGH_PERF_MODEL`로 바꾼다(예: `ORCH_HIGH_PERF_MODEL=gemma4:26b python main.py gui`). 지정한 모델이 설치돼 있지 않으면 `get_llm`이 `gemma4:12b`로 대체하고 `[LLM fallback]`을 출력한다(`src/config/llm.py`).

> LLM 호출은 로컬 Ollama로만 간다. `get_llm`은 `ollama/` 모델만 받고, Ollama를 쓸 수 없으면 외부 API로 넘어가지 않고 `LocalLLMUnavailable`로 멈춘다(`src/config/llm.py`). CrewAI 텔레메트리와 트레이싱은 꺼 둔다(`src/__init__.py`).

## 4. 실행

```bash
# 1. Ollama 서버 시작 (생략 가능: python main.py가 서버가 꺼져 있으면 `ollama serve`를 띄운다)
ollama serve

# 2. 가상환경 활성화
source .venv/bin/activate

# 3-A. 에이전트 사무실 GUI (아래 "GUI 실행" 참고)
python main.py gui

# 3-B. Crew 직접 실행 (인자 없이 python main.py를 실행하면 명령어 목록이 나온다)
python main.py research       # Phase 1: 시장 조사
python main.py planning       # Phase 2-4: 기획
python main.py architect      # 아키텍처 설계
python main.py frontend       # 프론트엔드 설계
python main.py qa             # QA 테스트 전략
python main.py infra          # 인프라 CI/CD
python main.py data           # 데이터 파이프라인
python main.py docs           # 문서 감사
python main.py review         # 외부인사 리뷰

# 4. 코드 생성 (대상: web, server, orchestrator)
python main.py codegen web "작업 설명"

# 5. 노션 읽기와 편집 (노션 편집은 에이전트가 노션 API로, CLAUDE.md "노션 작성 원칙")
python main.py notion list                     # 페이지 목록
python main.py notion read <페이지>            # 읽기
python main.py notion search <페이지> <키워드>  # 블록 검색
python main.py notion-edit <페이지> "편집 지시"  # AI 편집 후 노션 반영 → output/notion-edit-result.md (--dry-run: 편집안만)

# 6. 자가검증 테스트 (LLM, 노션, Ollama 서버 호출 없음)
python tests/test_dispatch.py
python tests/test_llm.py
```

### GUI 실행

`python main.py gui`는 FastAPI 서버(`src/gui/server.py`)를 띄우고 기본 브라우저로 `http://127.0.0.1:8765`를 연다. 주소와 포트는 코드에 고정돼 있다(`start_server`).

- 화면에서 Crew 실행, 지시 채팅(@멘션 또는 라우터가 담당 에이전트 선택 → 라운드 회의, 디자인 회의), 확인함(승인 큐)을 쓴다.
- 노션 문서를 고치거나 최신화하라는 지시(또는 `@docs`)는 라우터를 거치지 않고 서기에이전트에게 간다(`src/gui/notion_docs.py`). 코드가 레포 사실 시트(`output/notion-repo-facts.md`)와 노션 `AI-orchestrator` 본문을 모으고, 서기에이전트가 섹션별로 대조해 편집안(`output/notion-update-draft.md`)을 쓴다. 반영은 노션 편집 에이전트(`python main.py notion-edit`, `@notion-editor`)가 한다.
- 쓰기 권한 에이전트(`codegen-developer`)는 `@멘션`으로만 부른다. 라우터가 고르지 않는다.
- 서버 시작 전에 Ollama를 점검한다. 꺼져 있으면 띄우고, 쓸 수 없으면 이유를 출력하고 멈춘다.
- Crew와 회의는 한 번에 하나씩 순서대로 실행된다(`src/gui/runner.py`, 대기열에 쌓이고 거절하지 않음).
- 확인함에서 승인하면 회의록을 노션 `에이전트 회의록` 아래 하위 페이지로 만들고 결정사항을 `의사결정 기록` 끝에 덧붙인다(`src/gui/review.py`). 지시에 `#로컬`이 있던 회의(회사 자료 등)는 노션에 쓰지 않는다(CLAUDE.md "노션 작성 원칙").
- 시작할 때와 노션 문서 작업 전에 환경을 점검한다(`src/gui/health.py`, `GET /api/health`). Ollama가 꺼져 있거나 노션 연동이 읽지 못하는 페이지가 있으면 채팅에 `점검 경고`로 뜬다. 작업 중 노션 API 오류는 `노션 접근 오류`로 뜬다.
- 결과 위치: 회의록 `output/meetings/`, 확인함 `output/_review/`, 세션 이벤트 로그 `gui_data/sessions/`(모두 gitignored).
- 실행 설정(선택, 셸 환경 변수로 준다. `.env`에서는 읽지 않는다. 라운드 회의는 `src/gui/dispatch.py`, 모델과 호출 상한은 `src/config/llm.py`):

| 변수 | 기본값 | 설명 |
|------|--------|------|
| `MEETING_MAX_ROUNDS` | `5` | 회의 라운드 상한 (1~5, `docs/renewal.md` 5-4) |
| `MEETING_PARALLEL` | `1` | 한 라운드 안의 동시 발언 수. `OLLAMA_NUM_PARALLEL`에 맞춰 올린다 |
| `MEETING_TIME_LIMIT_SEC` | `1200` | 20분 고정 상한, 줄이기만 된다. 정리 시간 3분을 먼저 떼어 두고, 남은 시간이 한 라운드에 모자라면 다음 라운드를 열지 않고 정리한다 |
| `ORCH_HIGH_PERF_MODEL` | `gemma4:12b` | Tier 1 모델 (`src/config/llm.py`) |
| `ORCH_MAX_TOKENS` | `4096` | LLM 호출 1건의 출력 토큰 상한 |
| `ORCH_LLM_TIMEOUT_SEC` | `600` | LLM 호출 1건의 타임아웃 |
| `ORCH_THINKING` | 꺼짐 | `1`이면 모델의 생각(reasoning) 단계를 켠다. 기본은 끈다(`reasoning_effort="none"`). 켜면 생각이 출력 상한을 다 써서 빈 응답이 나올 수 있다 |
| `OLLAMA_CONTEXT_LENGTH` | `16384` | `main.py`나 `setup.sh`가 `ollama serve`를 띄울 때의 컨텍스트 길이. 이미 떠 있는 서버에는 적용되지 않는다 |

```bash
# 예: 발언 2개씩 병렬
OLLAMA_NUM_PARALLEL=2 ollama serve
MEETING_PARALLEL=2 python main.py gui
```

GUI 설계 문서: `docs/gui/README.md`와 `docs/gui/01~08`.

## 5. 종료

```bash
# Crew 실행: 완료 시 자동 종료, 중단 시 Ctrl+C
# GUI 서버: 실행한 터미널에서 Ctrl+C
# Ollama 서버: 터미널에서 Ctrl+C 또는 macOS 메뉴바 Ollama 아이콘 → Quit
deactivate   # 가상환경 비활성화
```

## 6. 주요 명령어

| 명령어 | 설명 |
|--------|------|
| `python main.py` | 사용 가능한 명령어 목록 출력 |
| `python main.py gui` | 에이전트 사무실 GUI (`http://127.0.0.1:8765`) |
| `python main.py <crew>` | Crew 실행 (`research`, `planning`, `architect`, `frontend`, `qa`, `infra`, `data`, `docs`, `review`) |
| `python main.py codegen <repo> "설명"` | 타 레포 코드 생성 (`web`, `server`, `orchestrator`) |
| `python main.py notion list\|read\|search\|write\|update\|delete\|insert` | 노션 CLI 읽기, 검색, 쓰기 (`delete`는 사람만 쓴다) |
| `python main.py notion-edit [--dry-run] <페이지> "지시"` | AI 노션 편집 후 반영 (`--dry-run`은 편집안만) |
| `./scripts/setup.sh [--light]` | 로컬 환경 준비 (훅, .venv, 의존성, .env, Ollama 서버, 모델) |
| `python tests/test_dispatch.py` | GUI 디스패처 자가검증 |
| `python tests/test_llm.py` | 로컬 전용 LLM 설정 자가검증 |
| `bash scripts/sync-agents.sh` | 3개 레포의 `.claude/agents/` 배포 현황 확인 |
| `ollama serve` / `ollama list` / `ollama pull <model>` / `ollama rm <model>` | Ollama 서버 시작, 모델 목록, 다운로드, 삭제 |

`python main.py artifacts`, `python main.py meetings`와 노션에 쓰는 `scripts/` 스크립트도 노션 쓰기 경로로 쓸 수 있다(CLAUDE.md "노션 작성 원칙 > 노션 편집 경로").

## 7. 프로젝트 구조

```
agents/               # 에이전트 YAML 정의 원본 (12개, SSOT)
config/
  notion_pages.json   # 노션 페이지 이름 ↔ ID 매핑 (유일한 원본)
src/
  config/
    llm.py            # Ollama LLM 설정 (2-Tier, 미설치 시 12b 대체) + 모델 비교표
    crew_logger.py    # Crew 실행 로그 → logs/
  tools/
    file_tools.py     # 파일 도구 4개 (크로스 레포, 경로 검증)
    notion_tools.py   # Notion REST API 도구 10개 (7% 안전 마진)
  crews/              # 11개 Crew (각각 config/agents.yaml + config/tasks.yaml + crew.py)
    research/ planning/ architect/ frontend/ qa/ infra/ data/
    documentation/ review/ codegen/ notion_edit/
  gui/                # 에이전트 사무실 GUI (server, dispatch, runner, review, listener, bus, web/)
scripts/              # 마일스톤 설계 스크립트(design_*.py 등), 동기화, 번역 유틸리티
tests/                # test_dispatch.py, test_llm.py (pytest 없이 직접 실행)
docs/                 # 설계 문서 (gui/, meeting-notes/ 등)
.claude/              # Claude Code 서브에이전트 7개, Stop 훅(노션 반영 점검)
.githooks/            # pre-commit (민감 파일, 시크릿 차단)
main.py               # CLI 엔트리포인트
output/               # Crew, GUI 결과물 (gitignored)
logs/                 # Crew 실행 로그 (gitignored)
gui_data/             # GUI 세션 이벤트 로그 (gitignored)
```

Crew와 에이전트 매핑, 커스텀 도구 목록은 `CLAUDE.md`를 본다.

## 8. AI 모델

### 코드에서 쓰는 모델 (`src/config/llm.py`)

| 상수 | 모델 | 타입 | 활성 | RAM | 속도 | Tool-call | 쓰는 곳 |
|------|------|------|------|-----|------|-----------|---------|
| `HIGH_PERF_MODEL` | `gemma4:12b` (기본) | Dense | 12B | ~6.6GB | ~80-90 t/s | ~90% | **Tier 1**: 11개 Crew 전부, GUI 회의 발언과 쟁점 정리, `scripts/design_*.py` 등. `ORCH_HIGH_PERF_MODEL`로 바꾼다 |
| (선택) | `gemma4:26b` | MoE | 4B | ~15GB | ~70-80 t/s | ~90% | `ORCH_HIGH_PERF_MODEL=gemma4:26b`일 때 Tier 1 |
| `DEFAULT_MODEL` | `gemma4:12b` | Dense | 12B | ~6.6GB | ~80-90 t/s | ~90% | **Tier 2**: Tier 1 모델 미설치 시 대체, GUI 지시 라우터, `scripts/translate_content.py` |
| `FAST_MODEL` | `qwen3:8b` | Dense | 8B | ~5.2GB | ~120+ t/s | ~85% | 상수만 정의돼 있고 쓰는 곳 없음 |

하드웨어 기준: Apple M4 Pro 48GB (273 GB/s 메모리 대역폭). 모든 모델 Apache 2.0.

**2-Tier 원칙**: 개발용 Crew는 Tier 1(품질 최우선, 응답 지연 허용), 유저 대면 콘텐츠와 빠른 판단은 Tier 2(속도 우선).

### 검토했지만 코드에서 쓰지 않는 후보

| 모델 | 타입 | 활성 | RAM | 속도 | Tool-call | 메모 |
|------|------|------|-----|------|-----------|------|
| `qwen3.5:35b-a3b` | MoE | 3B | ~20GB | ~70-80 t/s | 85% | 코딩 특화 대안 |
| `qwen3:14b` | Dense | 14B | ~9GB | ~60-70 t/s | 85-90% | 범용 대안 |

### 모델 선정 근거

프레임워크 5종(CrewAI, LangGraph, smolagents, AutoGen, Swarm)과 모델 6종(Gemma 4, Qwen3, Qwen3.5, Llama 3.3, DeepSeek R1, Phi-4)을 비교했다.

- **Gemma 4 26B**: MoE(활성 4B)로 26B 품질을 12B급 속도로 제공, ~15GB RAM, 네이티브 function calling(tool-call ~90%)
- **Gemma 4 12B**: ~6.6GB RAM 경량, ~80-90 tok/s 빠른 응답, MMLU Pro 77.2%, tool-call ~90%

비교표 원본: `src/config/llm.py` 모듈 docstring.

## 9. 비용 제약

- **Claude API 토큰 사용 불가**: 유료 LLM API 직접 호출 금지
- CrewAI + Ollama = 완전 무료 (로컬 실행). GUI도 실행 중에 Ollama만 쓴다
- "Failed to connect to OpenAI API" 오류는 Ollama 서버 연결 실패다. CrewAI가 Ollama를 OpenAI 호환 방식으로 부르기 때문이다. `ollama serve`(또는 `./scripts/setup.sh`)로 서버를 띄운다
- Claude Code 서브에이전트(`.claude/agents/`)는 기존 구독 범위 내 사용 가능

## 10. 관련 문서

- `CLAUDE.md`: 에이전트 컨텍스트(Claude Code용), Crew 매핑, 도구 목록, 노션 문서 규칙의 원본("노션 작성 원칙")
- `README.md`: 레포 개요와 빠른 시작
- `agents/*.yaml`: 에이전트 정의 원본
- `src/config/llm.py`: 모델 비교표
- `docs/gui/`: GUI 설계 문서
- `config/notion_pages.json`: 노션 페이지 이름과 ID 매핑 (`python main.py notion list`로 확인)
