"""대상 판별 (docs/renewal.md 5-1 "대상 판별", 목표 1)

코드 단계를 먼저 돈다: 명시 태그(`#web`, `#work`) → 지시 속 파일 경로, 레포 이름, 등록 노션 페이지 이름
→ 그래도 없으면 로컬 모델(선택). 하나로 정해지면 그대로 쓰고, 아니면 사람에게 묻는다.
워크스페이스는 대상 레포 경로로 코드가 정한다. 모델에게 맡기지 않는다(5-1).

대상이 없을 수도 있다(예: 사업 구상, 일반 질문). 이때 target=None이고 워크스페이스는
명시 태그 → 설정의 워크스페이스가 하나면 그것 → 아니면 사람에게 묻는다.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from src.core.workspace import Registry, registry, workspace_tags

_TAG = re.compile(r"#([A-Za-z][\w.-]*)")
_PATHLIKE = re.compile(r"(?<![\w@/])((?:[\w.-]+/)+[\w.-]+)")
_ABSPATH = re.compile(r"(?<![\w.-])((?:~|/)[\w.@/-]+)")


@dataclass
class Target:
    status: str                         # "ok" | "ask"
    workspace: str | None = None
    repo: str | None = None             # 워크스페이스 설정의 레포 키
    notion_page: str | None = None
    reason: str = ""
    candidates: list[dict[str, Any]] = field(default_factory=list)
    source: str = ""                    # tag | path | name | notion | model | none

    @property
    def label(self) -> str | None:
        return self.repo or (f"notion:{self.notion_page}" if self.notion_page else None)


def _notion_pages(reg: Registry) -> dict[str, str]:
    """노션을 쓰는 워크스페이스의 등록 페이지 이름 → 워크스페이스."""
    out: dict[str, str] = {}
    for w in reg.items.values():
        if not w.notion_enabled:
            continue
        p = Path(w.notion.get("pages") or "config/notion_pages.json")
        p = p if p.is_absolute() else Path(__file__).resolve().parent.parent.parent / p
        try:
            names = json.loads(p.read_text(encoding="utf-8")).keys()
        except Exception:
            continue
        for n in names:
            if len(n) >= 3:
                out.setdefault(n, w.id)
    return out


def _word_hit(name: str, text: str) -> bool:
    """영문 낱말 경계로 찾는다. 한국어 조사가 바로 붙어도 맞는다(예: 'web과')."""
    return re.search(rf"(?<![A-Za-z0-9_-]){re.escape(name)}(?![A-Za-z0-9_-])", text, re.I) is not None


def detect(text: str, llm_call: Callable[[str], str] | None = None, reg: Registry | None = None) -> Target:
    reg = reg or registry()
    text = text or ""
    ws_tags = workspace_tags(text)
    if len(set(ws_tags)) > 1:
        return Target("ask", reason=f"워크스페이스 태그가 둘 이상입니다: {', '.join(sorted(set(ws_tags)))}")
    forced_ws = ws_tags[0] if ws_tags else None

    hits: dict[tuple[str, str], str] = {}  # (워크스페이스, 레포) → 근거

    # 1) 명시 태그
    for tag in _TAG.findall(text):
        for wid, key in reg.find_repo(tag):
            hits[(wid, key)] = "tag"
    # 2) 파일 경로: 절대 경로는 가장 구체적인 레포 루트로, 상대 경로는 어느 레포 아래 실제로 있는지로 본다
    if not hits:
        for raw in _ABSPATH.findall(text):
            p = Path(raw).expanduser().resolve(strict=False)
            owners = [(w.id, k, len(r.parts)) for w in reg.items.values() for k, r in w.repos.items()
                      if p == r or r in p.parents]
            if owners:
                top = max(n for _, _, n in owners)
                for wid, key, n in owners:
                    if n == top:
                        hits[(wid, key)] = "path"
    if not hits:
        for raw in _PATHLIKE.findall(text):
            for w in reg.items.values():
                for key, root in w.repos.items():
                    if (root / raw).exists() or (root.parent / raw).exists() and raw.split("/")[0] == root.name:
                        hits[(w.id, key)] = "path"
    # 3) 레포 이름(설정 키, 폴더 이름)
    if not hits:
        for w in reg.items.values():
            for key, root in w.repos.items():
                if _word_hit(key, text) or _word_hit(root.name, text):
                    hits[(w.id, key)] = "name"

    if forced_ws:
        hits = {k: v for k, v in hits.items() if k[0] == forced_ws}

    multi = len(reg.items) > 1 and not forced_ws

    if len(hits) == 1:
        (wid, key), src = next(iter(hits.items()))
        if multi and src == "name":
            # 워크스페이스가 여럿이면 흔한 낱말(예: 'server') 일치만으로 정하지 않는다 — 회사 지시가 개인으로 새지 않게
            return Target("ask", reason=f"'{key}'라는 낱말만으로는 워크스페이스를 정할 수 없습니다. "
                          f"`#{wid}`처럼 워크스페이스 태그를 붙여 주세요", candidates=[{"workspace": wid, "repo": key,
                                                                                 "source": src}])
        return Target("ok", workspace=wid, repo=key, source=src, reason=f"{src}: {key}")
    if len(hits) > 1:
        cands = [{"workspace": w, "repo": k, "source": s} for (w, k), s in hits.items()]
        return Target("ask", candidates=cands, reason="대상 레포 후보가 둘 이상입니다")

    # 4) 등록 노션 페이지 이름
    pages = {n: w for n, w in _notion_pages(reg).items() if n in text and (not forced_ws or w == forced_ws)}
    if pages:
        longest = max(pages, key=len)  # 'AI-orchestrator'와 그 하위 페이지 이름이 겹치면 긴 쪽
        if multi:
            return Target("ask", reason=f"노션 페이지 이름 '{longest}'만으로는 워크스페이스를 정할 수 없습니다. "
                          f"`#{pages[longest]}` 태그를 붙여 주세요")
        return Target("ok", workspace=pages[longest], notion_page=longest, source="notion",
                      reason=f"노션 페이지: {longest}")

    # 5) 로컬 모델 (선택). 대상이 아닌 지시도 있으므로 '없음'을 정상 답으로 받는다
    candidates = [(w.id, k) for w in reg.items.values() for k in w.repos
                  if not forced_ws or w.id == forced_ws]
    if llm_call and candidates:
        names = sorted({k for _, k in candidates})
        prompt = (
            "지시가 아래 레포 중 하나를 대상으로 하는지 판단한다. 레포 코드나 문서를 다루는 지시만 대상이 있다.\n"
            f"레포: {', '.join(names)}\n지시: {text[:600]}\n"
            'JSON 한 줄로만 답한다: {"repo": "<레포 이름>" 또는 null, "reason": "<한 줄>"}'
        )
        for _ in range(2):  # 스키마 검증 실패 시 1회 재시도(5-8 "모델 출력 검증")
            try:
                raw = llm_call(prompt)
                m = re.search(r"\{.*\}", raw, re.S)
                data = json.loads(m.group(0)) if m else None
                if not isinstance(data, dict) or "repo" not in data:
                    continue
                repo = data["repo"]
                if repo in (None, "", "null"):
                    break
                matched = [(w, k) for w, k in candidates if k == repo]
                if len(matched) == 1 and not multi:
                    return Target("ok", workspace=matched[0][0], repo=repo, source="model",
                                  reason=f"모델: {str(data.get('reason', ''))[:80]}")
                break
            except Exception:
                continue

    # 대상 없음 — 워크스페이스만 정한다
    if forced_ws:
        return Target("ok", workspace=forced_ws, source="none", reason="대상 레포 없음, 워크스페이스 태그")
    if len(reg.items) == 1:
        return Target("ok", workspace=reg.default_id, source="none", reason="대상 레포 없음")
    return Target("ask", reason="대상과 워크스페이스를 정할 수 없습니다. `#워크스페이스`나 레포 이름을 붙여 주세요",
                  candidates=[{"workspace": w} for w in reg.items])
