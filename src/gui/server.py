"""FastAPI 서버 — REST + WebSocket + 정적 파일 서빙."""

from __future__ import annotations

import asyncio
import json
import threading
import time
from pathlib import Path
from typing import Any

from fastapi import Body, FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles

from src.gui import review
from src.gui.bus import CLOSE_SENTINEL, event_bus
from src.gui.events import OfficeEvent, OfficePayload
from src.gui.roster import load_roster
from src.gui.runner import crew_runner

WEB_DIR = Path(__file__).parent / "web"

app = FastAPI(title="AI Interview Office", docs_url=None, redoc_url=None)


@app.on_event("startup")
async def _bind_bus() -> None:
    """uvicorn이 만든 이벤트 루프에 bus를 바인딩 + 리스너 연결."""
    from src.gui.listener import gui_listener
    from src.tools import notion_tools
    event_bus.bind_loop(asyncio.get_running_loop())
    gui_listener._broadcast = event_bus.broadcast_threadsafe
    notion_tools.ERROR_HOOKS.append(_notion_error)
    _bind_human()
    try:
        from src.gui.dispatch import recover_unfinished
        recover_unfinished()
    except Exception as e:
        print(f"[startup] 끊긴 실행 정리 실패: {e}")
    threading.Thread(target=announce_health, name="health", daemon=True).start()


def _submit(d: dict[str, Any]) -> None:
    """dispatch 결과를 실행 큐에 넣는다(지시 채팅과 사람 확인 응답이 같이 쓴다)."""
    mode = ("노션 편집안" if d.get("notion_docs") else
            "디자인 회의" if d.get("design") else ("회의" if len(d["agents"]) >= 2 else "작업"))
    queued = crew_runner.queued + (1 if crew_runner.is_busy else 0)
    _emit("router.decided", run_id=d["run_id"],
          text=f"[{mode}] {d['agenda']} — {', '.join(d['agents'])}"
          + (f" · 작업 {d['task_id']}" if d.get("task_id") else "")
          + (f" · 대기열 {queued}번째" if queued else ""))
    crew_runner.run(d["agenda"], d["run"], run_id=d["run_id"])


def _bind_human() -> None:
    """사람 확인 항목 이벤트를 버스로 보내고, 답이 오면 다음 단계(재배정, 작업 연결)를 잇는다."""
    from src.core import human
    from src.gui.dispatch import register_human_handlers

    def relay(kind: str, item: dict[str, Any]) -> None:
        _emit(kind, run_id=item.get("run_id"),
              text=json.dumps({k: item.get(k) for k in ("id", "kind", "title", "workspace", "task_id")},
                              ensure_ascii=False))
    human.subscribe(relay)
    register_human_handlers(_submit, on_event=lambda t, p: _emit(t, **p))


# ── 환경 점검 — 사용자가 알아야 대응할 수 있는 문제를 채팅에 띄운다 ──

_last_notion_error: dict[str, float] = {}


def _notion_error(msg: str) -> None:
    """노션 API 오류 → 채팅 경고. 같은 문장은 60초에 한 번만."""
    now = time.monotonic()
    if now - _last_notion_error.get(msg, -1e9) < 60:
        return
    _last_notion_error[msg] = now
    _emit("notion.error", text=msg)


def announce_health() -> list[str]:
    """Ollama와 노션 연동을 점검해 문제마다 health.warning을 보낸다. 반환: 경고 문장 목록."""
    from src.gui.health import check_all, problems

    found = problems(check_all())
    for msg in found:
        _emit("health.warning", text=msg)
    return found


@app.get("/api/health")
def get_health() -> dict[str, Any]:
    from src.gui.health import check_all, problems

    h = check_all()
    return {**h, "problems": problems(h)}


# ── REST ──

@app.get("/api/agents")
def get_agents() -> list[dict[str, Any]]:
    from src.gui.dispatch import WRITER_IDS

    roster = load_roster()
    for a in roster:  # 프론트 멘션 목록에서 '쓰기 가능'을 표시하려면 필요하다
        a["writer"] = a.get("agent_id") in WRITER_IDS
    return roster


@app.get("/api/crews")
def get_crews() -> list[dict[str, str]]:
    # main.py COMMANDS 재사용 (lazy import)
    from main import COMMANDS
    return [{"name": k, "description": v[0]} for k, v in COMMANDS.items()
            if k not in ("gui", "notion")]


@app.get("/api/status")
def get_status() -> dict[str, Any]:
    from src.gui.progress import tracker

    s = crew_runner.current
    progress = tracker.snapshot(crew_runner.is_busy)  # '진행중' 표시의 근거 (src/gui/progress.py)
    waiting = [{"run_id": w.run_id, "agenda": w.crew} for w in crew_runner.waiting]
    if s is None:
        return {"busy": False, "queued": crew_runner.queued, "waiting": waiting, "progress": progress}
    return {
        "busy": crew_runner.is_busy,
        "progress": progress,
        "queued": crew_runner.queued,
        "waiting": waiting,
        "run_id": s.run_id,
        "crew": s.crew,
        "status": s.status.value,
        "started_at": s.started_at.isoformat() if s.started_at else None,
        "error": s.error,
    }


@app.post("/api/run/{crew_name}")
def run_crew(crew_name: str) -> dict[str, str]:
    from main import COMMANDS
    if crew_name not in COMMANDS:
        return {"error": f"알 수 없는 크루: {crew_name}"}
    _, func = COMMANDS[crew_name]
    crew_runner.run(crew_name, func)
    return {"status": "started", "crew": crew_name}


# ── 지시 채팅 (07 §8) ──

def _emit(type_: str, **payload: Any) -> None:
    """서버 스레드에서 OfficeEvent 브로드캐스트. 리스너와 같은 포맷을 쓴다."""
    text = payload.pop("text", None)
    event_bus.broadcast_threadsafe(
        OfficeEvent(type=type_, run_id=payload.pop("run_id", None),
                    payload=OfficePayload(text=text if text is not None
                                          else json.dumps(payload, ensure_ascii=False)))
    )


@app.post("/api/message")
def post_message(text: str = Body(..., embed=True)) -> dict[str, Any]:
    """메시지 → 라우팅 → 큐 투입. 라우터 판정 불가 시 실행하지 않고 되묻는다."""
    from src.gui.dispatch import dispatch

    text = (text or "").strip()
    if not text:
        return {"ask": "지시 내용을 입력해 주세요."}

    _emit("user.message", text=text)
    d = dispatch(text, on_event=lambda t, p: _emit(t, **p))
    if d.get("interjected"):
        _emit("meeting.interjection", run_id=d["interjected"],
              text=f"다음 라운드에 반영합니다: {d['note']}")
        return {"interjected": d["interjected"]}
    if d.get("ask"):
        _emit("router.decided", text=d["ask"] + (" — 내 할 일 탭에서 정해 주세요." if d.get("human") else ""))
        return {"ask": d["ask"], "human": d.get("human")}

    _submit(d)
    return {"run_id": d["run_id"], "agents": d["agents"], "agenda": d["agenda"],
            "task_id": d.get("task_id"), "workspace": d.get("workspace")}


# ── 사람 확인 항목 — 내 할 일 탭 (docs/renewal.md 5-7) ──

@app.get("/api/human")
def human_list() -> dict[str, Any]:
    from src.core import human
    return {"pending": human.pending(), "self_confirmed": human.self_confirmed_list(),
            "reviews": review.pending()}


@app.post("/api/human/{item_id}")
def human_resolve(item_id: str, choice: str = Body(...), note: str = Body("")) -> dict[str, Any]:
    from src.core import human
    out = human.resolve(item_id, choice, note)
    return {k: v for k, v in out.items() if k != "item"} | ({"kind": out["item"]["kind"]} if out.get("item") else {})


@app.post("/api/human-override")
def human_override(workspace: str = Body(...), ref: str = Body(...), value: str = Body(...),
                   note: str = Body("")) -> dict[str, Any]:
    from src.core import human
    return human.override(workspace, ref, value, note)


@app.get("/api/tasks")
def task_list() -> list[dict[str, Any]]:
    from src.core import tasks
    from src.core.workspace import registry
    out = []
    for ws in registry().items.values():
        for t in tasks.all_tasks(ws):
            out.append({k: t.get(k) for k in ("task_id", "workspace", "title", "target", "status", "updated_at")}
                       | {"runs": len(t.get("runs", []))})
    return sorted(out, key=lambda t: t.get("updated_at") or "", reverse=True)


# ── 재접속 복원 ──

@app.get("/api/events")
async def get_events(since: int = 0, epoch: str | None = None) -> dict[str, Any]:
    """최근 이벤트 줄(OfficeEvent JSON 문자열). 새로고침·재접속 시 화면을 다시 쌓는 데 쓴다.

    async로 둔다 — 버퍼는 이벤트 루프 스레드에서 쓰이므로 같은 스레드에서 읽어야 안전하다.
    """
    return event_bus.since(max(0, since), epoch)


# ── 확인함 (07 §7) ──

@app.get("/api/review")
def review_list() -> list[dict[str, Any]]:
    return review.pending()


@app.get("/api/review/{run_id}")
def review_preview(run_id: str) -> dict[str, Any]:
    return review.preview(run_id)


@app.post("/api/review/{run_id}/approve")
def review_approve(run_id: str) -> dict[str, Any]:
    return review.approve(run_id)


@app.post("/api/review/{run_id}/republish")
def review_republish(run_id: str) -> dict[str, Any]:
    return review.republish(run_id)


@app.post("/api/review/{run_id}/reject")
def review_reject(run_id: str) -> dict[str, Any]:
    return review.reject(run_id)


# ── WebSocket ──

@app.websocket("/ws/office")
async def ws_office(ws: WebSocket) -> None:
    await ws.accept()
    q = event_bus.subscribe()
    try:
        while True:
            line = await q.get()
            if line == CLOSE_SENTINEL:
                # 따라오지 못해 버스에서 떨어진 클라이언트 — 닫아서 재접속(+복원)을 유도한다
                await ws.close(code=1013)
                break
            await ws.send_text(line)
    except (WebSocketDisconnect, Exception):
        pass
    finally:
        event_bus.unsubscribe(q)


# ── 프론트 서빙 ──

@app.get("/")
def index() -> HTMLResponse:
    return HTMLResponse((WEB_DIR / "index.html").read_text(encoding="utf-8"))


if WEB_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(WEB_DIR)), name="static")


def start_server(host: str = "127.0.0.1", port: int = 8765) -> None:
    """GUI 서버 기동."""
    import uvicorn
    import webbrowser

    url = f"http://{host}:{port}"
    print(f"\n  Office: {url}\n")
    webbrowser.open(url)

    uvicorn.run(app, host=host, port=port)
