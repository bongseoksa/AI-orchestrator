"""파일 저장 규약 (docs/renewal.md 5-8 "파일 저장 규약")

- 공유 JSON은 같은 폴더의 임시 파일에 쓴 뒤 os.replace로 바꾼다(원자적 교체, 반쯤 쓴 파일이 남지 않는다).
- 원장은 append 전용 JSONL이다. 한 줄이 한 기록이고, 이미 쓴 줄은 고치지 않는다.
- 모든 저장 형식에 스키마 버전(`schema`)을 둔다.
- 쓰기는 파일 경로별 잠금으로 직렬화한다. 실행은 하나여도 GUI 요청 처리 스레드와 실행 스레드가 같은 파일을 쓸 수 있다.
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
from collections import defaultdict
from pathlib import Path
from typing import Any, Callable

SCHEMA_VERSION = 1

_locks: dict[str, threading.RLock] = defaultdict(threading.RLock)
_locks_guard = threading.Lock()


def lock_for(path: Path) -> threading.RLock:
    with _locks_guard:
        return _locks[str(Path(path).resolve())]


def write_json(path: Path, data: dict[str, Any]) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {"schema": SCHEMA_VERSION, **{k: v for k, v in data.items() if k != "schema"}}
    with lock_for(path):
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
            os.replace(tmp, path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise


def read_json(path: Path, default: Any = None) -> Any:
    path = Path(path)
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return default


def update_json(path: Path, fn: Callable[[dict[str, Any]], dict[str, Any] | None],
                default: dict[str, Any] | None = None) -> dict[str, Any]:
    """읽고-고치고-쓰기를 한 잠금 안에서 한다(Lost Update 방지)."""
    with lock_for(path):
        data = read_json(path, None)
        if data is None:
            data = dict(default or {})
        out = fn(data)
        data = out if out is not None else data
        write_json(path, data)
        return data


def append_jsonl(path: Path, record: dict[str, Any]) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps({"schema": SCHEMA_VERSION, **record}, ensure_ascii=False)
    with lock_for(path):
        with open(path, "a", encoding="utf-8") as f:
            f.write(line + "\n")


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    path = Path(path)
    if not path.exists():
        return []
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return out
