"""코드 생성용 파일 도구 — 다른 레포에 안전하게 접근"""

from pathlib import Path

from crewai.tools import tool

# 탐색 시 무시할 디렉토리
IGNORE_DIRS = {
    ".venv", "venv", "node_modules", ".next", ".git",
    "__pycache__", ".cache", "dist", "build", ".turbo",
}

# 허용하는 프로젝트 루트 (레포들이 모인 상위 폴더)
PROJECT_BASE = Path(__file__).resolve().parent.parent.parent.parent
# 이 레포 루트
ORCH_ROOT = Path(__file__).resolve().parent.parent.parent


def _resolve(path_str: str) -> Path:
    """상대경로 해석. 실행 위치(cwd)에 기대지 않는다.
    이 레포 루트 기준(`CLAUDE.md`, `src/...`, `.`)을 먼저 보고, 없으면 레포 상위 폴더 기준
    (`AI-orchestrator/...`, `AI-Interview-web/...`)으로 본다. 그 사이에 워크스페이스 대상 레포 안에 그 경로가
    있으면 그 레포 기준으로 본다(에이전트가 `apps/web/src`처럼 레포 안 경로만 쓰는 경우). 새 파일은 부모 폴더가 대상 레포에만 있으면 그 레포에, 첫 폴더가 상위 폴더의 레포면 그 레포에 둔다.
    `..`로 시작하면 워크스페이스 설정(`../tarot-saju`)과 같이 늘 이 레포 루트 기준이다. 새 파일도 마찬가지다."""
    p = Path(path_str).expanduser()
    if p.is_absolute():
        return p
    if p.parts and p.parts[0] == "..":
        return ORCH_ROOT / p
    if (ORCH_ROOT / p).exists():
        return ORCH_ROOT / p
    for repo in _workspace_repos():  # 대상 레포 기준(`apps/web/src` 같은 레포 안 경로)
        if (repo / p).exists():
            return repo / p
    if not (ORCH_ROOT / p).parent.exists():  # 새 파일: 부모 폴더가 대상 레포에만 있으면 그 레포
        for repo in _workspace_repos():
            if (repo / p).parent.is_dir():
                return repo / p
    if (PROJECT_BASE / p).exists() or (p.parts and (PROJECT_BASE / p.parts[0]).is_dir()):
        return PROJECT_BASE / p
    return ORCH_ROOT / p


def _workspace_repos() -> list[Path]:
    """현재 워크스페이스 설정의 대상 레포(이 레포 제외). 설정을 못 읽으면 빈 목록."""
    try:
        from src.core.workspace import current
        return [r for r in current().repos.values() if r.resolve() != ORCH_ROOT.resolve()]
    except Exception:
        return []


def _validate_path(path_str: str, write: bool = False) -> Path:
    """경로가 현재 워크스페이스의 허용 범위 안인지 검증한다(docs/renewal.md 5-8).

    심볼릭 링크를 해석해 경로 탈출을 막고, 다른 워크스페이스의 레포, 저장 경로는 겹쳐 있어도 거절한다.
    쓰기는 워크스페이스 정책(`file_write`)이 막을 수 있다. 설정이 없으면 레포 상위 폴더 전체를 허용한다."""
    from src.core.workspace import WorkspaceViolation, current, registry

    p = _resolve(path_str).resolve(strict=False)
    if _secret(p):
        raise ValueError(f"비밀값 파일은 읽거나 쓸 수 없다: {p.name}")
    try:
        return registry().check_path(current(), p, write=write)
    except WorkspaceViolation as e:
        raise ValueError(str(e)) from None


_SECRET_NAMES = {".env", ".netrc", ".npmrc", ".pypirc", "id_rsa", "id_ed25519", "credentials.json"}
_SECRET_SUFFIX = (".pem", ".key", ".p12", ".pfx")


def _secret(p: Path) -> bool:
    """토큰, 키가 들어 있을 수 있는 파일. 에이전트 도구로는 열지 않는다(웹 내용이 유출을 시킬 수 있다).
    `.env.example`처럼 예시 파일은 허용한다."""
    name = p.name
    if name.endswith((".example", ".sample", ".template")):
        return False
    return (name in _SECRET_NAMES or name.startswith(".env") or name.endswith(_SECRET_SUFFIX)
            or ".git" in p.parts or ".ssh" in p.parts)


def _visible(path: Path) -> bool:
    """목록에 보여도 되는가. 다른 워크스페이스 영역은 이름도 보이지 않는다."""
    from src.core.workspace import current, registry

    owners = registry().owners(path)
    return not owners or current().id in owners


@tool("list_directory")
def list_directory(directory: str) -> str:
    """디렉토리의 파일/폴더 목록을 트리 형태로 반환한다. .venv, node_modules 등은 제외."""
    target = _validate_path(directory)
    if not target.is_dir():
        return f"디렉토리 없음: {target}"

    lines = []
    for item in sorted(target.iterdir()):
        if item.name in IGNORE_DIRS or item.name.startswith(".") or not _visible(item):
            continue
        prefix = "[DIR]  " if item.is_dir() else "[FILE] "
        lines.append(f"{prefix}{item.name}")
    return "\n".join(lines) if lines else "(빈 디렉토리)"


@tool("list_directory_recursive")
def list_directory_recursive(directory: str, max_depth: int = 3) -> str:
    """디렉토리를 재귀적으로 탐색하여 트리를 반환한다. max_depth로 깊이 제한."""
    target = _validate_path(directory)
    if not target.is_dir():
        return f"디렉토리 없음: {target}"

    lines = []

    def _walk(path: Path, depth: int, indent: str):
        if depth > max_depth:
            return
        try:
            items = sorted(path.iterdir())
        except PermissionError:
            return
        for item in items:
            if item.name in IGNORE_DIRS or item.name.startswith(".") or not _visible(item):
                continue
            if item.is_dir():
                lines.append(f"{indent}{item.name}/")
                _walk(item, depth + 1, indent + "  ")
            else:
                lines.append(f"{indent}{item.name}")

    _walk(target, 1, "")
    return "\n".join(lines[:500]) if lines else "(빈 디렉토리)"


@tool("read_file")
def read_file(file_path: str) -> str:
    """파일 내용을 읽어 반환한다. 최대 500줄."""
    target = _validate_path(file_path)
    if not target.is_file():
        return f"파일 없음: {target}"
    text = target.read_text(encoding="utf-8", errors="replace")
    lines = text.splitlines()
    if len(lines) > 500:
        return "\n".join(lines[:500]) + f"\n\n... ({len(lines) - 500}줄 생략)"
    return text


@tool("write_file")
def write_file(file_path: str, content: str) -> str:
    """파일에 내용을 쓴다. 디렉토리가 없으면 자동 생성한다."""
    target = _validate_path(file_path, write=True)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    return f"파일 생성 완료: {target} ({len(content)}자)"
