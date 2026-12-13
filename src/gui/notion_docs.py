"""노션 문서 최신화 — 로컬 모델(서기에이전트)이 섹션 단위로 편집안을 쓴다.

GUI 지시("노션 ... 최신화", `@docs`)가 오면 dispatch가 이 모듈을 부른다.
로컬 12b 모델은 큰 파일 여러 개를 읽고 비교하면 사실을 지어내기 쉽다. 그래서
  1) 사실 수집은 코드가 한다(LLM 없음): 레포 사실 시트 + 노션 페이지 본문(H2 섹션별)
  2) 서기에이전트는 섹션 하나와 사실 시트만 보고 낡은 블록의 연산을 쓴다
  3) 코드가 섹션 결과를 모아 CLAUDE.md "노션 작성 원칙"의 편집안 형식으로 저장한다
이 모듈은 편집안만 만든다. 반영은 노션 편집 에이전트가 한다(`python main.py notion-edit`, GUI `@notion-editor`).
"""

from __future__ import annotations

import re
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Callable

ROOT = Path(__file__).resolve().parent.parent.parent
DRAFT_PATH = ROOT / "output" / "notion-update-draft.md"
FACTS_PATH = ROOT / "output" / "notion-repo-facts.md"
TARGET_PAGE = "AI-orchestrator"
SECTION_CLIP = 6000  # 섹션 1개 상한(자). 넘으면 잘라 넣고 편집안에 남긴다

RULES = """[노션 작성 원칙 요약 — 원본 CLAUDE.md]
- 사실 시트에 있는 사실만 근거로 쓴다. 사실 시트로 확인되지 않는 주장은 고치지도 새로 쓰지도 않는다
- 이 페이지는 살아 있는 문서다. 낡은 블록만 고치고, 맞는 내용은 건드리지 않는다
- 새 문장은 페이지의 기존 말투(한다체)와 형식(표, 목록, 코드 블록)을 따른다. 가운데점 대신 쉼표를 쓴다
- 파일 경로, 파일명, 명령, 코드 식별자, 환경변수는 인라인 코드로 감싼다
- 구현 상태를 덧붙이는 메모는 "구현 →"으로 시작한다
- 이메일, 키, 토큰, 노션 페이지 ID, 회사 관련 이름을 넣지 않는다
- 페이지 삭제, 새 페이지 생성, 공유 설정 변경은 연산으로 쓰지 않는다"""


def _git(*args: str) -> str:
    try:
        return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, timeout=10).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def repo_facts(today: str | None = None) -> str:
    """레포 코드에서 읽은 사실 시트(마크다운). LLM을 쓰지 않는다."""
    from main import COMMANDS
    from src.config import llm

    today = today or f"{datetime.now():%Y-%m-%d}"
    head = _git("log", "-1", "--format=%h %cs")
    branch = _git("branch", "--show-current")
    crews = sorted(p.name for p in (ROOT / "src" / "crews").iterdir() if (p / "crew.py").exists())
    agents = sorted(p.stem for p in (ROOT / "agents").glob("*.yaml"))
    scripts_py = sorted(p.name for p in (ROOT / "scripts").glob("*.py"))
    scripts_sh = sorted(p.name for p in (ROOT / "scripts").glob("*.sh"))
    claude_agents = sorted(p.stem for p in (ROOT / ".claude" / "agents").glob("*.md"))
    tests = sorted(p.name for p in (ROOT / "tests").glob("test_*.py"))
    reqs = [l.strip() for l in (ROOT / "requirements.txt").read_text().splitlines() if l.strip() and not l.startswith("#")]
    write_tools = ("append_to_notion_page", "update_notion_block", "delete_notion_block",
                   "insert_after_notion_block", "create_notion_child_page")
    wired = [c for c in crews if any(t in (ROOT / "src" / "crews" / c / "crew.py").read_text() for t in write_tools)]
    py_min = re.search(r'requires-python\s*=\s*"([^"]+)"', (ROOT / "pyproject.toml").read_text())
    cmds = "\n".join(f"  - `python main.py {k}`: {v[0]}" for k, v in COMMANDS.items())
    gone = [p for p in ("docs/신규세팅.md",) if not (ROOT / p).exists()]

    return f"""# 레포 사실 시트 (코드에서 자동 수집, 기준 {today}, 브랜치 `{branch}`, 커밋 `{head}`)

## 모델과 로컬 전용 (`src/config/llm.py`)
- `DEFAULT_MODEL` = `{llm.DEFAULT_MODEL}`, `HIGH_PERF_MODEL` = `{llm.HIGH_PERF_MODEL}` (기본은 두 Tier 모두 `gemma4:12b`)
- `gemma4:26b`는 선택이다. 셸 환경변수 `ORCH_HIGH_PERF_MODEL=gemma4:26b`일 때만 Tier 1로 쓴다. 16GB 개발 장비에서는 쓰지 않는다
- 요청 모델이 Ollama에 없으면 `gemma4:12b`로 대체하고 `[LLM fallback]`을 출력한다
- `get_llm()`은 `ollama/` 모델만 받고 `provider="ollama"`, `base_url={llm.OLLAMA_BASE_URL}`, `api_key="ollama"`를 명시한다. 외부 LLM API로 대체하지 않는다
- `ensure_ollama()`가 `get_llm()` 때마다 서버를 점검하고, 꺼져 있으면 `ollama serve`를 띄운다(`OLLAMA_CONTEXT_LENGTH` 기본 {llm.OLLAMA_CONTEXT_LENGTH}). 그래도 안 되면 `LocalLLMUnavailable`로 멈춘다
- 호출 1건 상한: `max_tokens` {llm.MAX_TOKENS}, 타임아웃 {llm.LLM_TIMEOUT_SEC}초 (`ORCH_MAX_TOKENS`, `ORCH_LLM_TIMEOUT_SEC`)
- 모델의 생각(reasoning) 단계: {'켬' if llm.THINKING else '끔'} (`reasoning_effort="none"`, 켜려면 `ORCH_THINKING=1`)
- CrewAI 텔레메트리, 트레이싱, 버전 확인은 `src/__init__.py`에서 끈다
- Ollama 서버가 꺼져 있으면 CrewAI 오류가 "Failed to connect to OpenAI API"로 찍힌다(Ollama를 OpenAI 호환 방식으로 부르기 때문, 실제 OpenAI 호출 아님)

## 준비와 실행
- 한 번에 준비: `./scripts/setup.sh` (git 훅, `.venv`, 의존성, `.env`, Ollama 서버 기동, `gemma4:12b` 받기). `--with-26b`는 26b도 받는다. 재실행해도 안전하다
- 그다음 `source .venv/bin/activate` → `python main.py gui`. `ollama serve`를 따로 띄우지 않아도 된다
- Python: 3.13 (`.venv`), `pyproject.toml` 최소 {py_min.group(1) if py_min else "?"}
- 의존성(`requirements.txt`): {", ".join(f"`{r}`" for r in reqs)}
- 테스트(LLM, 노션, Ollama 서버 호출 없음): {", ".join(f"`python tests/{t}`" for t in tests)}

## CLI 명령 ({len(COMMANDS)}개, `main.py` `COMMANDS`)
{cmds}

## GUI (에이전트 사무실, `src/gui/`)
- `python main.py gui` → `http://127.0.0.1:8765`. GUI는 `master`에 합쳐져 있다(커밋 `6c8d09b`)
- 지시 채팅: @멘션 또는 라우터(`gemma4:12b`)가 담당을 고른다. 1명이면 작업, 2명 이상이면 라운드 회의(최대 3라운드), `@design`은 디자인 회의
- 노션 문서 지시("노션"+"최신화/반영/수정" 등) 또는 `@docs`는 라우터를 거치지 않고 서기에이전트가 편집안을 만든다(`output/notion-update-draft.md`). 반영은 노션 편집 에이전트가 노션 API로 한다
- 쓰기 권한 에이전트(`codegen-developer`)는 @멘션으로만 부른다
- 확인함: 승인하면 회의록을 노션 `에이전트 회의록` 하위 페이지로, 결정사항을 `의사결정 기록` 끝에 쓴다(`src/gui/review.py`). `#로컬` 회의는 쓰지 않는다
- 환경 점검(`src/gui/health.py`, `GET /api/health`): Ollama와 노션 연동 페이지 접근을 확인해 채팅에 `점검 경고`로 띄운다. 작업 중 노션 API 오류는 `노션 접근 오류`로 뜬다

## 구조 (개수는 파일 수)
- 에이전트 YAML(`agents/`): {len(agents)}개, 인라인 에이전트 2개(CodegenCrew, NotionEditCrew)
- Crew(`src/crews/`): {len(crews)}개 — {", ".join(crews)}
- 스크립트(`scripts/`): Python {len(scripts_py)}개, 셸 {len(scripts_sh)}개({", ".join(f"`{s}`" for s in scripts_sh)})
- Claude Code 서브에이전트(`.claude/agents/`): {len(claude_agents)}개
- 노션 쓰기 도구가 연결된 Crew: {", ".join(wired) or "없음 (docs, notion-edit Crew 모두 읽기 도구만)"}
- 파일 도구 상대경로: 이 레포 루트 기준, 없으면 레포 상위 폴더 기준(`src/tools/file_tools.py`)
{"- 레포에 없는 파일: " + ", ".join(f"`{g}`" for g in gone) if gone else ""}
"""


def split_sections(page_text: str) -> list[tuple[str, str]]:
    """노션 페이지 마크다운 → [(H2 제목, 본문)]. H2 앞부분은 '머리말'."""
    parts = re.split(r"^(## .+)$", page_text, flags=re.M)
    out = [("머리말", parts[0].strip())] if parts[0].strip() else []
    for i in range(1, len(parts), 2):
        out.append((parts[i][3:].strip(), parts[i + 1].strip() if i + 1 < len(parts) else ""))
    return out


def section_prompt(title: str, body: str, facts: str, today: str) -> str:
    clipped = body if len(body) <= SECTION_CLIP else body[:SECTION_CLIP] + "\n…(이하 생략)"
    return f"""당신은 서기관리 에이전트다. 노션 `{TARGET_PAGE}` 페이지의 섹션 하나를 레포 사실 시트와 대조해 편집안을 쓴다.
오늘은 {today}다.

{RULES}

{facts}

[노션 섹션 원문: ## {title}]
{clipped}

[할 일]
- 섹션 원문 중 사실 시트와 어긋나는(낡은) 문장, 표 셀, 코드 블록 줄만 찾는다
- 각 변경을 아래 형식으로 쓴다. 연산은 SUB(글자 일부 교체), CELL(표 셀 교체), REPLACE(연속 블록 교체), INSERT_AFTER(삽입), DELETE(삭제) 중 하나다
- "현재 내용"은 섹션 원문에서 글자 그대로 옮긴다. 원문에 없는 글자를 현재 내용으로 쓰지 마라
- "근거"에는 사실 시트의 해당 줄을 그대로 옮긴다
- 고칠 것이 없으면 "변경 없음 — 이유" 한 줄만 쓴다

[출력 형식 — 이것만 쓴다]
### 변경 N: 연산 — 요약
- 위치: (섹션 안의 소제목이나 표 행)
- 현재 내용: ...
- 바꿀 내용: ...
- 근거: ...
"""


def _secretary_speaker() -> Callable[[str], str]:
    """서기에이전트 페르소나로 로컬 모델 1회 호출. 도구 없음(필요한 사실은 프롬프트에 다 있다)."""
    from crewai import Agent, Crew, Process, Task

    from src.config.llm import HIGH_PERF_MODEL, get_llm
    from src.gui.roster import load_roster

    spec = next((a for a in load_roster() if a.get("agent_id") == "doc-secretary"), {})

    def speak(prompt: str) -> str:
        agent = Agent(role=spec.get("role") or "서기관리 에이전트",
                      goal=str(spec.get("goal") or "문서 정합성 검증").strip(),
                      backstory=str(spec.get("backstory") or "테크니컬 라이터").strip(),
                      llm=get_llm(HIGH_PERF_MODEL), tools=[], allow_delegation=False, verbose=True)
        task = Task(description=prompt, expected_output="섹션 편집안(변경 N 형식) 또는 '변경 없음 — 이유'", agent=agent)
        return str(Crew(agents=[agent], tasks=[task], process=Process.sequential, verbose=True).kickoff()).strip()

    return speak


def build_draft(today: str, facts: str, results: list[tuple[str, str]], notes: list[str]) -> str:
    branch, head = _git("branch", "--show-current"), _git("log", "-1", "--format=%h")
    lines = [f"# Notion 편집안 — `{TARGET_PAGE}`", "",
             f"기준: {today}, 레포 `AI-orchestrator` 브랜치 `{branch}` 커밋 `{head}`",
             "작성: 서기관리 에이전트(로컬 모델, GUI 지시). 사실 근거: `output/notion-repo-facts.md`(코드에서 자동 수집)",
             "반영: 노션 편집 에이전트가 이 편집안을 노션 API로 반영한다(`python main.py notion-edit`)", ""]
    for title, out in results:
        lines += [f"## {TARGET_PAGE} › {title}", "", out.strip() or "변경 없음 — 출력 없음", ""]
    lines += ["## 바꾸지 않기로 한 항목", "", "- 각 섹션의 '변경 없음' 줄을 본다", "",
              "## 사용자 결정 필요", "", *([f"- {n}" for n in notes] or ["- 없음"]), "",
              "## 노션 밖 메모", "", "- 사실 시트는 코드 기준이다. 레포 문서가 코드와 다르면 코드를 따른다", ""]
    return "\n".join(lines)


def run(instruction: str, emit: Callable[[str], None] | None = None,
        speak: Callable[[str], str] | None = None, read_page: Callable[[str], str] | None = None) -> str:
    """편집안 생성. 반환: 채팅에 보일 요약. speak/read_page는 테스트용으로 바꿔 끼운다."""
    from src.tools.notion_tools import _read_page_raw

    emit = emit or (lambda _m: None)
    today = f"{datetime.now():%Y-%m-%d}"
    facts = repo_facts(today)
    FACTS_PATH.parent.mkdir(parents=True, exist_ok=True)
    FACTS_PATH.write_text(facts, encoding="utf-8")

    page = (read_page or _read_page_raw)(TARGET_PAGE)
    if not page.strip() or page.startswith(("Notion API", "페이지를 찾을 수 없습니다", "NOTION_TOKEN")):
        raise RuntimeError(f"노션 `{TARGET_PAGE}` 페이지를 읽지 못했습니다: {page[:200]}")

    sections = split_sections(page)
    speak = speak or _secretary_speaker()
    notes, results = [], []
    for i, (title, body) in enumerate(sections, 1):
        emit(f"섹션 {i}/{len(sections)} 검토: {title}")
        if len(body) > SECTION_CLIP:
            notes.append(f"`{title}` 섹션이 {len(body)}자라 앞 {SECTION_CLIP}자만 검토했다. 나머지는 사람이 확인한다")
        try:
            results.append((title, speak(section_prompt(title, body, facts, today))))
        except Exception as e:  # 한 섹션 실패가 전체를 멈추지 않게
            results.append((title, f"검토 실패: {e}"))
            notes.append(f"`{title}` 섹션 검토 실패: {e}")

    DRAFT_PATH.write_text(build_draft(today, facts, results, notes), encoding="utf-8")
    changed = sum(len(re.findall(r"^### 변경 \d+", out, re.M)) for _, out in results)
    return (f"노션 `{TARGET_PAGE}` 편집안을 만들었습니다: 섹션 {len(sections)}개, 변경 {changed}건.\n"
            f"- 편집안: `output/notion-update-draft.md`\n- 사실 시트: `output/notion-repo-facts.md`\n"
            "노션 반영은 노션 편집 에이전트가 합니다: `python main.py notion-edit <페이지> \"편집안 반영\"` 또는 채팅 `@notion-editor`.")
