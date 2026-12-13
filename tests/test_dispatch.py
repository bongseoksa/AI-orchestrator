"""지시 채팅 디스패처 자가검증 — 실행: python tests/test_dispatch.py

LLM 호출 없음(라우터는 스텁). 노션 호출 없음(확인함은 파일만, 사전 검토는 가짜 노션 트리).
Ollama 서버 없이 돈다: 설치 모델 목록을 미리 채워 get_llm()의 서버 점검을 건너뛴다.
"""

import json
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.config import llm as L
from src.gui import dispatch as D
from src.gui import review as R

L._fetch_models = lambda timeout=5: {"gemma4:12b"}  # 서버 조회 없이 Agent를 만든다

# 테스트 전용 워크스페이스: 저장 경로를 임시 폴더로 돌려 실제 output/을 건드리지 않는다
from src.core import workspace as W  # noqa: E402

TEST_STORE = R.PROJECT_ROOT / "output" / "_test_dispatch"
shutil.rmtree(TEST_STORE, ignore_errors=True)
W.set_registry(W.Registry({"default": "personal", "workspaces": {"personal": {
    "roots": [str(R.PROJECT_ROOT.parent)], "repos": {"orchestrator": str(R.PROJECT_ROOT)},
    "notion": {"enabled": True, "pages": "config/notion_pages.json"},
    "storage": str(TEST_STORE / "personal"), "sessions": str(TEST_STORE / "sessions")}}}))

PASS = []


def check(name, fn):
    fn()
    PASS.append(name)
    print(f"  ok  {name}")


# ── 1. 문서 명명 (07 §6) ──

def t_slug():
    assert D.slugify("M1 서비스 LLM 선정") == "M1-서비스-LLM-선정"
    assert "_" not in D.slugify("a_b/c:d"), "구분자 '_'와 경로문자는 제거돼야 한다"
    assert D.slugify("") == "무제"
    assert len(D.slugify("가" * 100)) == 40, "어절 경계가 없으면 그냥 자른다"


def t_trim_at_word_boundary():
    # 노션 페이지 제목이 되므로 어절 중간에서 끊기면 안 된다
    src = "Phase 5 M1 착수 전 서버 레포에 필요한 최소 테스트/배포 준비가 뭔지 짧게 정리해줘"
    t = D.trim(src)
    assert len(t) <= 40 and not t.endswith(("-", " ")), t
    assert src.startswith(t) and src[len(t)] in " -", f"어절 중간 절단: {t!r}"
    # route와 slugify가 같은 절단을 쓴다 — 이중 절단으로 어긋나면 안 된다
    agenda = D.route(f"@qa-engineer {src}", llm_call=None)["agenda"]
    assert D.slugify(agenda) == D.slugify(D.trim(src)), "route/slugify 절단 불일치"


def t_doc_name():
    n = D.doc_name("2026-08-07", "M1 서비스 LLM 선정", "회의록")
    assert n == "2026-08-07_M1-서비스-LLM-선정_회의록", n
    assert n.count("_") == 2, "필드 구분자는 정확히 2개"
    taken = {n}
    n2 = D.doc_name("2026-08-07", "M1 서비스 LLM 선정", "회의록", taken)
    assert n2 == n + "_2", n2
    taken.add(n2)
    assert D.doc_name("2026-08-07", "M1 서비스 LLM 선정", "회의록", taken).endswith("_3")


# ── 2. 라우팅 3단 폴백 (07 §4) ──

def t_mention():
    valid = set(D._catalog())
    assert "fullstack-architect" in valid
    got = D.parse_mentions("@fullstack-architect @qa-engineer @없는놈 봐줘", valid)
    assert got == ["fullstack-architect", "qa-engineer"], got


def t_route_mention_skips_llm():
    def boom(_):
        raise AssertionError("@멘션이 있으면 LLM을 호출하면 안 된다")
    r = D.route("@qa-engineer 테스트 전략 짜줘", llm_call=boom)
    assert r["agents"] == ["qa-engineer"]
    assert "@" not in r["agenda"] and "테스트 전략" in r["agenda"], r["agenda"]


def t_route_llm():
    stub = lambda _: '설명 어쩌고 {"agents":["product-manager","infra-expert"],"agenda":"M1 LLM 선정","ask":null} 끝'
    r = D.route("M1 서비스 LLM 정해줘", llm_call=stub)
    assert r["agents"] == ["product-manager", "infra-expert"], r
    assert r["ask"] is None


def t_route_filters():
    # 서기는 자동 참석이므로 제외, 없는 id도 제외
    stub = lambda _: json.dumps({"agents": ["doc-secretary", "없는놈", "qa-engineer"], "agenda": "x"})
    assert D.route("...", llm_call=stub)["agents"] == ["qa-engineer"]


def t_route_fallback_asks():
    for stub in (lambda _: "JSON 아님",
                 lambda _: json.dumps({"agents": [], "ask": "누구에게 시킬까요?"})):
        r = D.route("음", llm_call=stub)
        assert r["agents"] == [] and r["ask"], r
    # 라우터 예외도 실행 대신 되묻기로 떨어져야 한다
    def boom(_):
        raise RuntimeError("ollama down")
    assert D.route("음", llm_call=boom)["ask"]


def t_route_notion_docs():
    # 노션 문서 작업은 LLM 없이 서기 관문(DocumentationCrew)으로 간다
    def boom(_):
        raise AssertionError("노션 문서 작업은 LLM 라우터를 거치면 안 된다")
    for text in ("현재 레포 코드레벨 확인해서 노션 문서 최신화 해줘.\n규칙문서 반드시 꼼꼼히 확인해서 준수해야돼.",
                 "Notion 페이지 반영해줘", "@docs 오케스트레이터 문서 점검"):
        r = D.route(text, llm_call=boom)
        assert r.get("notion_docs") is True and r["agents"] == [D.SECRETARY_ID], (text, r)
        assert "@" not in r["agenda"] and "\n" not in r["agenda"]
    # 다른 @멘션이 있으면 멘션을 따른다. 노션 낱말만 있고 갱신 지시가 없으면 라우터로 간다
    assert not D.route("@qa-engineer 노션 체크리스트 수정안 검토", llm_call=boom).get("notion_docs")
    stub = lambda _: json.dumps({"agents": ["product-manager"], "agenda": "노션 구조 질문"})
    assert not D.route("노션 구조가 뭐야?", llm_call=stub).get("notion_docs")



def t_route_llm_never_picks_writer():
    # 쓰기 권한 에이전트는 @멘션으로만 — 라우터가 골라도 빠진다
    stub = lambda _: json.dumps({"agents": ["codegen-developer", "fullstack-architect"], "agenda": "x"})
    assert D.route("구조 설명해줘", llm_call=stub)["agents"] == ["fullstack-architect"]
    assert D.route("@codegen-developer 스크립트 생성", llm_call=None)["agents"] == ["codegen-developer"]


DESIGN_ORDER = ["frontend-senior","product-manager", "project-manager", "backend-senior", "qa-engineer"]


def t_route_design_mention():
    def boom(_):
        raise AssertionError("@design이 있으면 LLM을 호출하면 안 된다")
    r = D.route("@design 사무실 GUI 레이아웃 개편", llm_call=boom)
    assert r["design"] is True and r["agents"] == DESIGN_ORDER, r
    assert "@" not in r["agenda"] and "레이아웃" in r["agenda"], r["agenda"]


def t_route_llm_design():
    # 라우터가 design 판정을 내리면 agents 응답과 상관없이 고정 패널이 된다(4명 제한도 없다)
    stub = lambda _: json.dumps({"agents": ["infra-expert"], "agenda": "확인함 화면 개선", "design": True})
    r = D.route("확인함 화면 좀 고쳐줘", llm_call=stub)
    assert r["design"] is True and r["agents"] == DESIGN_ORDER, r
    stub = lambda _: json.dumps({"agents": ["infra-expert"], "agenda": "배포", "design": False})
    assert D.route("배포 전략", llm_call=stub)["design"] is False


def t_design_meeting_panel():
    crew, is_meeting = D.build_crew(["infra-expert"], "GUI 레이아웃 개편", design=True)
    assert is_meeting is True
    cat = D._catalog()
    assert [a.role for a in crew.agents[:5]] == [cat[i]["role"] for i in DESIGN_ORDER], "패널 순서 고정"
    assert "서기" in crew.agents[-1].role and len(crew.agents) == 6
    for aid, task in zip(DESIGN_ORDER, crew.tasks[:5]):
        assert D.DESIGN_PANEL[aid] in task.description, f"{aid}에게 맡은 관점이 전달돼야 한다"
    sec = crew.tasks[-1]
    assert len(sec.context) == 5 and "관점별 요약" in sec.expected_output


def t_plain_meeting_has_no_design_focus():
    crew, _ = D.build_crew(["frontend-senior", "qa-engineer"], "테스트")
    assert all("맡은 관점" not in t.description for t in crew.tasks)
    assert "관점별 요약" not in crew.tasks[-1].expected_output


# ── 2-1. 라운드 회의 (07 §5-3) — 발언·쟁점 추출은 스텁 ──

import re as _re
import threading as _th
import time as _time


class _Rec:
    """발언 스텁. 호출을 (라운드, agent_id, 설명)으로 기록하고 '<id>-R<n>' 형태로 답한다."""
    def __init__(self, fail=(), on_call=None, delay=None):
        self.calls, self.fail, self.on_call, self.delay = [], set(fail), on_call, delay
        self.lock = _th.Lock()

    def __call__(self, aid, desc, expected):
        m = _re.search(r"\[(\d)라운드 ·", desc)
        r = 0 if aid == "doc-secretary" else int(m.group(1))  # 0 = 서기 최종 정리
        with self.lock:
            self.calls.append((r, aid, desc))
        if self.on_call:
            self.on_call(r, aid)
        if self.delay:
            _time.sleep(self.delay(aid))
        if aid in self.fail and r == 1:
            raise RuntimeError("ollama timeout")
        return f"## 정리\n결정 완료" if r == 0 else f"{aid}-R{r} 발언"

    def round(self, r):
        return [a for rr, a, _ in self.calls if rr == r]


def _issues_seq(*answers):
    it = iter(answers)
    return lambda _prompt: next(it)


def t_route_interject_mention():
    def boom(_):
        raise AssertionError("@meeting은 LLM을 호출하면 안 된다")
    r = D.route("@meeting 모바일 화면을 먼저 봐 주세요", llm_call=boom)
    assert r["interject"] == "모바일 화면을 먼저 봐 주세요" and r["agents"] == [], r


def t_interject_without_meeting_asks():
    d = D.dispatch("@meeting 의견")
    assert d.get("ask") and "진행 중인 회의가 없습니다" in d["ask"], d


def t_round_meeting_flow():
    rec = _Rec()
    ext = _issues_seq(
        json.dumps({"agreed": ["매직 링크"], "issues": [
            {"topic": "세션 만료", "agents": ["qa-engineer", "backend-senior"]}]}),
        json.dumps({"agreed": [], "issues": [{"topic": "세션 만료", "agents": ["qa-engineer", "없는놈"]}]}),
    )
    m = D.run_meeting("t1", [], "로그인 화면", "지시", design=True, speak=rec, extract=ext)
    assert rec.round(1) == DESIGN_ORDER and rec.round(2) == DESIGN_ORDER, "R1·R2는 패널 전원, 순서 고정"
    assert rec.round(3) == ["qa-engineer"], "R3는 남은 쟁점 관련자만(없는 id는 버린다)"
    assert rec.round(0) == ["doc-secretary"], "서기 최종 정리 1회"
    r1 = [d for r, _, d in rec.calls if r == 1]
    assert all("-R1 발언" not in d for d in r1), "R1은 남의 발언을 보면 안 된다(독립 발언)"
    assert all(D.DESIGN_PANEL[a] in d for (r, a, d) in rec.calls if r in (1, 2, 3)), "관점이 매 라운드 전달된다"
    r2 = [d for r, _, d in rec.calls if r == 2]
    assert all("frontend-senior-R1 발언" in d and "세션 만료" in d for d in r2), "R2는 R1 발언과 쟁점을 본다"
    assert [lg.round for lg in m["rounds"]] == [1, 2, 3] and m["decisions"].startswith("## 정리")


def t_round_meeting_stops_without_issues():
    rec = _Rec()
    m = D.run_meeting("t2", ["product-manager", "qa-engineer"], "x",
                      speak=rec, extract=_issues_seq('{"agreed":["a"],"issues":[]}', '{"agreed":["a"],"issues":[]}'))
    assert rec.round(3) == [] and len(m["rounds"]) == 2, "쟁점이 없으면 R3를 열지 않는다"


def t_round_meeting_bad_json_ends():
    rec = _Rec()
    m = D.run_meeting("t3", ["product-manager", "qa-engineer"], "x",
                      speak=rec, extract=lambda _p: "JSON 아님")
    assert len(m["rounds"]) == 2 and rec.round(0) == ["doc-secretary"], "파싱 실패는 쟁점 없음 → 정리로 끝난다"
    def boom(_p):
        raise RuntimeError("ollama down")
    m = D.run_meeting("t3b", ["product-manager", "qa-engineer"], "x", speak=_Rec(), extract=boom)
    assert len(m["rounds"]) == 2, "추출 예외도 회의를 멈추지 않는다"


def t_round_meeting_interjection_next_round():
    def on_call(r, aid):
        if r == 1 and aid == "product-manager":
            assert D.interject("모바일 우선") == "t4"
    rec = _Rec(on_call=on_call)
    m = D.run_meeting("t4", ["product-manager", "qa-engineer"], "x", speak=rec,
                      extract=lambda _p: '{"issues":[]}')
    r2 = [d for r, _, d in rec.calls if r == 2]
    assert all("모바일 우선" in d for d in r2), "회의 중 의견은 다음 라운드 맥락에 들어간다"
    assert m["rounds"][1].notes == ["모바일 우선"]
    assert D.interject("늦은 의견") is None, "회의가 끝나면 의견을 받지 않는다"


def t_round_meeting_parallel_keeps_order():
    ids = ["frontend-senior", "product-manager", "project-manager", "backend-senior"]
    rec = _Rec(delay=lambda aid: {"frontend-senior": 0.15, "backend-senior": 0.0}.get(aid, 0.05))
    m = D.run_meeting("t5", ids, "x", speak=rec, parallel=4, extract=lambda _p: '{"issues":[]}')
    assert [u.agent_id for u in m["utterances"] if u.round == 1] == ids, "병렬이어도 발언 순서는 참석자 순서"


class _Clock:
    """가짜 시계. 발언 스텁이 부를 때마다 정한 만큼 시간이 흐른다."""
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


_ISSUE = '{"agreed":["a"],"issues":[{"topic":"t","agents":["qa-engineer"]}]}'


def t_round_meeting_time_limit():
    # 라운드 중 시간이 다 흐르면 다음 라운드를 열지 않고 정리로 넘어간다(정리 시간 확보)
    clk = _Clock()
    rec = _Rec(on_call=lambda r, aid: setattr(clk, "t", clk.t + (400 if r else 0)))
    m = D.run_meeting("t6", ["product-manager", "qa-engineer"], "x", speak=rec,
                      extract=lambda _p: _ISSUE, time_limit=1200, clock=clk)
    assert len(m["rounds"]) == 1 and rec.round(0) == ["doc-secretary"], "시간 상한이면 바로 최종 정리"
    assert "시간 상한" in m["stop_reason"]
    assert "위임 보고서" in m["decisions"] and "t" in m["decisions"], "쟁점이 남으면 위임 보고서를 붙인다"


def t_round_meeting_time_cap_is_fixed_20min():
    # 환경변수나 인자로 20분을 넘길 수 없다
    assert D.TIME_LIMIT_SEC <= 20 * 60 and D.MAX_ROUNDS <= 5
    clk = _Clock()
    rec = _Rec(on_call=lambda r, aid: setattr(clk, "t", clk.t + (300 if r else 0)))
    m = D.run_meeting("t6b", ["product-manager", "qa-engineer"], "x", speak=rec,
                      extract=lambda _p: _ISSUE, time_limit=10 ** 6, clock=clk)
    assert m["elapsed_sec"] <= 20 * 60, f"20분 안에 끝나야 한다: {m['elapsed_sec']}"
    assert len(m["rounds"]) == 1


def t_round_meeting_five_rounds_cap():
    rec = _Rec()
    m = D.run_meeting("t6c", ["product-manager", "qa-engineer"], "x", speak=rec, extract=lambda _p: _ISSUE,
                      max_rounds=5)
    assert len(m["rounds"]) == 5, "쟁점이 끝까지 남으면 5라운드에서 멈춘다"
    assert "라운드 상한" in m["stop_reason"] and "위임 보고서" in m["decisions"]
    assert m["rounds"][3].kind == "쟁점 좁히기" and m["rounds"][4].kind == "최종 입장"


def t_round_meeting_speaker_timeout():
    # 발언마다 남은 시간 안의 타임아웃. 못 끝낸 발언은 '시간 초과로 발언 없음'으로 남고 회의는 이어 간다
    rec = _Rec(delay=lambda aid: 6.0 if aid == "qa-engineer" else 0.0)
    m = D.run_meeting("t6d", ["product-manager", "qa-engineer"], "x", speak=rec,
                      extract=lambda _p: '{"issues":[]}', time_limit=4)
    r1 = {u.agent_id: u for u in m["utterances"] if u.round == 1}
    assert r1["product-manager"].text and not r1["qa-engineer"].text
    assert r1["qa-engineer"].error.startswith(D.TIMEOUT_TEXT)


def t_round_meeting_secretary_timeout_minimal_report():
    rec = _Rec(delay=lambda aid: 6.0 if aid == "doc-secretary" else 0.0)
    m = D.run_meeting("t6e", ["product-manager", "qa-engineer"], "x", speak=rec,
                      extract=lambda _p: '{"issues":[]}', time_limit=3)
    assert m["decisions"].startswith("## 위임 보고서"), "서기 정리가 안 끝나면 코드가 최소 위임 보고서를 만든다"


def t_round_meeting_failed_speaker_continues():
    rec = _Rec(fail={"qa-engineer"})
    m = D.run_meeting("t7", ["product-manager", "qa-engineer"], "x", speak=rec,
                      extract=lambda _p: '{"issues":[]}')
    r1 = [u for u in m["utterances"] if u.round == 1]
    assert r1[1].error and not r1[1].text and r1[0].text, "실패한 발언만 비고 회의는 이어 간다"
    md = D.build_round_transcript("x", m)
    assert "발언 실패" in md and "## 1라운드 · 독립 발언" in md and "## 서기 정리" in md


def t_round_meeting_needs_two():
    try:
        D.run_meeting("t8", ["qa-engineer"], "x", speak=_Rec(), extract=lambda _p: "{}")
    except ValueError:
        return
    raise AssertionError("1명은 회의가 아니다")


# ── 3. Crew 조립 — 참석자 수가 곧 모드 (07 §5) ──

def t_solo_is_not_meeting():
    crew, is_meeting = D.build_crew(["qa-engineer"], "테스트 전략")
    assert is_meeting is False
    assert len(crew.agents) == 1 and len(crew.tasks) == 1
    roles = " ".join(a.role for a in crew.agents)
    assert "서기" not in roles, "1명이면 서기 Task를 붙이지 않는다"


def t_meeting_appends_secretary():
    ids = ["product-manager", "fullstack-architect", "infra-expert"]
    crew, is_meeting = D.build_crew(ids, "M1 서비스 LLM 선정")
    assert is_meeting is True
    assert len(crew.agents) == 4 and len(crew.tasks) == 4, (len(crew.agents), len(crew.tasks))
    cat = D._catalog()
    assert [a.role for a in crew.agents[:3]] == [cat[i]["role"] for i in ids], "참석자 순서 유지"
    assert "서기" in crew.agents[-1].role
    assert len(crew.tasks[-1].context) == 3, "서기 Task는 앞 발언 전부를 context로 받는다"


def t_codegen_can_write():
    crew, is_meeting = D.build_crew(["codegen-developer"], "server 레포에 헬스체크 테스트 추가")
    assert is_meeting is False
    tools = {t.name for t in crew.agents[0].tools}
    assert "write_file" in tools, f"코드젠은 쓰기 권한이 있어야 한다: {tools}"
    desc = crew.tasks[0].description
    assert "write_file을 호출하라" in desc, "의견 태스크가 아니라 실행 태스크를 받아야 한다"
    from src.core.workspace import current
    assert all(str(p) in desc for p in current().repos.values()), "대상 레포 경로(워크스페이스 설정)를 알려줘야 한다"


def t_instruction_reaches_task():
    """회귀: agenda가 40자로 잘려 지시 원문이 사라지면 에이전트가 일을 못 한다."""
    full = ("AI-Interview-server 레포의 app/api/v1/endpoints/ 아래에 GET /v1/ping 을 "
            "반환하는 최소 엔드포인트 파일 ping.py 를 기존 health.py 스타일에 맞춰 만들어줘")
    agenda = D.trim(full)
    assert len(agenda) <= 40 and "ping.py" not in agenda, "전제: agenda만으론 지시가 소실된다"

    for aid in ("codegen-developer", "qa-engineer"):
        desc = D.build_crew([aid], agenda, full)[0].tasks[0].description
        assert full in desc, f"{aid}: 지시 원문이 태스크에 통째로 들어가야 한다"
        assert agenda in desc, f"{aid}: 안건 제목도 함께 보여야 한다"


def t_others_are_read_only():
    for aid in ("qa-engineer", "product-manager", "doc-secretary"):
        crew, _ = D.build_crew([aid], "x")
        tools = {t.name for t in crew.agents[0].tools}
        assert "write_file" not in tools, f"{aid}에 쓰기 권한이 새면 안 된다: {tools}"
        assert "read_file" in tools


def t_writer_in_meeting_keeps_role():
    # 회의에 섞여도 코드젠은 실행 태스크, 나머지는 의견 태스크
    crew, is_meeting = D.build_crew(["fullstack-architect", "codegen-developer"], "M1 스캐폴딩")
    assert is_meeting is True
    assert "먼저 발언한다" in crew.tasks[0].description, "논의 태스크"
    assert "write_file을 호출하라" in crew.tasks[1].description, "실행 태스크"


def t_bad_ids():
    try:
        D.build_crew(["없는놈"], "x")
    except ValueError:
        return
    raise AssertionError("유효 에이전트 0명이면 ValueError")


# ── 4. 회의록 조립 — LLM 없이 원문 무절단 (D8) ──

class _Out:
    def __init__(self, raw):
        self.raw = raw
        self.agent = None


def _result(*raws):
    return type("R", (), {"tasks_output": [_Out(r) for r in raws]})()


def t_transcript():
    long_text = "가" * 3000
    md = D.build_transcript("M1 선정", ["product-manager", "infra-expert"],
                            _result(long_text, "두번째"))
    assert "# M1 선정" in md and "## 발언 전문" in md
    assert long_text in md, "저장은 무절단 (D8)"
    assert "프로덕트 매니저" in md and "인프라" in md


def t_transcript_speaker_not_buried():
    """회귀: 발언 본문의 ### 가 '### 화자'와 같은 레벨이라 화자 구분이 묻혔다."""
    body = "### 1. 근거\n내용\n#### 세부\n## 상위\n# 최상위"
    md = D.build_transcript("안건", ["product-manager", "infra-expert"], _result(body, body))
    speakers = [l for l in md.splitlines() if l.startswith("### ")]
    assert len(speakers) == 2, f"화자 헤딩은 정확히 2개여야 한다: {speakers}"
    assert "프로덕트 매니저" in speakers[0] and "인프라" in speakers[1]
    assert "#### 1. 근거" in md and "#### 최상위" in md, "본문 제목은 h4 이하로 내려간다"
    assert "내용" in md, "본문 텍스트는 그대로"


def t_relay_forbids_echo():
    """회귀: 지시가 모두 같으면 뒤 발언자가 앞 발언을 복제한다."""
    crew, _ = D.build_crew(["product-manager", "external-advisor"], "안건", "지시 원문")
    first, second = crew.tasks[0].description, crew.tasks[1].description
    assert "먼저 발언한다" in first and "다시 쓰지 마라" not in first
    assert "이미 나온 논거를 다시 쓰지 마라" in second
    assert "프로덕트 매니저" in first and "외부인사" in second, "각자 자기 역할로 발언해야 한다"


def t_all_agent_yaml_parses():
    """회귀: external-advisor.yaml이 깨져 페르소나 없는 빈 에이전트가 회의에 들어갔다."""
    broken = [a["agent_id"] for a in D.load_roster() if a.get("_broken")]
    assert not broken, f"YAML 파싱 실패로 페르소나가 없는 에이전트: {broken}"
    for a in D.load_roster():
        assert a.get("goal"), f"{a['agent_id']}: goal 없음"
        assert a.get("backstory"), f"{a['agent_id']}: backstory 없음"


# ── 5. 확인함 왕복 (07 §7) ──

def t_review_roundtrip():
    tmp = W.current().storage / "_review"
    doc_dir = R.PROJECT_ROOT / "output" / "_meetings_test"
    try:
        shutil.rmtree(tmp, ignore_errors=True)
        shutil.rmtree(doc_dir, ignore_errors=True)
        doc_dir.mkdir(parents=True)
        f = doc_dir / "2026-08-07_테스트_회의록.md"
        f.write_text("본문", encoding="utf-8")

        assert R.pending() == []
        R.enqueue("run1", "테스트", "2026-08-07",
                  [{"kind": "회의록", "title": f.stem, "path": str(f)}])
        assert len(R.pending()) == 1
        assert R.preview("run1")["docs"][0]["content"] == "본문"
        assert R.preview("없는run")["error"]

        assert R.reject("run1")["ok"] is True
        assert R.pending() == [] and not f.exists(), "반려는 초안 md도 지운다"

        # 승인: 대기 항목을 approved/로 옮기고 초안은 남기며, 회의록은 `에이전트 회의록` 하위 페이지,
        # 결정사항은 `의사결정 기록` 끝에 쓴다
        f.write_text("본문", encoding="utf-8")
        g = doc_dir / "2026-08-07_테스트_결정사항.md"
        g.write_text("결정", encoding="utf-8")
        docs = [{"kind": "회의록", "title": f.stem, "path": str(f)},
                {"kind": "결정사항", "title": g.stem, "path": str(g)}]
        R.enqueue("run2", "테스트 안건\n둘째 줄", "2026-08-07", docs)
        import src.tools.notion_tools as NT
        calls = []

        class Fake:
            def __init__(self, name, out):
                self.name, self.out = name, out
            def run(self, **kw):
                calls.append((self.name, kw))
                return self.out

        orig_nt = NT.create_notion_child_page, NT.append_to_notion_page
        NT.create_notion_child_page = Fake("child", "자식 페이지 생성 완료: x")
        NT.append_to_notion_page = Fake("append", "Notion 페이지에 1개 블록 추가 완료")
        try:
            r = R.approve("run2")
            assert r["ok"] is True and r["notion_ok"] is True, r
            assert calls[0] == ("child", {"parent_page": "에이전트 회의록", "title": "2026-08-07 테스트 안건",
                                          "markdown_content": "본문"}), calls
            assert calls[1] == ("append", {"page": "의사결정 기록", "markdown_content": "결정"}), calls
            assert R.pending() == [] and f.exists() and (tmp / "approved" / "run2.json").exists()

            # 노션 실패: 승인은 유지하고 notion_ok=False, republish로 다시 쓴다
            calls.clear()
            NT.append_to_notion_page = Fake("append", "블록 0~1 전송 중 오류: 404")
            R.enqueue("run3", "실패", "2026-08-07", docs)
            r = R.approve("run3")
            assert r["ok"] is True and r["notion_ok"] is False and "error" in r["results"][1], r
            NT.append_to_notion_page = Fake("append", "Notion 페이지에 1개 블록 추가 완료")
            assert R.republish("run3")["ok"] is True
            assert R.republish("없는run")["error"]

            # 로컬 전용 회의(회사 자료 등)는 노션에 쓰지 않는다
            calls.clear()
            R.enqueue("run4", "회사 자료", "2026-08-07", docs, local_only=True)
            r = R.approve("run4")
            assert r["ok"] is True and calls == [] and "로컬 전용" in r["results"][0]["result"], r
        finally:
            NT.create_notion_child_page, NT.append_to_notion_page = orig_nt
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
        shutil.rmtree(doc_dir, ignore_errors=True)


def t_notion_inline_code():
    # 노션 쓰기의 인라인 변환: 경로는 인라인 코드, **굵게**는 굵게 (자동 링크 방지, CLAUDE.md "문체와 형식")
    from src.tools.notion_tools import _parse_inline_simple as f
    parts = f("확인함 `src/gui/review.py`의 **승인**")
    assert [p["text"]["content"] for p in parts] == ["확인함 ", "src/gui/review.py", "의 ", "승인"], parts
    assert parts[1]["annotations"] == {"code": True} and parts[3]["annotations"] == {"bold": True}
    assert f("그냥 글") == [{"type": "text", "text": {"content": "그냥 글"}}]


def t_local_only_marker():
    assert D.is_local_only("@qa-engineer 회의 #로컬")
    assert D.is_local_only("#local plan")
    assert D.is_local_only("회사 QA 자료라 결과를 노션에 올리지 않는다.")
    assert not D.is_local_only("노션 회의록에 남겨 줘")
    assert not D.is_local_only("@qa-engineer @pm 엣지케이스 계획")


def t_notion_docs_pipeline():
    # 사실 시트는 코드에서 만든다(LLM 없음). 섹션별로 서기에게 묻고 편집안 형식으로 모은다
    from src.gui import notion_docs as N
    facts = N.repo_facts("2026-12-06")
    assert "gemma4:12b" in facts and "setup.sh" in facts and "2026-12-06" in facts
    page = "# AI-orchestrator\n소개\n## 프로젝트 개요\n| LLM | gemma4:26b(Tier 1) |\n## 온보딩\n내용"
    asked = []
    def speak(prompt):
        asked.append(prompt)
        return "### 변경 1: CELL — 모델\n- 현재 내용: gemma4:26b(Tier 1)\n- 바꿀 내용: gemma4:12b" if "프로젝트 개요" in prompt else "변경 없음 — 맞음"
    orig = (N.DRAFT_PATH, N.FACTS_PATH)
    tmp = N.ROOT / "output" / "_notion_docs_test"
    N.DRAFT_PATH, N.FACTS_PATH = tmp / "draft.md", tmp / "facts.md"
    try:
        msg = N.run("x", speak=speak, read_page=lambda _p: page)
        draft = N.DRAFT_PATH.read_text(encoding="utf-8")
    finally:
        N.DRAFT_PATH, N.FACTS_PATH = orig
        shutil.rmtree(tmp, ignore_errors=True)
    assert len(asked) == 3, "머리말, 프로젝트 개요, 온보딩 섹션마다 한 번"
    assert all("레포 사실 시트" in p and "노션 작성 원칙 요약" in p for p in asked)
    assert "변경 1건" in msg
    for head in ("## 바꾸지 않기로 한 항목", "## 사용자 결정 필요", "## 노션 밖 메모", "기준: "):
        assert head in draft, head
    try:
        N.run("x", speak=speak, read_page=lambda _p: "Notion API 404: ...")
    except RuntimeError as e:
        assert "읽지 못했습니다" in str(e)
    else:
        raise AssertionError("노션을 못 읽으면 멈춰야 한다")


# ── 6. 환경 점검 문구와 노션 오류 훅 (사용자가 알아야 대응할 수 있다) ──

def t_health_problems():
    from src.gui.health import problems
    h = {"ollama": {"ok": False, "error": "서버 없음"},
         "notion": {"ok": False, "token": True, "pages": [
             {"names": ["AI-orchestrator"], "ok": False, "error": "연동에 공유되지 않음(404)"},
             {"names": ["기획서"], "ok": True, "error": None}]}}
    msgs = problems(h)
    assert any("로컬 LLM" in m for m in msgs), msgs
    assert any("AI-orchestrator" in m and "연결" in m for m in msgs), msgs
    assert not any("기획서" in m for m in msgs)
    assert problems({"ollama": {"ok": True}, "notion": {"ok": True, "pages": []}}) == []


def t_notion_error_hook():
    import src.tools.notion_tools as NT
    got = []
    NT.ERROR_HOOKS.append(got.append)
    orig = NT._get_token
    NT._get_token = lambda: ""
    try:
        assert "error" in NT._api_request("GET", "/pages/x")
        assert "error" in NT._api_request("GET", "/pages/x", quiet=True)
    finally:
        NT._get_token = orig
        NT.ERROR_HOOKS.remove(got.append)
    assert len(got) == 1 and "NOTION_TOKEN" in got[0], got


# ── 7. 작업 전 노션 사전 검토 (src/gui/notion_context.py) — 노션 API는 가짜 트리로 대신한다 ──

def _fake_notion():
    """개인 영역(Projects 아래)과 회사 영역에 같은 주제 페이지가 있는 가짜 워크스페이스."""
    def page(pid, title, parent):
        return {"object": "page", "id": pid,
                "parent": {"type": "page_id", "page_id": parent} if parent else {"type": "workspace"},
                "properties": {"title": {"type": "title", "title": [{"plain_text": title}]}}}
    pages = {
        "p3": page("p3", "3. 개인 이력", None), "pp": page("pp", "Projects", "p3"),
        "ao": page("ao", "AI-orchestrator", "pp"), "base": page("base", "에이전트 작업 기록", "ao"),
        "mt": page("mt", "에이전트 회의록", "base"), "dc": page("dc", "의사결정 기록", "base"),
        "c2": page("c2", "2. 회사 이력", None), "cq": page("cq", "QA 엣지케이스 사내 회의", "c2"),
    }
    para = lambda t: {"type": "paragraph", "paragraph": {"rich_text": [{"plain_text": t}]}}  # noqa: E731
    sub = lambda i, t: {"type": "child_page", "id": i, "child_page": {"title": t}}  # noqa: E731
    children = {
        "base": [para("오케스트레이터 작업 기록 묶음"), sub("mt", "에이전트 회의록"), sub("dc", "의사결정 기록")],
        "mt": [para("2026-12-01 QA 엣지케이스 회의: 엣지케이스는 시트 열 기준으로 나눈다로 결정")],
        "dc": [para("2026-11-20 서비스 LLM 미정")],
        "cq": [para("사내 QA 엣지케이스 기준")],
    }
    calls = []

    def api(method, path, body=None, quiet=False):
        calls.append((method, path))
        if method == "POST" and path == "/search":
            return {"results": [pages["cq"], pages["mt"]]}
        if path.startswith("/pages/"):
            pid = path.split("/")[2]
            return pages.get(pid, {"error": "Notion API 404"})
        if path.startswith("/blocks/"):
            return {"results": children.get(path.split("/")[2], []), "has_more": False}
        return {"error": "unexpected"}
    return api, calls


def _with_fake_notion(fn):
    import src.tools.notion_tools as NT
    from src.gui import notion_context as NC
    api, calls = _fake_notion()
    saved = (NT._api_request, NT._get_token, dict(NT.PAGE_ID_MAP))
    NT._api_request, NT._get_token = api, (lambda: "fake")
    NT.PAGE_ID_MAP.clear()
    NT.PAGE_ID_MAP.update({"AI-orchestrator": "ao", "에이전트 작업 기록": "base", "에이전트 회의록": "mt"})
    NC.reset_session()
    try:
        fn(NC, calls)
    finally:
        NT._api_request, NT._get_token = saved[0], saved[1]
        NT.PAGE_ID_MAP.clear()
        NT.PAGE_ID_MAP.update(saved[2])
        NC.reset_session()


def t_prereview_keywords():
    from src.gui.notion_context import keywords
    assert keywords("시트 기반 QA 엣지케이스를 추출해줘") == ["시트", "기반", "QA", "엣지케이스", "추출"]
    ks = keywords("노션의 마일스톤을 검토해줘")
    assert "마일스톤" in ks and "검토" not in ks and "노션의" not in ks, ks


def t_prereview_finds_topic_and_location():
    def run(NC, calls):
        rv = NC.review("QA 엣지케이스 추출")
        assert rv.error is None, rv.error
        assert rv.base_location == "3. 개인 이력 > Projects > AI-orchestrator > 에이전트 작업 기록"
        titles = [h.title for h in rv.hits]
        assert titles == ["에이전트 회의록"], titles               # 범위 밖(회사 영역) 페이지는 빠진다
        assert rv.hits[0].location.endswith("에이전트 작업 기록")
        ctx = rv.context()
        assert "시트 열 기준" in ctx and "사내" not in ctx, ctx
        # 같은 주제는 세션 안에서 다시 찾지 않는다
        n = len(calls)
        again = NC.review("QA 엣지케이스 추출 보완")
        assert again.cached and len(calls) == n
        # 다른 주제는 다시 찾는다
        NC.review("서비스 LLM 선정")
        assert len(calls) > n
    _with_fake_notion(run)


def t_prereview_never_raises():
    from src.gui import notion_context as NC
    import src.tools.notion_tools as NT
    orig = NT._get_token
    NT._get_token = lambda: ""
    NC.reset_session()
    try:
        rv = NC.review("아무 주제")
        assert rv.error and rv.context() == "" and "하지 못했습니다" in rv.summary()
    finally:
        NT._get_token = orig


def t_prereview_reaches_prompts_and_transcript():
    ctx = "[노션 사전 검토 — 작업 전에 확인한 기존 노션 자료]\n## 에이전트 회의록\n기존 결정 X"
    p = D._round_prompt(1, "QA", "안건", "지시", "", [], [], [], ctx)
    assert "기존 결정 X" in p
    assert "기존 결정 X" in D._final_prompt("안건", False, [], [], ctx)
    crew, _ = D.build_crew(["qa-engineer"], "안건", "지시", context=ctx)
    assert "기존 결정 X" in crew.tasks[0].description

    from src.gui.notion_context import Hit, Review
    m = D.run_meeting("t_ctx", ["qa-engineer", "product-manager"], "안건", "지시", context=ctx,
                      speak=lambda aid, desc, exp: ("기존 결정 X 확인" if "기존 결정 X" in desc else "맥락 없음"),
                      extract=lambda prompt: '{"agreed": [], "issues": []}', max_rounds=1)
    assert all(u.text == "기존 결정 X 확인" for u in m["utterances"]), m["utterances"]
    m["notion_review"] = Review(["안건"], "A > B", [Hit("에이전트 회의록", "A > B", 3, "x")])
    tr = D.build_round_transcript("안건", m)
    assert "## 참고한 노션 자료 (사전 검토)" in tr and "에이전트 회의록 (A > B)" in tr


def t_solo_task_asks_for_deliverable():
    crew, is_meeting = D.build_crew(["data-engineer"], "이벤트 설계", "이벤트 목록 표를 내라")
    assert is_meeting is False
    desc, exp = crew.tasks[0].description, crew.tasks[0].expected_output
    assert "산출물" in desc and "입장을 세우라" not in desc, "단독 작업은 의견이 아니라 산출물을 내야 한다"
    assert "계획이나 입장 표명만으로는 안 된다" in exp
    from src.core.workspace import current
    assert all(str(p) in desc for p in current().repos.values()), "단독 작업에도 레포 경로를 알려줘야 한다"
    crew2, _ = D.build_crew(["data-engineer", "product-manager"], "안건", "지시")
    assert "산출물 자체" not in crew2.tasks[0].expected_output, "회의 발언 태스크는 그대로다"


def t_relative_path_resolves_into_workspace_repo():
    import tempfile
    from pathlib import Path
    from src.core import workspace as W
    from src.tools import file_tools as FT
    tmp = Path(tempfile.mkdtemp())
    (tmp / "apps" / "web").mkdir(parents=True)
    reg = W.Registry({"default": "personal", "workspaces": {"personal": {
        "roots": [str(tmp), str(FT.ORCH_ROOT)], "repos": {"app": str(tmp), "orchestrator": str(FT.ORCH_ROOT)},
        "notion": {"enabled": False}, "storage": str(tmp / "store")}}})
    prev = W.registry()
    W.set_registry(reg)
    try:
        assert FT._resolve("apps/web").resolve() == (tmp / "apps" / "web").resolve()
        assert FT._resolve("src/gui") == FT.ORCH_ROOT / "src" / "gui", "이 레포에 있는 경로는 이 레포 기준"
        # 새 파일: 부모 폴더가 대상 레포에만 있으면 그 레포에 만든다(2026-12-14 write_file이 이 레포에 잘못 쓴 일)
        assert FT._resolve("apps/web/New.ts").resolve() == (tmp / "apps" / "web" / "New.ts").resolve()
        assert FT._resolve("src/gui/new_mod.py") == FT.ORCH_ROOT / "src" / "gui" / "new_mod.py"
    finally:
        W.set_registry(prev)
        shutil.rmtree(tmp, ignore_errors=True)


def t_named_files_prefetched_into_context():
    import tempfile
    from pathlib import Path
    from src.core import workspace as W
    from src.core import context as C
    tmp = Path(tempfile.mkdtemp())
    (tmp / "apps" / "web").mkdir(parents=True)
    (tmp / "apps" / "web" / "Page.tsx").write_text("export const MARK = 42;", encoding="utf-8")
    (tmp / "apps" / "web" / ".env").write_text("SECRET=1", encoding="utf-8")
    reg = W.Registry({"default": "personal", "workspaces": {"personal": {
        "roots": [str(tmp)], "repos": {"app": str(tmp)},
        "notion": {"enabled": False}, "storage": str(tmp / "store")}}})
    prev = W.registry()
    W.set_registry(reg)
    try:
        ws = reg.default() if callable(reg.default) else reg.default
        with W.active(ws):
            out = C.named_files(ws, "apps/web/Page.tsx 를 읽고 apps/web/Missing.tsx 도 보라")
        assert "MARK = 42" in out and "Missing.tsx" in out.split("못 읽은 경로")[1]
        with W.active(ws):
            assert C.named_files(ws, "파일 언급 없음") == ""
    finally:
        W.set_registry(prev)
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    for name, fn in [(k[2:], v) for k, v in sorted(globals().items()) if k.startswith("t_")]:
        check(name, fn)
    shutil.rmtree(TEST_STORE, ignore_errors=True)
    print(f"\n{len(PASS)} passed")
