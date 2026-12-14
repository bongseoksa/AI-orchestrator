# CLAUDE.md — AI-orchestrator

에이전트 정의 원본 및 워크플로우를 관리하는 오케스트레이터 레포.

## 레포 목적

- 12개 에이전트의 페르소나 정의 원본 (YAML) 관리. 11개는 Crew가 쓰고, `ux-designer`는 GUI UX 부서 리더 전용(2026-12-14 신설)
- 각 레포(web/server)의 `.claude/agents/` 서브에이전트 생성 스크립트
- Phase별 워크플로우 정의
- 환경 설정/모델 선정 상세: `ONBOARDING.md` 참조
- CrewAI + Ollama 기반 자율 에이전트 실행 환경
- 에이전트 사무실 GUI(`src/gui/`, `python main.py gui`): Crew 실행, 지시 채팅(부서 배정, 라운드 회의), 내 할 일(사람 확인, 확인함)
- 리뉴얼(`docs/renewal.md`, 2026-12-13): 워크스페이스 분리, 작업 레지스트리, 부서 구조, 오케스트 기록. 구현 현황은 그 문서 11장

## AI 모델 & 에이전트 프레임워크

- **프레임워크**: CrewAI 1.15.x (`requirements.txt`: `>=1.15.0,<2.0.0`, MIT, self-hosted, 무료)
- **LLM**: Ollama 로컬 모델. 기본은 두 Tier 모두 Gemma 4 12B(`gemma4:12b`). 26B는 장비가 감당할 때 `ORCH_HIGH_PERF_MODEL=gemma4:26b`로 Tier 1에만 쓴다
- **GUI**: FastAPI + uvicorn (`127.0.0.1:8765` 고정)
- **Python**: 3.13 (.venv 가상환경)
- **의존성**: `requirements.txt` (crewai, fastapi, uvicorn, pyyaml, httpx. 뒤 둘은 crewai가 이미 설치하지만 `src/core`, `src/tools/web_tools.py`가 직접 쓰므로 명시)
- **실행**: `source .venv/bin/activate && python main.py <command>`
- **모든 모델 라이선스**: Apache 2.0 (상업적 사용 무제한, 로열티 없음)

### AI 모델 2-Tier 전략 (Ollama 로컬 모델)

| Tier | `src/config/llm.py` 상수 | 모델 | RAM | 속도 | 쓰는 곳 |
|------|------|------|-----|------|------|
| **Tier 1 (고성능)** | `HIGH_PERF_MODEL` | `gemma4:12b` Dense (기본). `ORCH_HIGH_PERF_MODEL`로 바꿈, 예: `gemma4:26b` MoE ~15GB | ~6.6GB | ~80-90 t/s | 11개 Crew 전부, GUI 회의 발언과 쟁점 정리, `scripts/design_*.py`, `scripts/generate_tips.py` 등 |
| **Tier 2 (경량)** | `DEFAULT_MODEL` | `gemma4:12b` Dense | ~6.6GB | ~80-90 t/s | Tier 1 모델 미설치 시 대체, GUI 지시 라우터, `scripts/translate_content.py` |

- **Tier 1**: 품질 최우선, 응답 지연 허용. 모든 개발용 Crew에 적용. 개발 장비에서는 26b를 쓰지 않으므로 기본값이 12b다(2026-12-06 사용자 결정)
- **Tier 2**: 속도 우선. 유저 대면 콘텐츠, 빠른 판단에 적용
- `get_llm()`은 요청 모델이 Ollama에 없으면 `gemma4:12b`로 대체한다(`[LLM fallback]` 출력)
- **로컬 전용 강제** (`src/config/llm.py`, `src/__init__.py`):
  - `get_llm()`은 `ollama/` 모델만 받고, `provider="ollama"`, `base_url=http://localhost:11434`, `api_key="ollama"`를 명시한다. `OPENAI_API_KEY` 같은 환경변수가 있어도 외부로 가지 않는다
  - `ensure_ollama()`가 `get_llm()` 때마다 서버를 점검하고, 꺼져 있으면 `ollama serve`를 띄운다(`OLLAMA_CONTEXT_LENGTH` 기본 16384, 로그 `logs/ollama-serve.log`). 그래도 안 되거나 쓸 모델이 없으면 `LocalLLMUnavailable`로 멈춘다. 외부 LLM으로 대체하지 않는다
  - 응답은 스트리밍(`stream=True`)으로 받고, `ActivityInterceptor`가 Ollama 응답 조각이 들어올 때마다 `ACTIVITY_HOOKS`를 부른다(생각 단계 포함). GUI 상단 진행 표시가 이 신호로 '진행중'을 판정한다(`src/gui/progress.py`)
  - 호출 1건 상한: `max_tokens` 4096, 타임아웃 600초. 로컬 모델이 같은 말을 끝없이 이어 쓰는 것을 막는다(셸 환경변수 `ORCH_MAX_TOKENS`, `ORCH_LLM_TIMEOUT_SEC`)
  - 모델의 생각(reasoning) 단계는 끈다(`reasoning_effort="none"`). 켜 두면 생각이 `max_tokens`를 다 써서 "The provider returned no content"로 끝난다. 켜려면 `ORCH_THINKING=1`
  - CrewAI 텔레메트리, 트레이싱, 버전 확인은 `src` import 시점에 끈다
  - CrewAI는 Ollama를 OpenAI 호환 클라이언트(`/v1`)로 부른다. 그래서 Ollama 서버가 꺼져 있으면 오류가 "Failed to connect to OpenAI API"로 찍힌다. 실제 OpenAI 호출은 아니다
- `FAST_MODEL`(`qwen3:8b`)은 상수만 있고 쓰는 곳이 없다. `qwen3.5:35b-a3b`, `qwen3:14b`는 비교표에만 있는 후보다
- 모델 비교표, 선정 근거 상세: `ONBOARDING.md` 참조

## 비용 제약

- **Claude API 토큰 사용 불가** — 이 레포에서는 유료 LLM API를 직접 호출하지 않는다
- 자율 에이전트 실행 시 Ollama 로컬 모델만 사용. GUI 런타임(라우팅, 회의, 정리)에도 Claude를 넣지 않는다
- Claude Code 서브에이전트(.claude/agents/)는 사용 가능 (기존 구독 활용)

## 디렉토리 구조

```
agents/               # 에이전트 YAML 정의 원본 (12개, 부서 리더 페르소나. `ux-designer`는 Crew 없이 GUI 부서만)
  departments/        # 부서 정의 (리더, 구성원, 역할 그룹, 도구, 결정 영역). docs/renewal.md 5-3
projects/             # 프로젝트 맥락 파일(<프로젝트>/context.md). 워크스페이스 설정의 `project`가 가리킨다
config/
  notion_pages.json   # 노션 페이지 이름 ↔ ID 매핑 (유일한 원본)
  workspaces.example.yaml  # 워크스페이스 설정 예시. 실제 설정 config/workspaces.yaml은 gitignored(회사 정보는 여기만)
src/
  core/               # 리뉴얼 핵심 (docs/renewal.md 5장). 모델 호출은 인자로 받는다
    workspace.py      # 워크스페이스 설정과 분리 강제 (허용 경로, 노션, 저장 경로, 스레드별 현재 워크스페이스)
    storage.py        # 파일 저장 규약 (원자적 쓰기, JSONL 덧붙임, 경로별 잠금)
    tasks.py          # 작업 레지스트리와 작업 구분 (선택, 이어 하기, 새 작업, 묻기)
    target.py         # 대상 판별 (태그 → 경로 → 레포 이름 → 노션 페이지 → 모델)
    context.py        # 이전 맥락 요약(코드 작성), 작업 문서 위치, 지시에 나온 레포 파일을 코드가 읽어 맥락에 넣기(`named_files`)
    followup.py       # 오케스트 기록 (배정, 진행, 종료, 스냅숏, 브리핑, 추적 항목)
    human.py          # 사람 확인 항목 큐, 자체 확정 내역, 뒤집기
    departments.py    # 부서 로드, 리더 자기 배정, 회의 필요 판단, 부서 안 토의, 비판적 페르소나
    decisions.py      # 쟁점 분류, 결정안, 결정 컨펌, 기록 대조
    project.py        # 프로젝트 맥락: 워크스페이스 설정 `project` 파일을 회의, 단독 작업, 리더 배정 프롬프트 앞에 붙인다
  config/
    llm.py            # Ollama LLM 설정 (로컬 전용 가드, 2-Tier 슬롯: 기본 둘 다 12B, ORCH_HIGH_PERF_MODEL로 Tier 1 변경)
    crew_logger.py    # Crew 실행 로거 (BaseEventListener 기반, logs/)
  tools/
    file_tools.py     # 파일 조작 도구 (크로스 레포 읽기/쓰기, 경로 안전성 검증). 상대경로는 이 레포 루트, 없으면 워크스페이스 대상 레포, 그다음 레포 상위 폴더 기준(`..`로 시작하면 늘 이 레포 루트 기준)
    notion_tools.py   # Notion REST API 도구 (읽기/쓰기/검색/수정/삭제/삽입). 노션을 끈 워크스페이스에서는 거절
    web_tools.py      # 웹 검색, 페이지 읽기 (URL과 날짜를 붙임, 워크스페이스 정책으로 끔)
  gui/
    events.py         # OfficeEvent — 이벤트 단일 포맷
    bus.py            # WebSocket fan-out
    listener.py       # CrewAI 이벤트 캡처 (콘솔 + JSONL(gui_data/sessions/) + WS)
    runner.py         # 순차 실행 큐 (방 하나, ThreadPoolExecutor(1), 대기열, 거절 없음)
    dispatch.py       # 지시 채팅 — 대상 판별 → 작업 구분 → 라우터/리더 자기 배정 → 부서 안 토의 → 라운드 회의(최대 5라운드, 20분) → 결정 컨펌 + 디자인 회의 패널 + 노션 문서 작업
    notion_context.py # 노션 사전 검토 — 회의, 단독 작업 시작 전에 관련 노션 자료의 주제, 위치, 내용을 읽어 프롬프트 맥락과 회의록에 넣는다(읽기 전용, Projects 아래만, 워크스페이스 설정 `notion.project_page`가 있으면 그 페이지와 하위만, 세션 안 같은 주제는 재사용)
    notion_docs.py    # 노션 문서 작업 — 코드가 레포 사실 시트와 노션 `AI-orchestrator` 본문을 모으고, 서기에이전트(로컬 모델)가 H2 섹션별로 편집안을 쓴다
    review.py         # 확인함 — 파일 기반 승인 큐 (워크스페이스 저장 경로/_review/). 승인하면 회의록을 노션 `에이전트 회의록` 하위 페이지로, 결정사항을 `의사결정 기록` 끝에 쓴다(`#로컬` 회의는 제외)
    progress.py       # 진행 판정 — 상단 '진행중' 표시의 근거. Ollama 응답 조각, 도구 실행이 있을 때만 진행중 (`/api/status`의 progress)
    health.py         # 환경 점검 — Ollama, 노션 연동 페이지 접근. 문제는 GUI 채팅에 `health.warning`으로 띄운다 (`/api/health`)
    server.py         # FastAPI (REST + WS + 정적), start_server() 127.0.0.1:8765
    roster.py         # 에이전트 로스터
    web/              # SPA (index.html, office.js, office.css, floor.js, pixel.js)
  crews/
    research/         # Phase 1: 시장 조사 — 전략 관리자
    planning/         # Phase 2-4: 기획 — PM + PjM
    architect/        # 아키텍처 설계 — 풀스택 아키텍트 + 백엔드 시니어
    frontend/         # 프론트엔드 설계 — FE 시니어
    qa/               # QA 테스트 전략 — QA 엔지니어
    infra/            # 인프라 CI/CD — 인프라 전문가
    data/             # 데이터 파이프라인 — 데이터 엔지니어
    documentation/    # 문서 감사 — 서기관리 에이전트 + 노션 편집안 초안
    review/           # 외부인사 리뷰 — 외부인사 (Devil's Advocate)
    codegen/          # 코드 생성 — 설계 문서 기반 타 레포 코드 생성
    notion_edit/      # AI 노션 편집 — 키워드 검색 + AI 검증으로 블록 단위 편집안을 쓰고 노션 API로 반영 (--dry-run은 편집안만)
    (각 Crew: config/agents.yaml + config/tasks.yaml + crew.py)
scripts/              # setup.sh(로컬 환경 준비), 마일스톤 설계 스크립트(design_*.py 등), 리뉴얼 측정(measure_baseline.py, measure_renewal.py), 동기화, 번역 유틸리티
tests/                # test_dispatch.py(GUI 디스패처), test_renewal.py(리뉴얼), test_llm.py(로컬 전용 LLM), test_progress.py(진행 판정) 자가검증 (pytest 없음, 직접 실행)
docs/                 # 설계 문서 (gui/: GUI 설계 01~08, meeting-notes/)
.claude/agents/       # 이 레포에서 사용하는 Claude Code 서브에이전트
.claude/settings.json # Claude Code 프로젝트 설정 (Stop 훅: 레포 변경 시 노션 반영 점검)
.claude/hooks/        # 훅 스크립트 (notion-sync-check.sh)
.githooks/            # pre-commit (민감 파일, 시크릿 차단, core.hooksPath로 활성화)
main.py               # CrewAI 실행 엔트리포인트
output/               # Crew 실행 결과물 (gitignored)
logs/                 # Crew 실행 로그 — 에이전트 발화 추적용 (gitignored)
gui_data/             # GUI 세션 이벤트 로그 (gitignored)
.env                  # 환경 변수 (NOTION_TOKEN 등, gitignored)
.env.example          # 환경 변수 템플릿
```

## 실행 명령어

```bash
./scripts/setup.sh           # 최초 1회(재실행 안전): 훅, .venv, 의존성, .env, Ollama 서버, gemma4:12b. --with-26b는 26b도 받는다
source .venv/bin/activate
python main.py               # 명령어 목록

# === 에이전트 사무실 GUI ===
python main.py gui           # http://127.0.0.1:8765 (브라우저 자동 열림, 종료 Ctrl+C). 시작 전에 Ollama 점검/기동
# 지시 채팅: "노션 ... 최신화/반영/수정" 같은 노션 문서 지시나 `@docs`는 서기에이전트가 편집안만 만든다(output/notion-update-draft.md, 사실 시트 output/notion-repo-facts.md)
# 라운드 회의 설정(선택, 셸 환경변수): MEETING_MAX_ROUNDS, MEETING_PARALLEL, MEETING_TIME_LIMIT_SEC (.env.example 참고)
# 지시 채팅의 회의와 단독 작업은 시작 전에 노션 사전 검토를 한다(src/gui/notion_context.py). 끄려면 ORCH_NOTION_PREREVIEW=0

# === 테스트 (LLM, 노션 호출 없음) ===
python tests/test_dispatch.py
python tests/test_renewal.py
python tests/test_llm.py
python tests/test_progress.py

# === 설계 Crew (Ollama 로컬 모델) ===
python main.py research      # Phase 1: 시장 조사
python main.py planning      # Phase 2-4: 기획 (PRD/스펙/유저스토리)
python main.py architect     # 아키텍처 설계 (스키마/데이터 흐름)
python main.py frontend      # 프론트엔드 설계 (컴포넌트/페이지 구조)
python main.py qa            # QA (테스트 전략/테스트 케이스)
python main.py infra         # 인프라 (CI/CD/배포 전략)
python main.py data          # 데이터 (스키마 최적화/파이프라인)
python main.py docs          # 문서 감사 (정합성/CHANGELOG/노션 초안)
python main.py review        # 외부인사 리뷰 (Devil's Advocate)

# === 코드 생성 (타 레포 대상) ===
python main.py codegen web "학습 페이지 컴포넌트 생성"     # web 레포에 코드 생성
python main.py codegen server "API 엔드포인트 생성"        # server 레포에 코드 생성
python main.py codegen orchestrator "스크립트 생성"        # orchestrator 레포에 코드 생성
# 대상 레포는 워크스페이스 설정에서 읽는다. 기본 워크스페이스 밖 레포는 <워크스페이스>/<repo>, 파일 쓰기를 끈 워크스페이스는 거절

# === 노션 직접 조작 (CLI, 노션 API) ===
python main.py notion list                                # 페이지 목록
python main.py notion read <페이지>                       # 페이지 읽기 (전체)
python main.py notion search <페이지> <키워드>            # 블록 검색 (ID+맥락)
python main.py notion write <페이지> "마크다운 내용"       # 페이지에 추가
python main.py notion update <블록ID> "새 내용"            # 블록 수정
python main.py notion delete <블록ID>                     # 블록 삭제
python main.py notion insert <페이지> <기준블록ID> "내용"  # 블록 뒤에 삽입

# === AI 노션 편집 (노션 편집 에이전트가 읽기+검색+검증 후 노션 API로 반영, 다시 읽어 확인) ===
python main.py notion-edit <페이지> "편집 지시"            # 결과(편집안+반영 결과): output/notion-edit-result.md
python main.py notion-edit --dry-run <페이지> "편집 지시"  # 편집안만 쓰고 노션은 고치지 않음
# 예: python main.py notion-edit 의사결정 "Step 4 상태를 완료로 변경"
# 예: python main.py notion-edit 기획서 "카테고리 절 아래에 '구현 →'으로 시작하는 연결 줄 추가"

# === 산출물 관리 (노션 쓰기) ===
python main.py artifacts       # 산출물 레지스트리 동기화 (로컬 → 노션)
python main.py meetings        # 에이전트 회의록 동기화 (3개 레포 → 노션, 일자+주제별 하위 페이지)

# === 유틸리티 스크립트 ===
# 노션 동기화 (서기에이전트 초안의 페이지 섹션 전체를 해당 페이지 끝에 덧붙임, 기존 블록은 고치지 않음)
python scripts/sync_notion.py              # 대화형 (페이지별 확인)
python scripts/sync_notion.py --dry-run    # 미리보기만
python scripts/sync_notion.py --auto       # 전체 자동 반영

# DB 콘텐츠 번역 (gemma4:12b, Tier 2)
python scripts/translate_content.py                # 전체 번역
python scripts/translate_content.py --dry-run      # 미리보기만
python scripts/translate_content.py --limit 5      # 5개만 테스트
python scripts/translate_content.py --nodes-only   # 노드만
python scripts/translate_content.py --questions-only  # 질문만
```

## Crew-에이전트 매핑 (11 Crew, 11 YAML 에이전트 + 2 인라인 에이전트)

| Crew | 에이전트 | 산출물 |
|------|----------|--------|
| ResearchCrew | 전략 관리자 | 시장 조사 보고서 |
| PlanningCrew | PM + PjM | PRD, 기능 스펙, 유저 스토리 |
| ArchitectCrew | 풀스택 아키텍트 + 백엔드 시니어 | SQL 스키마, 데이터 흐름 |
| FrontendCrew | FE 시니어 | 컴포넌트 설계, 페이지 구조 |
| QACrew | QA 엔지니어 | 테스트 전략, 테스트 케이스 |
| InfraCrew | 인프라 전문가 | CI/CD, 배포 전략 |
| DataCrew | 데이터 엔지니어 | 스키마 최적화, 파이프라인 |
| DocumentationCrew | 서기관리 | 문서 감사, CHANGELOG, 노션 편집안 초안 |
| ReviewCrew | 외부인사 | Devil's Advocate, 경쟁력 분석 |
| CodegenCrew | 코드 생성 개발자 *(인라인)* | 타 레포(web/server) 코드 파일 생성 |
| NotionEditCrew | 노션 편집 에이전트 *(인라인)* | 키워드 검색 → AI 검증 → 블록 단위 편집안 → 노션 반영 |

> YAML 정의(`agents/`): 12개 — 11개는 Crew 내 `config/agents.yaml`로 관리되는 에이전트, `ux-designer`는 GUI UX 부서(`agents/departments/ux.yaml`) 리더 전용으로 Crew가 없다
> 인라인 정의: 2개 — CodegenCrew, NotionEditCrew의 에이전트는 `agents/`에 원본 YAML 없이 각 Crew의 `config/agents.yaml`에만 정의

> 모든 Crew는 Tier 1 슬롯(`HIGH_PERF_MODEL`, 기본 `gemma4:12b`)을 쓴다. 26b는 `ORCH_HIGH_PERF_MODEL=gemma4:26b`로 지정

### 커스텀 도구 (src/tools/)

| 도구 | 파일 | 용도 |
|------|------|------|
| `list_directory` | file_tools.py | 디렉토리 목록 (IGNORE_DIRS 필터링) |
| `list_directory_recursive` | file_tools.py | 재귀 탐색 (max_depth 제한) |
| `read_file` | file_tools.py | 파일 읽기 (프로젝트 범위 내 경로 검증) |
| `write_file` | file_tools.py | 파일 쓰기 (디렉토리 자동 생성) |
| `list_notion_pages` | notion_tools.py | 등록된 노션 페이지 목록 |
| `read_notion_page` | notion_tools.py | 페이지 읽기 (8000자 제한, 에이전트용) |
| `read_notion_page_full` | notion_tools.py | 페이지 읽기 (offset/limit 페이지네이션) |
| `append_to_notion_page` | notion_tools.py | 페이지 끝에 마크다운 추가 |
| `search_notion_blocks` | notion_tools.py | 키워드로 블록 검색 (ID+전후 맥락 반환) |
| `update_notion_block` | notion_tools.py | 블록 내용 수정 |
| `delete_notion_block` | notion_tools.py | 블록 삭제 |
| `insert_after_notion_block` | notion_tools.py | 특정 블록 뒤에 삽입 |
| `create_notion_child_page` | notion_tools.py | 부모 페이지 아래에 자식 페이지 생성 |
| `query_notion_database` | notion_tools.py | 데이터베이스 쿼리 |
| `web_search` | web_tools.py | 웹 검색 (결과마다 URL, 가져온 날짜. `work`에서는 꺼짐) |
| `web_fetch` | web_tools.py | 웹 페이지 본문 읽기 (6000자, URL과 날짜) |

GUI 지시 채팅에서 에이전트가 받는 도구는 부서 정의의 `tools`와 워크스페이스 정책으로 정한다(`src/gui/dispatch.py`의 `agent_tools`). 웹 도구를 받는 실행에는 쓰기 도구를 주지 않는다. 쓰기 도구(`write_file`, 노션 쓰기)는 실행 부서(`codegen-developer`, `notion-editor`)만 받고 @멘션으로만 부른다.

### Notion API 안전 마진

- rich_text: 1860/2000자 (7% 여유)
- blocks/request: 93/100개 (7% 여유)
- 자동 청킹: 긴 텍스트는 1860자 단위로(코드 블록은 2000자 단위), 많은 블록은 93개 단위로 분할 전송. `src/tools/notion_tools.py` 기준이며 `scripts/sync_notion.py`는 나누지 않는다
- `src/tools/notion_tools.py`의 마크다운 변환은 제목(h1~h3), 글머리 목록, 인용(`> `), 단락, 코드 블록만 만들고 인라인은 굵게(`**`)와 인라인 코드(백틱)만 바꾼다. 표 셀(`table_row`)과 페이지 제목을 고치는 도구는 없다
- 읽기 도구와 쓰기 도구의 사용 범위: 아래 "노션 작성 원칙"의 노션 편집 경로 참고

## 개발 역할 분담 (필수 원칙)

**이 레포의 에이전트가 주도적으로 설계·분석·검증을 수행하고, Claude Code는 서포트 역할만 한다.**

### 워크플로우

1. **설계 단계** — Orchestrator 에이전트(CrewAI)가 주도
   - 마일스톤별 전용 스크립트(`scripts/design_*.py`)를 작성하여 관련 Crew 실행
   - FrontendCrew: 컴포넌트 설계, 페이지 구조 → `output/` 산출물 생성
   - QACrew: 테스트 전략, 테스트 케이스 → `output/` 산출물 생성
   - ArchitectCrew: 스키마 설계, 데이터 흐름 → `output/` 산출물 생성
   - ReviewCrew: Devil's Advocate 리뷰 → `output/` 산출물 생성

2. **구현 단계** — Claude Code가 에이전트 산출물 기반으로 서포트
   - 에이전트 산출물(`output/`)을 입력으로 받아 코드 구현
   - 에이전트 설계를 최대한 반영하되, 기술적 제약 시 조정 가능
   - 구현 완료 후 에이전트(QACrew)의 테스트 케이스로 검증

3. **검증 단계** — Orchestrator 에이전트가 최종 검토
   - DocumentationCrew: 문서 정합성 감사
   - ReviewCrew: 외부인사 관점 리뷰

### 노션 작성 원칙

노션 문서를 쓰고 고칠 때 따르는 규칙의 원본은 이 섹션 하나다(기준 2026-12-05, 노션 편집 경로는 2026-12-06 변경). Claude Code, `.claude/agents/` 서브에이전트, Crew(`python main.py docs`, `python main.py notion-edit`)가 모두 이 섹션을 따르고, 다른 파일은 이 섹션을 가리킨다. 예외로 `src/crews/notion_edit/config/tasks.yaml`에는 이 섹션의 요약이 있다(그 Crew의 에이전트에는 파일 읽기 도구가 없다). 이 섹션을 고치면 그 요약도 함께 고친다.

노션 워크스페이스 전체의 구조, 회사 영역 경계, 공개 페이지 규칙은 노션 `0. 워크스페이스 안내` 페이지가 원본이다. 이 섹션과 함께 그 페이지의 규칙을 지킨다(페이지 ID는 `config/notion_pages.json`의 `워크스페이스 안내`).

#### 작업 절차

1. 같은 목적과 목표를 명확히 지시한 여러 관점의 에이전트(Claude Code 서브에이전트, Crew)를 병렬로 돌리고, 교차 논의로 하나의 방안을 만든다. 예: "사실 감사" 관점과 "문서 운영" 관점이 각각 안을 내고, 교차 검토로 최종 편집안 하나를 만든다. 두 안이 갈리면 코드를 다시 열어 확인하고, 어느 쪽을 택했는지 한 줄 이유를 남긴다.
2. 선정된 방안을 실행한다. 노션 페이지 편집은 아래 "노션 편집 경로"를 따른다.
3. 작업을 모두 마친 뒤 구조와 모든 페이지가 의도대로 정리됐는지 예외 없이 검토한다. 편집한 페이지를 다시 읽어 편집안과 대조하고, 남은 찌꺼기 글자, 원치 않는 자동 링크, 금지된 링크가 없는지 본다.
4. 편집안 형식: 페이지별로 번호 붙인 연산(`SUB` 글자 일부 교체, `CELL` 표 셀 교체, `REPLACE` 연속 블록 교체, `INSERT_AFTER` 삽입, `DELETE` 삭제, `TITLE` 제목 변경). 연산마다 근거(파일:줄, 커밋)를 붙인다. 끝에 (1) 바꾸지 않기로 한 항목과 이유 (2) 사용자 결정 필요 목록 (3) 노션 밖(레포 문서 등) 메모를 둔다.

- 서기에이전트는 노션 문서 편집이 반드시 거치는 관문이다(필수). 1번의 관점 중 하나로 반드시 넣고, 문서 감사와 편집안 초안으로 사실 감사와 문서 간 일관성 점검을 맡는다. 서기에이전트를 거치지 않은 편집안은 노션에 반영하지 않는다. 예외: 에이전트 작업 기록(회의록, 결정사항)은 GUI 확인함의 사람 승인이 관문이다. 오케스트 기록은 코드(`src/core/followup.py`)가 출처 붙은 사실 줄만 `오케스트 현황` 끝에 덧붙이고, 그 페이지를 사람이 만들어 `config/notion_pages.json`에 등록했을 때만 쓴다(`docs/renewal.md` 5-6).
  - 실행: `DocumentationCrew`(`python main.py docs`, 산출물 `output/notion-update-draft.md`). 이 장비에서 Crew를 돌릴 수 없으면(Ollama 미설치 등) 같은 페르소나의 Claude Code 서브에이전트 `doc-secretary`(`.claude/agents/doc-secretary.md`)로 대신하고, 어느 쪽을 썼는지 답변에 남긴다.
- `python main.py notion-edit`는 페이지 1개에 대한 편집안을 쓰고 노션에 반영한다(`output/notion-edit-result.md`). `--dry-run`이면 편집안만 쓰며, 이때는 1번의 관점 중 하나로 쓸 수 있다.

#### 레포 변경 시 노션 반영 (필수)

- 이 레포의 노션 문서는 `AI-orchestrator` 페이지와 그 하위 페이지다. 페이지 ID는 `config/notion_pages.json`의 `AI-orchestrator`에 있다.
- 에이전트가 쓰는 작업 기록(`Phase별 마일스톤 & 체크리스트`, `산출물 레지스트리`, `의사결정 기록`, `에이전트 회의록`)은 `AI-orchestrator` 아래 `에이전트 작업 기록` 묶음에만 둔다(2026-12-06). 위치 규칙의 원본은 노션 `0. 워크스페이스 안내`의 "새 페이지를 둘 곳"이다.
- 이 레포에 변경(코드, 설정, 에이전트 정의, Crew 프롬프트, 스크립트, 레포 문서)이 생기면 같은 작업 안에서 노션 반영 여부를 판단한다. 커밋 여부와 상관없이 작업 트리에 변경이 생긴 시점부터 적용한다.
  - 노션 문서 내용에 영향이 있으면 위 작업 절차대로 편집안을 만들고 노션 편집 에이전트(또는 Claude Code)가 노션 API로 반영한다. 반영 전에 사용자 확인이 필요하면 편집안과 함께 묻는다.
  - 영향이 없으면 반영하지 않는다.
- 작업을 마칠 때 답변에 `노션 반영: 완료`, `노션 반영: 대기(이유)`, `노션 반영: 불필요(이유)` 중 한 줄을 남긴다.
- Claude Code에서는 `.claude/settings.json`의 Stop 훅(`.claude/hooks/notion-sync-check.sh`)이 이 규칙을 강제한다. 마지막 점검 뒤 레포 상태(HEAD, 변경 내용, 추적하지 않는 파일)가 바뀐 채로 작업을 끝내려 하면 한 번 멈추고 위 판단을 요구한다. 점검 상태는 `.git/claude-notion-sync-state`에 저장한다(git에 올라가지 않는다).

#### 사실 기준

- 사실은 코드, git log, 레포 문서에서 확인한 것만 쓴다. 근거로 파일 경로(:줄)나 커밋 해시를 붙인다.
- 레포 문서(`README.md`, `CLAUDE.md`, `ONBOARDING.md`, `docs/`)의 주장과 코드가 다르면 코드를 따른다.
- 실행이나 빌드는 하지 않고 "동작한다"가 아니라 "코드에 있다"로 쓴다.
- 확인이 안 되는 주장은 뺀다.
- 기준 시점을 밝힌다. 예: "기준 YYYY-MM-DD, 배포 브랜치(`master`) 커밋 해시".
- 데이터 행이 많은 데이터베이스는 행마다 고치지 않고 개수, 분류, 분포만 코드의 데이터와 대조한다.

#### 문서 분류와 편집 범위

- 기록 문서(기획서, PRD, 회의록, 시장 조사, 조사 레퍼런스): 본문을 다시 쓰지 않는다. 맨 위 안내 한두 줄이나 "구현 →"으로 시작하는 연결 줄만 붙인다.
- 살아 있는 문서(허브, 현황, 사용법, 스펙, 체크리스트): 낡은 블록만 고친다. 섹션 대부분이 낡았으면(예: 표 전체가 TBD) 섹션을 통째로 바꾼다.
- 같은 내용을 두 벌 두지 않는다. 한 곳에 두고 다른 곳은 그곳을 가리킨다. 예: 노션 페이지 이름과 ID 매핑은 `config/notion_pages.json` 한 곳에 두고, 다른 파일에 페이지 ID를 다시 적지 않는다.
- 하지 않는 것: 페이지 삭제, 새 페이지 생성, 공유 설정 변경, 공용 계정 정보 수정. 필요하면 "사용자 결정 필요" 목록에만 적는다. 페이지 제목 변경은 허용한다. 예외: 확인함 승인은 `에이전트 회의록` 아래에 회의별 하위 페이지를 만든다.
- 고칠 필요가 없는 페이지는 "변경 없음"과 이유를 한 줄로 남긴다.

#### 문체와 형식

- 한국어. 해당 페이지의 기존 말투(합니다체/한다체)와 형식(표, 목록, 코드 블록)을 따른다.
- 새 문장에는 가운데점(·) 대신 쉼표를 쓴다.
- 파일 경로, 파일명, 쿼리, 코드 식별자, CSS 변수는 인라인 코드로 감싼다(`.md`, `.py` 같은 확장자가 노션에서 자동 링크로 바뀌는 것을 막는다).
- 구현 상태를 덧붙이는 메모는 "구현 →"으로 시작한다.
- 표는 페이지 너비 100%에 맞춘다. 열 너비는 내용 기준으로 정한다: 짧은 라벨 열(번호, 키, 상태)은 줄바꿈 없이 들어갈 만큼만, 남는 폭은 긴 설명 열에 준다.
- 할 일 목록의 체크는 실제 상태와 맞춘다.

#### 보안과 분리

- 소속 회사 관련 이름, 링크, 페이지 ID를 이 프로젝트의 문서(노션 페이지, 레포 문서)에 넣지 않는다. 회사 영역과 이 프로젝트 문서 사이에 링크, 멘션, 의존을 만들지 않는다(양방향).
- 이메일, 키, 토큰, 노션 페이지 ID를 문안에 새로 넣지 않는다. 페이지는 이름으로 가리키고, ID는 `config/notion_pages.json`에서 찾는다.
- 링크만 있으면 누구나 읽는 공개 페이지에는 편집 진입 방법, 편집키 처리, 백엔드나 시트 주소, 실명 예시, 실제 주소 예시, 환경변수 이름을 넣지 않는다.
- 토큰은 git에서 제외된 로컬 `.env`에만 둔다. 문서, 커밋, 프롬프트, 메모리에는 넣지 않는다. 토큰이 대화나 문서에 노출되면 폐기하고 재발급한다.

#### 노션 편집 경로

- 노션 편집은 에이전트가 노션 API 도구로 한다(2026-12-06 사용자 결정, 그 전에는 브라우저 UI 전용이었다). 토큰은 로컬 `.env`의 `NOTION_TOKEN`이다.
  - 문서 편집: 노션 편집 에이전트. CLI `python main.py notion-edit`(`NotionEditCrew`, 쓰기 도구 `update_notion_block`, `insert_after_notion_block`, `append_to_notion_page`), GUI 지시 채팅 `@notion-editor`(위 세 도구와 `create_notion_child_page`). 반영 뒤 페이지를 다시 읽어 확인한다
  - 에이전트 작업 기록: GUI 확인함 승인(`src/gui/review.py`의 `approve`)이 회의록을 `에이전트 회의록` 아래 하위 페이지(제목 "날짜 안건")로 만들고, 결정사항을 `의사결정 기록` 끝에 덧붙인다. 노션 쓰기가 실패해도 승인은 유지되고 `POST /api/review/<run_id>/republish`로 다시 쓴다
  - 문서 감사와 편집안: `DocumentationCrew`(`python main.py docs`)와 GUI `@docs`(`src/gui/notion_docs.py`)는 서기에이전트가 편집안만 만든다. 반영은 노션 편집 에이전트가 한다
  - 블록 삭제(`delete_notion_block`, `python main.py notion delete`)는 에이전트에게 연결하지 않는다. 사람이 CLI로 한다
  - 그 밖의 쓰기 경로(`python main.py notion write`, `notion update`, `notion insert`, `artifacts`, `meetings`, `scripts/sync_notion.py`, `scripts/sync_artifacts.py`, `scripts/sync_meeting_notes.py`)도 쓸 수 있다
- 워크스페이스: 노션을 끈 워크스페이스(예: 회사 업무)에서는 노션 도구가 읽기, 쓰기 모두 거절하고, 확인함 승인과 오케스트 기록도 노션에 쓰지 않는다(`src/core/workspace.py`, `src/tools/notion_tools.py`).
- 로컬 전용 회의: 지시에 `#로컬`(`#local`)이 있거나 "노션에 올리지 않는다" 같은 문구가 있으면 그 회의 결과는 승인해도 노션에 쓰지 않는다(`src/gui/dispatch.py`의 `is_local_only`). 회사 자료를 다룬 회의는 이 표시를 붙인다(아래 "보안과 분리").
- 노션 연동이 페이지를 읽지 못하면(404, 페이지가 연동에 연결되지 않음) GUI 채팅에 `점검 경고`, `노션 접근 오류`로 뜬다(`src/gui/health.py`, `src/tools/notion_tools.py`의 `ERROR_HOOKS`). 연결은 사용자가 정하고, 노션에서 페이지 ••• → 더 보기 → 연결에서 연동을 추가한다.
- API 읽기 도구는 글자만 돌려주어 링크가 보이지 않는다(`src/tools/notion_tools.py`). 작업 절차 3번의 링크 확인과 표 열 너비 맞추기(공개 API로는 열 너비를 바꿀 수 없다)는 브라우저 UI에서 한다.
- 마크다운 변환은 제목, 글머리 목록, 인용, 단락, 코드 블록과 인라인 굵게, 인라인 코드만 만든다(위 "Notion API 안전 마진"). 표 셀(`CELL`)과 페이지 제목(`TITLE`)을 고치는 도구는 없어 그 연산은 브라우저 UI에서 한다.

### 금지 사항

- Claude Code가 에이전트 없이 단독으로 설계 결정을 내리지 않는다
- 에이전트 산출물 없이 새로운 마일스톤의 구현을 시작하지 않는다
- 에이전트 설계와 다른 방향의 구현은 반드시 사유를 기록한다
- 노션 문서를 위 "노션 작성 원칙"을 벗어나 작성하거나 고치지 않는다

## 관련 레포

- `AI-Interview-web` — 프론트엔드 (Next.js 16, pnpm)
- `AI-Interview-server` — 백엔드 (Python, TBD)
