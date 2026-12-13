"""GUIEventListener — CrewAI 이벤트를 OfficeEvent로 변환, 콘솔 출력 + JSONL 적재.

crew_logger.py의 형제 리스너. 같은 이벤트 버스에 병존한다.
사용법: main.py에서 import만 하면 자동 등록.
    from src.gui.listener import gui_listener  # noqa: F401
"""

from __future__ import annotations

import sys
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import IO, Any

from crewai.events import BaseEventListener
from crewai.events import (
    CrewKickoffStartedEvent,
    CrewKickoffCompletedEvent,
    CrewKickoffFailedEvent,
    AgentExecutionStartedEvent,
    AgentExecutionCompletedEvent,
    AgentExecutionErrorEvent,
    TaskStartedEvent,
    TaskCompletedEvent,
    TaskFailedEvent,
    ToolUsageStartedEvent,
    ToolUsageFinishedEvent,
    ToolUsageErrorEvent,
    LLMCallStartedEvent,
    LLMCallCompletedEvent,
    LLMCallFailedEvent,
)

from src.gui.events import OfficeEvent, OfficePayload
from src.gui.progress import tracker

SESSIONS_DIR = Path(__file__).resolve().parent.parent.parent / "gui_data" / "sessions"

# ponytail: 콘솔 색상, 실 사용시 colorama 등으로 대체
_BLUE = "\033[94m"
_RESET = "\033[0m"


def _agent_label(event: Any) -> str | None:
    role = getattr(event, "agent_role", None)
    if role:
        return role
    agent = getattr(event, "agent", None)
    if agent and hasattr(agent, "role"):
        return agent.role
    return None


def _tool_key(event: Any) -> str:
    """도구 시작·끝을 짝짓는 키 (progress.tracker용)."""
    who = getattr(event, "agent_key", None) or _agent_label(event) or ""
    return f"{who}:{getattr(event, 'tool_name', '')}"


def _task_label(event: Any) -> str | None:
    name = getattr(event, "task_name", None)
    if name:
        return name
    task = getattr(event, "task", None)
    if task:
        desc = getattr(task, "description", None)
        if desc:
            return str(desc)[:80]
        return str(task)[:80]
    return None


class GUIEventListener(BaseEventListener):
    """CrewAI 이벤트 → OfficeEvent JSON 변환 + 콘솔 출력 + JSONL 적재."""

    def __init__(self) -> None:
        super().__init__()
        self._run_id: str | None = None
        self._crew_name: str | None = None
        self._crew_start: datetime | None = None
        self._jsonl: IO[str] | None = None
        # 외부에서 주입 가능 (GM1+: bus.broadcast)
        self._broadcast: Any = None
        # 라운드 회의 범위 (dispatch.run_meeting). 회의는 발언마다 작은 Crew를 (병렬로) 돌린다.
        # 범위 안에서는 하위 Crew의 시작·완료를 내보내지 않고, 모든 이벤트를 회의 하나의
        # run_id·crew로 묶는다 — 하위 Crew가 _run_id/_crew_name을 서로 덮어쓰지 않게 한다.
        self._scope: tuple[str, str] | None = None

    @contextmanager
    def meeting_scope(self, run_id: str, name: str) -> Iterator[None]:
        """회의 1건을 crew.started → (발언 이벤트들) → crew.completed/failed 하나로 묶는다."""
        self._scope = (run_id, name)
        self._run_id, self._crew_name, self._crew_start = run_id, name, datetime.now()
        self._open_session(run_id)
        self._emit(self._make("crew.started"))
        try:
            yield
        except Exception as e:
            self._emit(self._make("crew.failed", payload=OfficePayload(error=str(e))))
            raise
        else:
            elapsed = (datetime.now() - self._crew_start).total_seconds()
            self._emit(self._make("crew.completed", payload=OfficePayload(elapsed_sec=elapsed)))
        finally:
            self._scope = None
            self._close_session()

    def emit(self, type_: str, text: str | None = None, error: str | None = None, **kwargs: Any) -> None:
        """CrewAI 밖의 이벤트(회의 라운드, 쟁점 등)를 같은 경로로 내보낸다."""
        self._emit(self._make(type_, payload=OfficePayload(text=text, error=error), **kwargs))

    def _emit(self, event: OfficeEvent) -> None:
        """OfficeEvent를 콘솔 + JSONL + (향후) WebSocket으로 방출."""
        line = event.to_json()

        # 1) 콘솔
        print(f"{_BLUE}[OFFICE]{_RESET} {line}", file=sys.stderr)

        # 2) JSONL 적재 (무절단 — §8-5 D8)
        if self._jsonl and not self._jsonl.closed:
            self._jsonl.write(line + "\n")
            self._jsonl.flush()

        # 3) 향후 WebSocket broadcast hook
        if self._broadcast:
            try:
                self._broadcast(event)
            except Exception:
                pass  # 리스너 예외가 Crew 실행을 멈추면 안 된다

    def _open_session(self, run_id: str) -> None:
        # 세션 로그는 워크스페이스별 경로에 둔다(docs/renewal.md 5-8). 설정이 없으면 gui_data/sessions
        from src.core.workspace import current
        sessions = current().sessions
        sessions.mkdir(parents=True, exist_ok=True)
        path = sessions / f"{run_id}.jsonl"
        self._jsonl = open(path, "a", encoding="utf-8")

    def _close_session(self) -> None:
        if self._jsonl and not self._jsonl.closed:
            self._jsonl.close()
            self._jsonl = None

    def _make(self, type_: str, **kwargs: Any) -> OfficeEvent:
        return OfficeEvent(
            type=type_,
            run_id=self._run_id,
            crew=self._crew_name,
            **kwargs,
        )

    def setup_listeners(self, crewai_event_bus: Any) -> None:

        # ── Crew ──

        @crewai_event_bus.on(CrewKickoffStartedEvent)
        def on_crew_start(source: Any, event: CrewKickoffStartedEvent) -> None:
            if self._scope:
                return  # 회의 안의 발언용 Crew — 회의 범위가 시작을 이미 알렸다
            self._crew_name = getattr(event, "crew_name", None) or "unknown"
            self._run_id = f"{self._crew_name}_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
            self._crew_start = datetime.now()
            self._open_session(self._run_id)
            self._emit(self._make(
                "crew.started",
                payload=OfficePayload(text=str(event.inputs) if event.inputs else None),
            ))

        @crewai_event_bus.on(CrewKickoffCompletedEvent)
        def on_crew_done(source: Any, event: CrewKickoffCompletedEvent) -> None:
            if self._scope:
                return
            elapsed = None
            if self._crew_start:
                elapsed = (datetime.now() - self._crew_start).total_seconds()
            self._emit(self._make(
                "crew.completed",
                payload=OfficePayload(
                    text=str(event.output) if event.output else None,  # 무절단
                    tokens={"total": event.total_tokens} if event.total_tokens else None,
                    elapsed_sec=elapsed,
                ),
            ))
            self._close_session()

        @crewai_event_bus.on(CrewKickoffFailedEvent)
        def on_crew_fail(source: Any, event: CrewKickoffFailedEvent) -> None:
            if self._scope:
                return  # 발언 실패는 회의가 agent.error로 알리고 계속 진행한다
            self._emit(self._make(
                "crew.failed",
                payload=OfficePayload(error=str(event.error)),
            ))
            self._close_session()

        # ── Agent ──

        @crewai_event_bus.on(AgentExecutionStartedEvent)
        def on_agent_start(source: Any, event: AgentExecutionStartedEvent) -> None:
            self._emit(self._make(
                "agent.started",
                agent=_agent_label(event),
                task=_task_label(event),
            ))

        @crewai_event_bus.on(AgentExecutionCompletedEvent)
        def on_agent_done(source: Any, event: AgentExecutionCompletedEvent) -> None:
            output = str(event.output) if event.output else ""
            self._emit(self._make(
                "agent.completed",
                agent=_agent_label(event),
                task=_task_label(event),
                payload=OfficePayload(
                    text=output,  # 무절단 — 표시용 절단은 프론트에서
                    output_len=len(output),
                ),
            ))

        @crewai_event_bus.on(AgentExecutionErrorEvent)
        def on_agent_error(source: Any, event: AgentExecutionErrorEvent) -> None:
            self._emit(self._make(
                "agent.error",
                agent=_agent_label(event),
                payload=OfficePayload(error=str(event.error)),
            ))

        # ── Task ──

        @crewai_event_bus.on(TaskStartedEvent)
        def on_task_start(source: Any, event: TaskStartedEvent) -> None:
            self._emit(self._make("task.started", task=_task_label(event)))

        @crewai_event_bus.on(TaskCompletedEvent)
        def on_task_done(source: Any, event: TaskCompletedEvent) -> None:
            output = event.output
            out_file = getattr(output, "output_file", None) or None
            raw = output.raw if hasattr(output, "raw") and output.raw else ""
            self._emit(self._make(
                "task.completed",
                task=_task_label(event),
                payload=OfficePayload(
                    text=raw,  # 무절단
                    output_len=len(raw),
                    output_file=str(out_file) if out_file else None,
                ),
            ))

        @crewai_event_bus.on(TaskFailedEvent)
        def on_task_fail(source: Any, event: TaskFailedEvent) -> None:
            self._emit(self._make(
                "task.failed",
                task=_task_label(event),
                payload=OfficePayload(error=str(event.error)),
            ))

        # ── Tool ──

        @crewai_event_bus.on(ToolUsageStartedEvent)
        def on_tool_start(source: Any, event: ToolUsageStartedEvent) -> None:
            tracker.tool_started(_tool_key(event))
            self._emit(self._make(
                "tool.started",
                agent=_agent_label(event),
                tool=getattr(event, "tool_name", None),
                payload=OfficePayload(text=str(getattr(event, "tool_args", ""))),
            ))

        @crewai_event_bus.on(ToolUsageFinishedEvent)
        def on_tool_done(source: Any, event: ToolUsageFinishedEvent) -> None:
            tracker.tool_ended(_tool_key(event))
            output = str(event.output) if event.output else ""
            self._emit(self._make(
                "tool.finished",
                agent=_agent_label(event),
                tool=getattr(event, "tool_name", None),
                payload=OfficePayload(
                    text=output,  # 무절단
                    output_len=len(output),
                    from_cache=event.from_cache if hasattr(event, "from_cache") else None,
                ),
            ))

        @crewai_event_bus.on(ToolUsageErrorEvent)
        def on_tool_error(source: Any, event: ToolUsageErrorEvent) -> None:
            tracker.tool_ended(_tool_key(event))
            self._emit(self._make(
                "tool.error",
                agent=_agent_label(event),
                tool=getattr(event, "tool_name", None),
                payload=OfficePayload(error=str(event.error)),
            ))

        # ── LLM ──
        # 호출 시작은 화면에 내보내지 않는다. 진행 판정(progress.tracker)에만 쓴다.
        # 응답 조각 신호는 CrewAI 이벤트가 아니라 src/config/llm.py의 ACTIVITY_HOOKS로 받는다(생각 단계 포함).

        @crewai_event_bus.on(LLMCallStartedEvent)
        def on_llm_start(source: Any, event: LLMCallStartedEvent) -> None:
            tracker.llm_started(event.call_id)


        @crewai_event_bus.on(LLMCallCompletedEvent)
        def on_llm_done(source: Any, event: LLMCallCompletedEvent) -> None:
            tracker.llm_ended(event.call_id)
            usage = event.usage or {}
            # agent를 채워야 프론트가 에이전트별 토큰을 셀 수 있다. 이벤트에 정보가 없으면 None.
            self._emit(self._make(
                "llm.completed",
                agent=_agent_label(event),
                payload=OfficePayload(
                    text=str(event.response) if event.response else None,  # 무절단
                    tokens={
                        "prompt": usage.get("prompt_tokens"),
                        "completion": usage.get("completion_tokens"),
                    },
                ),
            ))

        @crewai_event_bus.on(LLMCallFailedEvent)
        def on_llm_fail(source: Any, event: LLMCallFailedEvent) -> None:
            tracker.llm_ended(event.call_id)
            self._emit(self._make(
                "llm.failed",
                agent=_agent_label(event),
                payload=OfficePayload(error=str(event.error)),
            ))


# 모듈 로드 시 글로벌 인스턴스 → CrewAI 이벤트 버스 자동 등록
gui_listener = GUIEventListener()
