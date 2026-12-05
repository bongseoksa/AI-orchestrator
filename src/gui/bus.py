"""EventBus — asyncio 기반 WebSocket fan-out + 재접속용 최근 이벤트 버퍼.

GUIEventListener(워커 스레드)에서 call_soon_threadsafe로 이벤트를 넣으면,
연결된 모든 WebSocket 클라이언트에 브로드캐스트한다.

재접속 복원: 브로드캐스트한 JSON 줄을 순번(seq)과 함께 최근 BACKLOG개 보관한다.
클라이언트는 /api/events?since=<seq>로 놓친 줄을 받아 간다. WebSocket으로 나가는
메시지는 OfficeEvent JSON 그대로다 (순번을 섞지 않는다 — 와이어 포맷 불변).
버퍼는 이벤트 루프 스레드에서만 만진다. 읽는 쪽(server.get_events)도 async 핸들러다.
"""

from __future__ import annotations

import asyncio
import uuid
from collections import deque
from typing import Any

from src.gui.events import OfficeEvent

# 큐가 가득 차 끊어야 하는 클라이언트에게 넣는 신호. 서버 WS 루프가 받으면 연결을 닫고,
# 클라이언트는 재접속하면서 /api/events로 빠진 구간을 채운다.
CLOSE_SENTINEL = "\x00close"

BACKLOG = 1000
CLIENT_QUEUE = 1024


class EventBus:
    def __init__(self) -> None:
        self._clients: set[asyncio.Queue[str]] = set()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._backlog: deque[tuple[int, str]] = deque(maxlen=BACKLOG)
        self._seq = 0
        # 서버가 재시작되면 seq가 0부터 다시 센다. 클라이언트가 이전 seq로 물으면
        # 엉뚱한 구간을 받으므로 기동마다 바뀌는 epoch로 구분한다.
        self.epoch = uuid.uuid4().hex[:8]

    def bind_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    def subscribe(self) -> asyncio.Queue[str]:
        q: asyncio.Queue[str] = asyncio.Queue(maxsize=CLIENT_QUEUE)
        self._clients.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue[str]) -> None:
        self._clients.discard(q)

    def broadcast_threadsafe(self, event: OfficeEvent) -> None:
        """워커 스레드에서 호출. asyncio 루프에 안전하게 전달 (§8-2)."""
        if self._loop is None:
            return
        self._loop.call_soon_threadsafe(self._broadcast_sync, event.to_json())

    def _broadcast_sync(self, line: str) -> None:
        self._seq += 1
        self._backlog.append((self._seq, line))
        dead: list[asyncio.Queue[str]] = []
        for q in self._clients:
            try:
                q.put_nowait(line)
            except asyncio.QueueFull:
                dead.append(q)
        for q in dead:
            # 예전에는 조용히 빼기만 해서, 클라이언트는 '연결됨'으로 보이는데 아무것도 못 받았다.
            # 큐를 비우고 닫기 신호를 넣어 WS를 끊는다 → 클라이언트가 재접속해 버퍼로 복원한다.
            self._clients.discard(q)
            while not q.empty():
                q.get_nowait()
            q.put_nowait(CLOSE_SENTINEL)

    def since(self, seq: int, epoch: str | None = None) -> dict[str, Any]:
        """seq 이후의 이벤트 줄. 이벤트 루프 스레드에서만 호출한다.

        reset: 서버가 재시작됐다 (클라이언트 상태를 버리고 처음부터 다시 쌓아야 한다)
        truncated: 버퍼가 밀려나 일부를 잃었다 (마찬가지로 처음부터 다시 쌓는다)
        """
        reset = bool(epoch) and epoch != self.epoch
        if reset or seq > self._seq:
            seq, reset = 0, True
        oldest = self._backlog[0][0] if self._backlog else self._seq + 1
        truncated = seq > 0 and seq < oldest - 1
        if truncated:
            seq = 0
        return {
            "epoch": self.epoch,
            "seq": self._seq,
            "reset": reset,
            "truncated": truncated,
            "lines": [line for s, line in self._backlog if s > seq],
        }


event_bus = EventBus()
