// 에이전트 사무실 — 실시간 상태 + 오른쪽 패널(내 할 일 / 사무실 대화).
//
// 흐름: WebSocket 줄 → inbox → (requestAnimationFrame마다 묶어서) apply(상태) + render(메시지)
//       → 바뀐 것만 현황판·상단바에 반영.
// 재접속: /api/events?since=<seq>로 놓친 줄을 받아 같은 apply로 다시 쌓는다. 새로고침도 같은 길.

import {
  renderFloorplan, moveToZone, placeInZone, updateRoomCounts, selfCheck, setOpenRoom, LANE_Y,
} from './floor.js';
import { spriteFor, buildDecor, loadPixelFont } from './pixel.js';

const $ = (id) => document.getElementById(id);

const MAX_MSGS = 400;      // 메신저에 남겨 두는 최대 항목 수 — 넘으면 오래된 것부터 정리
const BATCH = 250;         // 한 프레임에 처리하는 최대 이벤트 수
const TEXT_CAP = 20000;    // 한 메시지에 DOM으로 넣는 최대 글자 수 (전체는 세션 JSONL에 남는다)
const CLAMP_CHARS = 360;   // 이보다 길면 접어서 보여 준다
const STALL_SEC = 90;      // 실행 중 이만큼 이벤트가 없으면 '멈춤 의심'으로 표시
const SPEAK_MS = 4000;     // 발화 표시 유지 시간

const STATUS_LABEL = { idle: '대기', working: '작업 중', speaking: '발화', tool: '도구 사용', error: '오류' };
const EXCLUDED_CREWS = ['codegen', 'notion-edit', 'notion'];

// ── 상태 ──
const S = {
  agents: new Map(),       // role → agent
  order: [],               // 로스터 순서 (현황판은 이 순서를 고정한다 — 줄이 튀지 않게)
  roster: [],              // agent_id 있는 항목 — 멘션 자동완성
  run: null,               // { crew, startedAt, llmTokens, lastEventAt, participants:Set }
  lastRun: null,           // { crew, result, elapsed, error }
  tokens: 0,
  errors: 0,
  queued: 0,
  busy: false,
  progress: { state: 'idle', reason: '' },  // 서버 판정 (/api/status의 progress, src/gui/progress.py)
  reviews: new Map(),      // run_id → { run_id, agenda, docs, date }
  lastActive: null,        // 마지막으로 움직인 에이전트 — agent 없는 llm 이벤트의 귀속처
  waiting: [],             // 대기열 [{ run_id, agenda }] (/api/status)
  runModes: new Map(),     // run_id → 'meeting' | 'work' (router.decided의 [회의]/[작업])
  runs: new Map(),         // run_id → 안건 — 사무실 대화의 방 고르기 목록
  human: { pending: [], self: [] },   // /api/human — 사람 확인 항목, 자체 확정 내역
  health: [],              // health.warning — 사람이 조치할 오류 { id, text, t }
};
const dirty = { board: new Set(), header: true, rooms: true };
const sync = { seq: 0, epoch: null };
const ui = { atBottom: true, unread: 0, trimmed: 0, filter: 'all', agentFilter: null, tab: 'todo', runFilter: '' };

// ── 도우미 ──
function esc(s) {
  return String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}
function shortName(role) {
  if (!role) return '알 수 없음';
  const m = /^(.+?)\s*\(/.exec(role);
  return (m ? m[1] : role).trim();
}
function initials(role) {
  const words = shortName(role).split(/\s+/).filter(Boolean);
  if (words.length >= 2) return words[0][0] + words[1][0];
  return (words[0] || '?').slice(0, 2);
}
function tsMs(ev) {
  const t = ev.ts;
  if (!t) return Date.now();
  const hasTz = /[zZ]$|[+-]\d\d:?\d\d$/.test(t);
  const ms = Date.parse(hasTz ? t : t.slice(0, 23));
  return Number.isFinite(ms) ? ms : Date.now();
}
function clock(ms) {
  const d = new Date(ms);
  return [d.getHours(), d.getMinutes(), d.getSeconds()].map(n => String(n).padStart(2, '0')).join(':');
}
function dur(sec) {
  sec = Math.max(0, Math.floor(sec));
  const h = Math.floor(sec / 3600), m = Math.floor(sec % 3600 / 60), s = sec % 60;
  const p = n => String(n).padStart(2, '0');
  return h ? `${h}:${p(m)}:${p(s)}` : `${p(m)}:${p(s)}`;
}
function durWords(sec) {
  sec = Math.round(sec || 0);
  if (sec < 60) return `${sec}초`;
  const m = Math.floor(sec / 60), s = sec % 60;
  if (m < 60) return s ? `${m}분 ${s}초` : `${m}분`;
  return `${Math.floor(m / 60)}시간 ${m % 60}분`;
}
function fmtTok(n) {
  n = n || 0;
  if (n < 1000) return String(n);
  if (n < 1e6) return (n / 1000).toFixed(n < 1e4 ? 1 : 0) + 'k';
  return (n / 1e6).toFixed(1) + 'M';
}
function cap(text) {
  text = String(text ?? '');
  return text.length > TEXT_CAP
    ? { text: text.slice(0, TEXT_CAP), cut: text.length - TEXT_CAP, len: text.length }
    : { text, cut: 0, len: text.length };
}
const reduceMotion = () => matchMedia('(prefers-reduced-motion: reduce)').matches;

let announceTimer = null;
let announceQueue = [];
function announce(msg) {
  // 스크린 리더 공지는 하나의 status 영역으로 모으고, 몰리면 합쳐서 한 번만 읽힌다.
  announceQueue.push(msg);
  if (announceTimer) return;
  announceTimer = setTimeout(() => {
    const el = $('announcer');
    el.textContent = '';
    el.textContent = [...new Set(announceQueue)].slice(-3).join(' ');
    announceQueue = [];
    announceTimer = null;
  }, 600);
}

let toastTimer = null;
function toast(msg, kind = '') {
  const el = $('toast');
  el.textContent = msg;
  el.dataset.kind = kind;
  el.hidden = false;
  announce(msg);
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { el.hidden = true; }, 4000);
}

async function getJSON(url, opts) {
  const r = await fetch(url, opts);
  if (!r.ok) throw new Error(`서버 응답 ${r.status}`);
  return r.json();
}

// ── 에이전트 ──
const findCache = new Map();
function findAgent(name) {
  if (!name) return null;
  if (S.agents.has(name)) return S.agents.get(name);
  if (findCache.has(name)) return findCache.get(name);
  let hit = null;
  for (const a of S.agents.values()) {
    if (a.id === name || name.includes(a.role) || a.role.includes(name) || shortName(name) === a.short) { hit = a; break; }
  }
  findCache.set(name, hit);
  return hit;
}

function buildAgents(list) {
  const layer = $('agent-layer');
  list.forEach((meta) => {
    const id = meta.agent_id || meta.role;
    const role = meta.role || id;
    if (S.agents.has(role)) return;
    const el = document.createElement('button');
    el.type = 'button';
    el.className = 'agent';
    el.dataset.st = 'idle';
    el.innerHTML = `<span class="ag-say" aria-hidden="true"></span>
      <span class="ag-disc" aria-hidden="true">${esc(initials(role))}<i class="st-glyph" data-st="idle"></i></span>
      <span class="ag-name" aria-hidden="true">${esc(shortName(role))}</span>`;
    layer.appendChild(el);
    const a = {
      role, id, short: shortName(role), crew: meta.crew || '', meta,
      status: 'idle', task: '', tool: '', lastText: '', lastLine: '', history: [],
      stats: { started: 0, done: 0, tokens: 0, errors: 0 },
      el, sayEl: el.querySelector('.ag-say'), glyphEl: el.querySelector('.st-glyph'),
      zone: 'lounge', placed: 'lounge', pos: { x: 0, y: 0 }, seat: null, walkToken: 0,
      // 걸음 속도·복도에서 걷는 폭을 사람마다 다르게 고정 — 무리가 줄 맞춰 미끄러지면 사람으로 안 보인다
      pace: 0.85 + Math.random() * 0.35, lane: LANE_Y + (Math.random() - 0.5) * 5,
      speakTimer: null,
    };
    el.addEventListener('click', () => openAgent(a, el));
    S.agents.set(role, a);
    S.order.push(role);
    placeInZone(a, 'lounge');
    labelAgent(a);
  });
}

function labelAgent(a) {
  const doing = a.status === 'tool' && a.tool ? `, ${a.tool} 사용 중` : (a.task && a.status !== 'idle' ? `, ${a.task}` : '');
  a.el.setAttribute('aria-label', `${a.short}, ${STATUS_LABEL[a.status]}${doing}. 프로필 열기`);
}

// 회의인지 — 라우터가 [회의]로 배정했거나, 라운드가 돌았거나, 두 명 이상이 참석했으면 회의다
function isMeeting() {
  if (!S.run) return false;
  return S.run.mode === 'meeting' || !!S.run.round || S.run.participants.size >= 2;
}

function zoneFor(a) {
  if (!S.run) return 'work';
  return isMeeting() ? 'meeting' : 'work';
}

function setStatus(a, status, live) {
  clearTimeout(a.speakTimer);
  a.status = status;
  a.el.dataset.st = status;
  a.glyphEl.dataset.st = status;
  if (status === 'speaking') a.sayEl.textContent = (a.lastLine || '').slice(0, 80);
  else if (status === 'tool') a.sayEl.textContent = a.tool || '도구';
  else a.sayEl.textContent = '';
  labelAgent(a);

  let zone;
  if (status === 'idle') {
    // 실행 중에 차례를 마친 참석자는 자리를 지킨다 — 발언마다 라운지를 오가면 회의로 안 보인다
    zone = S.run && S.run.participants.has(a.role) ? a.zone : 'lounge';
  } else {
    zone = zoneFor(a);
  }
  moveToZone(a, zone, { instant: !live });
  dirty.board.add(a.role);
  dirty.rooms = true;
}

function joinRun(a, live) {
  if (!S.run || S.run.participants.has(a.role)) return;
  S.run.participants.add(a.role);
  // 두 번째 참석자가 들어오는 순간 '작업'이 '회의'가 된다 — 먼저 와 있던 사람도 회의실로 옮긴다
  if (isMeeting()) {
    for (const r of S.run.participants) {
      const p = S.agents.get(r);
      if (p && p !== a && p.zone === 'work') moveToZone(p, 'meeting', { instant: !live });
    }
  }
}

function resetAgents(live) {
  for (const a of S.agents.values()) {
    a.task = ''; a.tool = '';
    setStatus(a, 'idle', live);
  }
}

// ── 이벤트 적용 (상태만) ──
function apply(ev, live) {
  const [cat, action] = String(ev.type || '').split('.');
  const t = tsMs(ev);
  if (S.run) S.run.lastEventAt = live ? Date.now() : t;
  const a = ev.agent ? findAgent(ev.agent) : null;
  if (ev.run_id) noteRun(ev.run_id, ev.type === 'crew.started' ? ev.crew : '');

  switch (ev.type) {
    case 'router.decided': {
      const m = /^\[(디자인 회의|회의|작업|노션 편집안)\]\s*([\s\S]*)$/.exec(ev.payload?.text || '');
      if (m && ev.run_id) {
        S.runModes.set(ev.run_id, m[1].includes('회의') ? 'meeting' : 'work');
        noteRun(ev.run_id, m[2].split(' — ')[0]);
      }
      break;
    }
    case 'crew.started':
      S.run = {
        crew: ev.crew || '이름 없는 크루', startedAt: t, llmTokens: 0, lastEventAt: live ? Date.now() : t, participants: new Set(),
        runId: ev.run_id || '', mode: S.runModes.get(ev.run_id) || '',
      };
      S.lastRun = null;
      dirty.header = true;
      dirty.rooms = true;
      break;
    case 'crew.completed':
    case 'crew.failed': {
      const total = ev.payload?.tokens?.total;
      // 크루 합계는 이미 센 LLM 호출분을 포함한다. 모자란 만큼만 더해 이중 집계를 막는다.
      if (total && S.run && total > S.run.llmTokens) S.tokens += total - S.run.llmTokens;
      else if (total && !S.run) S.tokens += total;
      const ok = action === 'completed';
      S.lastRun = {
        crew: ev.crew || S.run?.crew || '',
        result: ok ? 'completed' : 'failed',
        elapsed: ev.payload?.elapsed_sec ?? (S.run ? (t - S.run.startedAt) / 1000 : null),
        error: ev.payload?.error || '',
      };
      if (!ok) S.errors++;
      S.run = null;
      resetAgents(live);
      dirty.header = true;
      dirty.rooms = true;
      if (live) announce(ok ? `${S.lastRun.crew} 완료` : `${S.lastRun.crew} 실패`);
      break;
    }
    case 'agent.started':
      if (!a) break;
      a.stats.started++;
      a.task = ev.task || '';
      S.lastActive = a.role;
      joinRun(a, live);
      setStatus(a, 'working', live);
      break;
    case 'agent.completed':
      if (!a) break;
      a.stats.done++;
      a.lastText = String(ev.payload?.text || '');
      a.lastLine = a.lastText.slice(0, 400).replace(/\s+/g, ' ').trim().slice(0, 160);
      if (a.lastText) {
        a.history.push({ t, text: a.lastText.slice(0, 2000) });
        if (a.history.length > 20) a.history.shift();
      }
      if (live && a.lastText) {
        setStatus(a, 'speaking', live);
        a.speakTimer = setTimeout(() => { if (a.status === 'speaking') { setStatus(a, 'idle', true); scheduleFlush(); } }, SPEAK_MS);
      } else {
        setStatus(a, 'idle', live);
      }
      break;
    case 'agent.error':
      S.errors++;
      if (a) { a.stats.errors++; setStatus(a, 'error', live); }
      if (live) flashError();
      break;
    case 'tool.started':
      if (!a) break;
      a.tool = ev.tool || '';
      S.lastActive = a.role;
      joinRun(a, live);
      setStatus(a, 'tool', live);
      break;
    case 'tool.finished':
      if (a && a.status === 'tool') setStatus(a, 'working', live);
      break;
    case 'tool.error':
      S.errors++;
      if (a) { a.stats.errors++; setStatus(a, 'error', live); }
      if (live) flashError();
      break;
    case 'llm.completed': {
      const tk = ev.payload?.tokens || {};
      const n = (tk.prompt || 0) + (tk.completion || 0);
      if (!n) break;
      S.tokens += n;
      if (S.run) S.run.llmTokens += n;
      const who = a || (S.run && S.lastActive ? S.agents.get(S.lastActive) : null);
      if (who) { who.stats.tokens += n; dirty.board.add(who.role); }
      break;
    }
    case 'llm.failed':
      S.errors++;
      if (a) { a.stats.errors++; setStatus(a, 'error', live); }
      if (live) flashError();
      break;
    case 'task.failed':
      S.errors++;
      if (live) flashError();
      break;
    case 'meeting.round':
      if (S.run) {
        const text = String(ev.payload?.text || '');
        S.run.round = text.split(' — ')[0];
        const left = /남은 시간 (\d+)분/.exec(text);
        if (left) { S.run.left = Number(left[1]); S.run.leftAt = live ? Date.now() : t; }
        dirty.header = true;
        dirty.rooms = true;
      }
      break;
    case 'review.pending': {
      const p = parseJSON(ev.payload?.text);
      const runId = ev.run_id || p.run_id;
      if (runId) S.reviews.set(runId, { run_id: runId, agenda: p.agenda || '', docs: p.docs || [], date: '' });
      if (live) announce('내 할 일에 승인할 문서가 올라왔습니다');
      scheduleHumanRefresh();
      break;
    }
    case 'human.pending':
      if (live) announce('내 할 일에 확인할 일이 올라왔습니다');
      scheduleHumanRefresh();
      break;
    case 'human.resolved':
      scheduleHumanRefresh();
      break;
    case 'health.warning': {
      const text = String(ev.payload?.text || ev.payload?.error || '').trim();
      if (text && !S.health.some(h => h.text === text)) S.health.push({ id: `hw-${t}-${S.health.length}`, text, t });
      if (S.health.length > 20) S.health.shift();
      renderTodoSoon();
      break;
    }
    default:
      break;
  }
  if (cat === 'crew' || cat === 'router' || ev.type === 'review.pending') scheduleStatusRefresh();
  dirty.header = true;
}

function parseJSON(s) {
  try { return JSON.parse(s || '{}') || {}; } catch (_) { return {}; }
}

// ── 메시지 렌더 ──
function li(kind, ev, cls, agentName) {
  const el = document.createElement('li');
  el.className = `msg ${cls}`;
  el.dataset.kind = kind;
  if (agentName) el.dataset.agent = agentName;
  if (ev.run_id) el.dataset.run = ev.run_id;
  el.dataset.t = String(tsMs(ev));
  return el;
}

function meta(who, ev, extra = '') {
  return `<div class="m-meta"><span class="m-who">${esc(who)}</span>${extra}<time class="num">${clock(tsMs(ev))}</time></div>`;
}

function textBlock(raw, lines = 8) {
  const { text, cut, len } = cap(raw);
  const long = len > CLAMP_CHARS || (text.match(/\n/g) || []).length > lines;
  return `<div class="m-text${long ? ' clamped' : ''}" style="--lines:${lines}">${esc(text)}${
    cut ? `\n\n… 이후 ${cut.toLocaleString()}자는 화면에 싣지 않았습니다. 전체는 세션 로그(gui_data/sessions)에 있습니다.` : ''
  }</div>${long ? `<button type="button" class="m-more" data-expand data-label="전문 보기 (${len.toLocaleString()}자)" aria-expanded="false">전문 보기 (${len.toLocaleString()}자)</button>` : ''}`;
}

let lastToolLi = null;
let lastRendered = null;   // 마지막으로 만든 메시지 (아직 DOM에 붙기 전일 수 있다)

function render(ev) {
  const a = ev.agent ? findAgent(ev.agent) : null;
  const who = a ? a.short : shortName(ev.agent);
  const role = a ? a.role : ev.agent || '';
  const p = ev.payload || {};
  let el = null;

  switch (ev.type) {
    case 'user.message':
      el = li('talk', ev, 'm-user');
      el.innerHTML = meta('나', ev) + textBlock(p.text || '', 12);
      break;

    case 'router.decided': {
      const m = /^\[(디자인 회의|회의|작업|노션 편집안)\]\s*([\s\S]*)$/.exec(p.text || '');
      el = li('talk', ev, `m-router ${m ? (m[1] === '작업' ? 'task' : 'meeting') : 'ask'}`);
      el.innerHTML = m
        ? `${meta('배정', ev)}<p class="m-line"><span class="badge">${m[1]}</span>${esc(m[2])}</p>`
        : `${meta('되물음', ev)}<p class="m-line">${esc(p.text || '')}</p>`;
      break;
    }

    case 'agent.completed':
      if (!p.text) return null;
      el = li('talk', ev, 'm-speech', role);
      el.innerHTML = meta(who, ev, a?.crew ? `<span class="m-crew">${esc(a.crew)}</span>` : '') + textBlock(p.text, 8);
      break;

    case 'agent.started':
      el = li('run', ev, 'm-sys', role);
      el.innerHTML = `<p class="m-line"><b>${esc(who)}</b> 차례 시작${ev.task ? `: ${esc(ev.task.slice(0, 140))}` : ''}</p><time class="num">${clock(tsMs(ev))}</time>`;
      break;

    case 'llm.completed':
      if (!p.text) return null;
      el = li('thought', ev, 'm-thought', role);
      el.innerHTML = meta(a ? `${who}의 생각` : '모델 응답', ev) + textBlock(p.text, 3);
      break;

    case 'tool.started': {
      // 같은 사람이 같은 도구를 연달아 쓰면 한 줄로 묶고 횟수만 올린다 (폭주 시 목록이 밀려나지 않게)
      if (lastToolLi && lastToolLi === lastRendered
          && lastToolLi.dataset.agent === role && lastToolLi.dataset.tool === (ev.tool || '')) {
        const n = Number(lastToolLi.dataset.count || 1) + 1;
        lastToolLi.dataset.count = String(n);
        lastToolLi.querySelector('.m-count').textContent = `${n}회`;
        lastToolLi.querySelector('time').textContent = clock(tsMs(ev));
        return null;
      }
      el = li('tool', ev, 'm-tool', role);
      el.dataset.tool = ev.tool || '';
      el.dataset.count = '1';
      const args = p.text && p.text !== '{}' && p.text !== 'None' ? p.text : '';
      el.innerHTML = `<p class="m-line"><b>${esc(who)}</b> 도구 사용 <code>${esc(ev.tool || '이름 없음')}</code> <span class="m-count"></span></p><time class="num">${clock(tsMs(ev))}</time>${
        args ? `<details><summary>입력값</summary><pre>${esc(cap(args).text)}</pre></details>` : ''}`;
      lastToolLi = el;
      break;
    }

    case 'tool.error':
    case 'agent.error':
    case 'llm.failed':
    case 'task.failed': {
      const where = ev.type === 'tool.error' ? `${ev.tool || '도구'} 오류`
        : ev.type === 'llm.failed' ? '모델 호출 실패'
        : ev.type === 'task.failed' ? '과제 실패' : '실행 오류';
      el = li('error', ev, 'm-error', role);
      el.innerHTML = meta(a || ev.agent ? `${who}: ${where}` : where, ev) + textBlock(p.error || p.text || '내용 없는 오류', 6);
      break;
    }

    case 'crew.started':
      el = li('run', ev, 'm-banner start');
      el.innerHTML = `<p class="m-line"><b>${esc(ev.crew || '크루')}</b> 시작</p><time class="num">${clock(tsMs(ev))}</time>${
        p.text ? `<details><summary>입력값</summary><pre>${esc(cap(p.text).text)}</pre></details>` : ''}`;
      break;

    case 'crew.completed':
      el = li('run', ev, 'm-banner done');
      el.innerHTML = `<p class="m-line"><b>${esc(ev.crew || '크루')}</b> 완료${p.elapsed_sec ? `, ${durWords(p.elapsed_sec)} 걸림` : ''}</p><time class="num">${clock(tsMs(ev))}</time>${
        p.text ? `<details><summary>결과 보기 (${String(p.text).length.toLocaleString()}자)</summary><pre>${esc(cap(p.text).text)}</pre></details>` : ''}`;
      break;

    case 'crew.failed':
      el = li('error', ev, 'm-banner fail');
      el.innerHTML = `<p class="m-line"><b>${esc(ev.crew || '크루')}</b> 실패</p><time class="num">${clock(tsMs(ev))}</time>${textBlock(p.error || '', 6)}`;
      break;

    case 'task.started':
      el = li('run', ev, 'm-sys');
      el.innerHTML = `<p class="m-line">과제 시작: ${esc((ev.task || '').slice(0, 160))}</p><time class="num">${clock(tsMs(ev))}</time>`;
      break;

    case 'task.completed':
      el = li('run', ev, 'm-sys');
      el.innerHTML = `<p class="m-line">과제 완료 (${(p.output_len || 0).toLocaleString()}자)${
        p.output_file ? ` <code class="path">${esc(p.output_file)}</code>` : ''}</p><time class="num">${clock(tsMs(ev))}</time>`;
      break;

    // 라운드 회의 (07 §5-3)
    case 'meeting.round': {
      const [head, rest = ''] = String(p.text || '').split(' — ');
      const left = /\s*·\s*남은 시간 (\d+)분/.exec(rest);
      const who = left ? rest.replace(left[0], '') : rest;
      el = li('run', ev, 'm-banner round');
      el.innerHTML = `<p class="m-line"><b>${esc(head)}</b>${left ? `, 남은 시간 ${left[1]}분` : ''}</p><time class="num">${clock(tsMs(ev))}</time>${
        who ? `<p class="m-who">${esc(who.split(', ').map(shortName).join(', '))}</p>` : ''}`;
      break;
    }
    case 'meeting.issues':
      el = li('talk', ev, 'm-issues');
      el.innerHTML = meta('서기 정리', ev) + textBlock(p.text || '', 6);
      break;
    case 'meeting.interjection':
      el = li('talk', ev, 'm-sys m-interject');
      el.innerHTML = `<p class="m-line">${esc(p.text || '')}</p><time class="num">${clock(tsMs(ev))}</time>`;
      break;
    // 환경 점검과 노션 접근 오류 — 사용자가 직접 대응해야 하는 문제 (src/gui/health.py)
    case 'health.warning':
    case 'notion.error':
      el = li('error', ev, 'm-error');
      el.innerHTML = meta(ev.type === 'health.warning' ? '점검 경고' : '노션 접근 오류', ev) + textBlock(p.text || p.error || '', 6);
      if (Date.now() - tsMs(ev) < 60000) toast(ev.type === 'health.warning' ? '점검 경고가 있습니다. 내 할 일 탭을 확인하세요.' : '노션 접근 오류가 있습니다.', 'error');
      break;
    case 'meeting.notice':
      el = li('run', ev, 'm-sys');
      el.innerHTML = `<p class="m-line">${esc(p.text || '')}</p><time class="num">${clock(tsMs(ev))}</time>`;
      break;

    // 사람이 정할 일 — 대화 탭에는 확인 버튼을 두지 않고, 내 할 일 탭으로 가는 알림 줄만 남긴다
    case 'review.pending': {
      const q = parseJSON(p.text);
      el = todoNotice(ev, `문서 승인: ${q.agenda || '회의 문서'}`);
      break;
    }
    case 'human.pending': {
      const q = parseJSON(p.text);
      el = todoNotice(ev, `${KIND_LABEL[q.kind] || '확인'}: ${q.title || ''}`);
      break;
    }
    case 'human.resolved': {
      const q = parseJSON(p.text);
      el = li('run', ev, 'm-sys');
      el.innerHTML = `<p class="m-line">사람 확인 처리됨: ${esc(q.title || q.id || '')}</p><time class="num">${clock(tsMs(ev))}</time>`;
      break;
    }

    default:
      return null;
  }
  return el;
}

function todoNotice(ev, what) {
  const el = li('talk', ev, 'm-todo');
  el.innerHTML = `<button type="button" class="m-line" data-goto-todo>내 할 일에 1건 <span class="mt-what">${esc(what)}</span></button><time class="num">${clock(tsMs(ev))}</time>`;
  return el;
}

function reviewCardHTML(item) {
  const docs = (item.docs || []).map(d => `<li>${esc(d.title || d.path || '')}</li>`).join('');
  return `<div class="review-card" data-run-id="${esc(item.run_id)}">
    <p class="rc-title">${esc(item.agenda || '회의 문서')}</p>
    ${docs ? `<ul class="rc-docs">${docs}</ul>` : ''}
    <div class="rc-actions">
      <button type="button" data-review="preview">미리보기</button>
      <button type="button" class="primary" data-review="approve">승인 (초안 보관)</button>
      <button type="button" class="danger" data-review="reject">반려</button>
    </div>
    <p class="rc-result" role="status"></p>
  </div>`;
}

function systemNote(text) {
  const el = document.createElement('li');
  el.className = 'msg m-note';
  el.dataset.kind = 'run';
  el.innerHTML = `<p class="m-line">${esc(text)}</p><time class="num">${clock(Date.now())}</time>`;
  appendMessages([el]);
}

// ── 묶음 처리 ──
const inbox = [];
let flushQueued = false;

function scheduleFlush() {
  if (flushQueued) return;
  flushQueued = true;
  requestAnimationFrame(flush);
}

function ingestLine(line) {
  let ev;
  try { ev = JSON.parse(line); } catch (_) { return; }
  if (!ev || typeof ev.type !== 'string') return;
  inbox.push(ev);
  scheduleFlush();
}

function flush() {
  flushQueued = false;
  // 탭이 가려져 있다 돌아오면 수천 개가 쌓여 있을 수 있다. 상태는 전부 적용하되
  // 화면에 남을 수 없는 오래된 메시지는 그리지 않는다.
  if (inbox.length > MAX_MSGS * 2) {
    const skip = inbox.splice(0, inbox.length - MAX_MSGS);
    for (const ev of skip) apply(ev, false);
    ui.trimmed += skip.length;
  }
  const batch = inbox.splice(0, BATCH);
  const els = [];
  for (const ev of batch) {
    apply(ev, true);
    const el = render(ev);
    if (el) { els.push(el); lastRendered = el; }
  }
  appendMessages(els);
  renderDirty();
  if (inbox.length) scheduleFlush();
}

// 재접속·새로고침 복원 — 애니메이션 없이 상태를 다시 쌓고, 화면에 남을 만큼만 그린다.
function replay(lines) {
  const evs = [];
  for (const line of lines) {
    try { const ev = JSON.parse(line); if (ev && typeof ev.type === 'string') evs.push(ev); } catch (_) {}
  }
  const from = Math.max(0, evs.length - MAX_MSGS);
  const els = [];
  evs.forEach((ev, i) => {
    apply(ev, false);
    if (i >= from) {
      const el = render(ev);
      if (el) { els.push(el); lastRendered = el; }
    }
  });
  ui.trimmed += from;
  appendMessages(els, true);
  renderDirty();
}

function appendMessages(els, quiet = false) {
  if (!els.length) return;
  const list = $('msg-list');
  const scroller = $('msg-scroll');
  $('msg-empty').hidden = true;
  const frag = document.createDocumentFragment();
  els.forEach(e => frag.appendChild(e));
  list.appendChild(frag);
  lastRendered = list.lastElementChild;

  // 길이 제한 — 오래된 것부터 지우고, 위에서 지운 만큼 스크롤을 보정해 읽던 자리가 튀지 않게 한다
  const over = list.children.length - MAX_MSGS;
  if (over > 0) {
    const before = scroller.scrollHeight;
    for (let i = 0; i < over; i++) list.firstElementChild.remove();
    ui.trimmed += over;
    if (!ui.atBottom) scroller.scrollTop -= before - scroller.scrollHeight;
  }
  if (ui.trimmed) {
    const t = $('msg-trimmed');
    t.hidden = false;
    t.textContent = `오래된 메시지 ${ui.trimmed.toLocaleString()}개는 화면에서 정리했습니다. 전체 기록은 gui_data/sessions에 있습니다.`;
  }

  if (ui.atBottom) {
    scroller.scrollTop = scroller.scrollHeight;
  } else if (!quiet) {
    ui.unread += els.length;
    $('new-msgs-n').textContent = ui.unread > 99 ? '99+' : String(ui.unread);
    $('new-msgs').hidden = false;
  }
}

function clearMessages() {
  $('msg-list').replaceChildren();
  lastToolLi = null;
  lastRendered = null;
  ui.trimmed = 0; ui.unread = 0;
  $('msg-trimmed').hidden = true;
  $('new-msgs').hidden = true;
}

// ── 현황판 ──
function buildBoard() {
  const body = $('board-body');
  body.replaceChildren();
  for (const role of S.order) {
    const a = S.agents.get(role);
    const tr = document.createElement('tr');
    tr.dataset.st = 'idle';
    tr.innerHTML = `
      <td class="c-st"><i class="st-glyph" data-st="idle" aria-hidden="true"></i><span class="st-text">대기</span></td>
      <th scope="row" class="c-name"><button type="button" class="link">${esc(a.short)}</button><span class="crew">${esc(a.crew)}</span></th>
      <td class="c-doing"><span class="doing"></span></td>
      <td class="c-num num done">0</td>
      <td class="c-tok"><span class="num tok">0</span><span class="bar" aria-hidden="true"><i></i></span></td>
      <td class="c-num num err">0</td>`;
    tr.querySelector('button').addEventListener('click', (e) => openAgent(a, e.currentTarget));
    a.row = {
      tr, glyph: tr.querySelector('.st-glyph'), st: tr.querySelector('.st-text'),
      doing: tr.querySelector('.doing'), done: tr.querySelector('.done'),
      tok: tr.querySelector('.tok'), bar: tr.querySelector('.bar i'), err: tr.querySelector('.err'),
    };
    body.appendChild(tr);
    dirty.board.add(role);
  }
}

let lastMaxTok = 0;
function renderBoard() {
  const maxTok = Math.max(1, ...[...S.agents.values()].map(a => a.stats.tokens));
  // 최댓값이 바뀌면 모든 막대의 비율이 바뀐다
  const roles = maxTok !== lastMaxTok ? S.order : [...dirty.board];
  lastMaxTok = maxTok;
  for (const role of roles) {
    const a = S.agents.get(role);
    if (!a?.row) continue;
    const r = a.row;
    r.tr.dataset.st = a.status;
    r.glyph.dataset.st = a.status;
    r.st.textContent = STATUS_LABEL[a.status];
    const doing = a.status === 'tool' ? `${a.tool || '도구'} 사용 중`
      : a.status === 'idle' ? (a.lastLine ? `마지막 발언: ${a.lastLine}` : '')
      : a.status === 'speaking' ? a.lastLine
      : (a.task || '').replace(/\s+/g, ' ').slice(0, 120);
    if (r.doing.textContent !== doing) { r.doing.textContent = doing; r.doing.title = doing; }
    r.done.textContent = a.stats.started ? `${a.stats.done}/${a.stats.started}` : '0';
    r.tok.textContent = fmtTok(a.stats.tokens);
    r.bar.style.transform = `scaleX(${a.stats.tokens / maxTok})`;
    r.err.textContent = String(a.stats.errors);
    r.err.classList.toggle('has', a.stats.errors > 0);
  }
  dirty.board.clear();
  const active = [...S.agents.values()].filter(a => a.status !== 'idle').length;
  $('board-sum').textContent = `${S.agents.size}명 중 ${active}명 움직이는 중`;
}

// ── 상단바·표제란 ──
function renderHeader() {
  $('tokens-n').textContent = fmtTok(S.tokens);
  $('queue-n').textContent = String(S.queued);
  $('queue-stat').classList.toggle('on', S.queued > 0);
  const eb = $('errors-btn');
  eb.dataset.count = String(S.errors);
  $('errors-n').textContent = String(S.errors);
  const n = todoCount();
  const rb = $('review-btn');
  rb.dataset.count = String(n);
  $('review-n').textContent = String(n);
  rb.setAttribute('aria-label', n ? `내 할 일, 대기 ${n}건` : '내 할 일, 대기 없음');
  $('todo-count').textContent = n ? ` (${n})` : '';
  $('tab-todo').setAttribute('aria-label', n ? `내 할 일, ${n}건` : '내 할 일');
  renderTitleBlock();
  dirty.header = false;
}

function renderTitleBlock() {
  const tb = $('title-block');
  const now = Date.now();
  if (S.run) {
    const stalled = (now - S.run.lastEventAt) / 1000 > STALL_SEC;
    const mode = S.run.participants.size >= 2 ? `회의 중, ${S.run.participants.size}명 참석` : S.run.participants.size ? '작업 중' : '시작 준비 중';
    tb.dataset.state = stalled ? 'stalled' : 'running';
    $('tbk-run').textContent = S.run.crew;
    $('tbk-state').textContent = stalled
      ? `${durWords((now - S.run.lastEventAt) / 1000)}째 새 소식이 없습니다. 막혔는지 확인해 보세요.`
      : mode + (S.run.round ? `, ${S.run.round}` : '') + (leftMin() != null ? `, 남은 시간 ${leftMin()}분` : '') + (S.queued ? `, 대기 ${S.queued}건` : '');
    $('tbk-time').textContent = dur((now - S.run.startedAt) / 1000);
  } else if (S.lastRun) {
    tb.dataset.state = S.lastRun.result === 'failed' ? 'failed' : 'idle';
    $('tbk-run').textContent = S.lastRun.crew || '-';
    $('tbk-state').textContent = S.lastRun.result === 'failed'
      ? `실패: ${(S.lastRun.error || '원인 미상').slice(0, 120)}`
      : S.lastRun.result === 'completed' ? (S.queued ? `완료, 다음 지시 대기 ${S.queued}건` : '완료')
      : '끝남';
    $('tbk-time').textContent = S.lastRun.elapsed != null ? dur(S.lastRun.elapsed) : '-';
  } else {
    tb.dataset.state = 'idle';
    $('tbk-run').textContent = S.busy ? '시작하는 중' : '없음';
    $('tbk-state').textContent = S.queued ? `대기 ${S.queued}건` : '대기 중인 지시가 없습니다';
    $('tbk-time').textContent = '-';
  }
}

// 회의 남은 시간(분) — 라운드 시작 때 서버가 알린 값에서 지난 시간을 뺀다. 모르면 null.
function leftMin() {
  if (!S.run || S.run.left == null) return null;
  return Math.max(0, S.run.left - Math.floor((Date.now() - S.run.leftAt) / 60000));
}

// 열린 방 하나 — 회의면 회의실, 단독 작업이면 작업실, 실행이 없으면 없음 (docs/renewal.md 5-7)
function renderRoom() {
  setOpenRoom($('floorplan'), S.run ? (isMeeting() ? 'meeting' : 'work') : null, S.run ? S.run.crew : '');
}

function renderDirty() {
  if (dirty.board.size) renderBoard();
  if (dirty.rooms) { updateRoomCounts(S.agents.values()); renderRoom(); dirty.rooms = false; }
  if (dirty.header) renderHeader();
  renderRunSelect();
}

let flashTimer = null;
function flashError() {
  const f = $('error-flash');
  f.classList.remove('on');
  void f.offsetWidth;
  f.classList.add('on');
  clearTimeout(flashTimer);
  flashTimer = setTimeout(() => f.classList.remove('on'), 1600);
}

// ── 서버 상태 (대기열) ──
let statusTimer = null;
function scheduleStatusRefresh(delay = 300) {
  clearTimeout(statusTimer);
  statusTimer = setTimeout(refreshStatus, delay);
}

async function refreshStatus({ reconcile = false } = {}) {
  let s;
  try { s = await getJSON('/api/status'); } catch (_) { return; }
  S.waiting = Array.isArray(s.waiting) ? s.waiting : [];
  S.queued = Math.max(s.queued || 0, S.waiting.length);
  S.busy = !!s.busy;
  S.progress = s.progress || { state: s.busy ? 'waiting' : 'idle', reason: '' };
  S.progressCrew = s.crew || '';
  S.progressStart = s.started_at ? Date.parse(s.started_at.slice(0, 23)) : null;
  S.progressAt = Date.now();
  renderProgress();
  if (reconcile) {
    // 버퍼 밖에서 시작·종료된 실행을 서버 상태로 맞춘다
    if (s.busy && !S.run && s.crew) {
      const st = s.started_at ? Date.parse(s.started_at.slice(0, 23)) : Date.now();
      S.run = {
        crew: s.crew, startedAt: Number.isFinite(st) ? st : Date.now(), llmTokens: 0, lastEventAt: Date.now(), participants: new Set(),
        runId: s.run_id || '', mode: S.runModes.get(s.run_id) || '',
      };
      dirty.rooms = true;
    } else if (!s.busy && S.run) {
      S.lastRun = { crew: S.run.crew, result: s.status === 'failed' ? 'failed' : s.status === 'completed' ? 'completed' : 'unknown', elapsed: null, error: s.error || '' };
      S.run = null;
      resetAgents(false);
      dirty.rooms = true;
    }
  }
  renderQueue();
  if (!S.busy && !S.queued) document.querySelectorAll('#crew-buttons button.queued').forEach(b => b.classList.remove('queued'));
  dirty.header = true;
  renderDirty();
  clearTimeout(statusTimer);
  // 실행 중에는 진행 표시가 늦지 않게 자주 묻는다
  statusTimer = setTimeout(refreshStatus, S.busy ? 2000 : S.queued ? 5000 : 30000);
}

// 중앙 상단 진행 표시. '진행중'은 서버가 실제 진행 증거를 본 경우(active)에만 쓴다.
// 서버에 닿지 않거나 판정이 오래되면(PROGRESS_STALE_MS) 확인할 수 없으므로 숨긴다(연결 상태는 상단바와 배너가 알린다).
const PROGRESS_STALE_MS = 8000;
const PROGRESS_LABEL = { active: '진행중', waiting: '응답 대기', stalled: '멈춤' };
function renderProgress() {
  const el = $('progress-pop');
  const st = S.progress?.state || 'idle';
  const fresh = S.progressAt && Date.now() - S.progressAt < PROGRESS_STALE_MS;
  if (st === 'idle' || conn.state !== 'open' || !fresh) { el.hidden = true; return; }
  const prev = el.dataset.state;
  el.hidden = false;
  el.dataset.state = st;
  $('pp-label').textContent = PROGRESS_LABEL[st] || st;
  $('pp-crew').textContent = S.progressCrew || '';
  $('pp-reason').textContent = st === 'active' ? '' : (S.progress.reason || '');
  $('pp-time').textContent = S.progressStart && Number.isFinite(S.progressStart) ? dur((Date.now() - S.progressStart) / 1000) : '';
  const left = leftMin();
  $('pp-left').textContent = left != null ? `남은 시간 ${left}분` : '';
  if (prev && prev !== st && st === 'stalled') announce(`멈춤: ${S.progress.reason || ''}`);
}

// 대기열 — 안건과 순서. 방이 하나라 뒤에 온 실행은 여기서 차례를 기다린다.
const QUEUE_SHOW = 5;
function renderQueue() {
  const box = $('queue-pop');
  const w = S.waiting;
  if (!w.length) { box.hidden = true; return; }
  box.hidden = false;
  $('qp-n').textContent = String(w.length);
  $('qp-list').innerHTML = w.slice(0, QUEUE_SHOW).map((it, i) =>
    `<li><span class="qp-no num">${i + 1}</span><span class="qp-agenda" title="${esc(it.run_id || '')}">${esc(it.agenda || it.run_id || '이름 없는 실행')}</span></li>`).join('')
    + (w.length > QUEUE_SHOW ? `<li class="qp-more">외 ${w.length - QUEUE_SHOW}건</li>` : '');
}

// ── 연결 ──
const conn = { ws: null, gen: 0, attempt: 0, retryAt: 0, retryTimer: null, state: 'connecting', pending: null, syncing: false };
const RETRY = [1, 2, 4, 8, 15];

function setConn(state, detail = '') {
  const prev = conn.state;
  conn.state = state;
  const el = $('conn');
  el.dataset.state = state;
  const text = { connecting: '연결 중', syncing: '불러오는 중', open: '실시간 연결됨', retry: '연결 끊김' }[state];
  $('conn-text').textContent = text;
  // 배너는 한 번이라도 끊긴 뒤에만 띄운다 (첫 접속 중에는 상단 표시만)
  const banner = $('conn-banner');
  if (state === 'open') {
    banner.hidden = true;
  } else if (state === 'retry' || conn.attempt > 0) {
    banner.hidden = false;
    $('conn-banner-text').textContent = state === 'retry' ? detail : '다시 연결하는 중입니다.';
  }
  if (prev !== state) {
    if (state === 'retry' && prev === 'open') announce('실시간 연결이 끊겼습니다');
    if (state === 'open' && conn.attempt > 0) announce('다시 연결되었습니다');
  }
  renderProgress();  // 연결이 열리면 이미 받아 둔 판정을 바로 보인다(다음 조회까지 기다리지 않는다)
}

function connect() {
  clearTimeout(conn.retryTimer);
  if (conn.ws) { conn.ws.onclose = null; try { conn.ws.close(); } catch (_) {} }
  const gen = ++conn.gen;
  setConn('connecting');
  const proto = location.protocol === 'https:' ? 'wss' : 'ws';
  const ws = new WebSocket(`${proto}://${location.host}/ws/office`);
  conn.ws = ws;
  conn.pending = [];
  conn.syncing = true;

  ws.onopen = async () => {
    if (gen !== conn.gen) return;
    setConn('syncing');
    try {
      await resync(gen);
    } catch (_) {
      if (gen === conn.gen) ws.close();
      return;
    }
    if (gen !== conn.gen) return;
    setConn('open');
    conn.attempt = 0;
    refreshHuman();
  };
  ws.onmessage = (e) => {
    if (gen !== conn.gen) return;
    if (conn.syncing) { conn.pending.push(e.data); return; }
    sync.seq++;
    ingestLine(e.data);
  };
  ws.onerror = () => { try { ws.close(); } catch (_) {} };
  ws.onclose = () => {
    if (gen !== conn.gen) return;
    conn.syncing = false;
    scheduleReconnect();
  };
}

async function resync(gen) {
  const r = await getJSON(`/api/events?since=${sync.seq}&epoch=${encodeURIComponent(sync.epoch || '')}`);
  if (gen !== conn.gen) return;
  const first = sync.epoch === null;
  if (!first && (r.reset || r.truncated)) {
    hardReset();
    replay(r.lines);
    systemNote(r.reset
      ? '서버가 다시 시작되어 화면을 새로 그렸습니다.'
      : `연결이 끊긴 사이 이벤트가 많아 최근 ${r.lines.length.toLocaleString()}개로 화면을 다시 그렸습니다.`);
  } else {
    // 놓친 줄을 묶어서 한 번에 적용 (첫 접속이면 새로고침 전 화면 복원)
    if (r.lines.length) replay(r.lines);
    if (!first && r.lines.length) systemNote(`다시 연결되었습니다. 끊긴 동안의 이벤트 ${r.lines.length.toLocaleString()}개를 불러왔습니다.`);
  }
  sync.seq = r.seq;
  sync.epoch = r.epoch;
  // 구독 뒤·조회 전에 들어온 줄은 양쪽에 다 있다. 조회 결과에 있던 줄은 버린다.
  const seen = new Set(r.lines);
  const pending = conn.pending;
  conn.pending = [];
  conn.syncing = false;
  for (const line of pending) {
    if (seen.has(line)) continue;
    sync.seq++;
    ingestLine(line);
  }
  await refreshStatus({ reconcile: true });
}

function scheduleReconnect() {
  const delay = RETRY[Math.min(conn.attempt, RETRY.length - 1)] * 1000 + Math.random() * 400;
  conn.attempt++;
  conn.retryAt = Date.now() + delay;
  updateRetryText();
  clearTimeout(conn.retryTimer);
  conn.retryTimer = setTimeout(connect, delay);
}

function updateRetryText() {
  const left = Math.max(0, Math.ceil((conn.retryAt - Date.now()) / 1000));
  setConn('retry', `실시간 연결이 끊겼습니다. ${left}초 뒤 다시 연결합니다 (${conn.attempt}번째 시도). 지시 보내기와 확인함은 그대로 쓸 수 있습니다.`);
}

function hardReset() {
  clearMessages();
  S.run = null; S.lastRun = null; S.tokens = 0; S.errors = 0; S.lastActive = null;
  for (const a of S.agents.values()) {
    a.stats = { started: 0, done: 0, tokens: 0, errors: 0 };
    a.history = []; a.lastText = ''; a.lastLine = ''; a.task = ''; a.tool = '';
    setStatus(a, 'idle', false);
  }
  S.reviews.clear();
  lastMaxTok = -1;
  dirty.header = true;
}

// ── 내 할 일 (사람 확인 항목, 문서 승인, 자체 확정 내역, 조치할 오류) ──
const KIND_LABEL = {
  target: '대상 확인', task: '작업 확인', workspace: '워크스페이스 확인', doc_location: '문서 위치',
  assignment: '부서 배정', decision: '결정 컨펌', direction: '방향성 확인', error: '오류 조치',
};

function todoCount() {
  return S.human.pending.length + S.reviews.size + S.health.length;
}

let humanTimer = null;
function scheduleHumanRefresh(delay = 250) {
  clearTimeout(humanTimer);
  humanTimer = setTimeout(refreshHuman, delay);
}

async function refreshHuman() {
  let data;
  try {
    data = await getJSON('/api/human');
  } catch (_) {
    // 사람 확인 API가 없거나 실패하면 승인 문서만이라도 보인다
    try { data = { pending: S.human.pending, self_confirmed: S.human.self, reviews: await getJSON('/api/review') }; } catch (_) { return; }
  }
  S.human.pending = Array.isArray(data.pending) ? data.pending : [];
  S.human.self = Array.isArray(data.self_confirmed) ? data.self_confirmed : [];
  S.reviews.clear();
  for (const it of data.reviews || []) S.reviews.set(it.run_id, it);
  dirty.header = true;
  renderTodo();
  renderDirty();
}

let todoQueued = false;
function renderTodoSoon() {
  if (todoQueued) return;
  todoQueued = true;
  requestAnimationFrame(() => { todoQueued = false; renderTodo(); dirty.header = true; renderDirty(); });
}

function refHTML(r) {
  r = String(r ?? '');
  return /^https?:\/\//.test(r)
    ? `<a href="${esc(r)}" target="_blank" rel="noopener noreferrer">${esc(r)}</a>`
    : `<code>${esc(r)}</code>`;
}

function whenText(v) {
  if (!v) return '';
  const ms = typeof v === 'number' ? v : Date.parse(String(v).slice(0, 23));
  if (!Number.isFinite(ms)) return String(v);
  const d = new Date(ms);
  const p = n => String(n).padStart(2, '0');
  return `${d.getMonth() + 1}/${d.getDate()} ${p(d.getHours())}:${p(d.getMinutes())}`;
}

function humanCardHTML(it) {
  const opts = (it.options || []).map(o =>
    `<button type="button" data-human-choice="${esc(o.key)}">${esc(o.label || o.key)}</button>`).join('');
  const refs = (it.refs || []).filter(Boolean).map(r => `<li>${refHTML(r)}</li>`).join('');
  return `<article class="todo-card" data-human-id="${esc(it.id)}" data-kind="${esc(it.kind || '')}">
    <div class="tc-head">
      <span class="tc-kind">${esc(KIND_LABEL[it.kind] || it.kind || '확인')}</span>
      ${it.workspace ? `<span class="ws-badge">${esc(it.workspace)}</span>` : ''}
      <time class="num">${esc(whenText(it.created_at))}</time>
    </div>
    <p class="tc-title">${esc(it.title || '제목 없는 확인 항목')}</p>
    ${it.why ? `<p class="tc-why">${esc(it.why)}</p>` : ''}
    ${refs ? `<div class="tc-refs"><span>근거</span><ul>${refs}</ul></div>` : ''}
    ${it.run_id || it.task_id ? `<p class="tc-room">${it.run_id ? `방 <code>${esc(it.run_id)}</code>` : ''}${it.task_id ? ` 작업 <code>${esc(it.task_id)}</code>` : ''}</p>` : ''}
    ${(it.options || []).some(o => o.key === 'free')
      ? `<label class="tc-note"><span>메모</span><input type="text" data-human-note maxlength="500"
           placeholder="수정이나 직접 결정은 여기에 적고 해당 버튼을 누릅니다"></label>` : ''}
    <div class="rc-actions">${opts || '<span class="empty">선택지가 없습니다.</span>'}</div>
    <p class="rc-result" role="status"></p>
  </article>`;
}

function healthCardHTML(h) {
  return `<article class="todo-card" data-health-id="${esc(h.id)}" data-kind="error">
    <div class="tc-head"><span class="tc-kind">점검 경고</span><time class="num">${esc(whenText(h.t))}</time></div>
    <p class="tc-why">${esc(h.text)}</p>
    <div class="rc-actions"><button type="button" data-health-dismiss>조치했음</button></div>
  </article>`;
}

function selfRowHTML(rec) {
  return `<li class="sc-row" data-self-id="${esc(rec.id)}">
    <div class="sc-main">
      <span class="sc-what">${esc(rec.what || KIND_LABEL[rec.kind] || rec.kind || '')}</span>
      <b class="sc-value">${esc(rec.value ?? '')}</b>
      ${rec.overridden ? '<span class="sc-tag">사람이 바꿈</span>' : ''}
    </div>
    ${rec.basis ? `<p class="sc-basis">근거: ${esc(rec.basis)}</p>` : ''}
    <p class="sc-meta">${esc(rec.by || '')}${rec.workspace ? ` · ${esc(rec.workspace)}` : ''}${rec.run_id ? ` · 방 <code>${esc(rec.run_id)}</code>` : ''} · <time class="num">${esc(whenText(rec.at))}</time>
      <button type="button" class="sc-change" data-self-change aria-expanded="false">바꾸기</button></p>
    <form class="sc-form" data-self-form hidden>
      <label class="sr-only" for="sc-in-${esc(rec.id)}">새 값</label>
      <input id="sc-in-${esc(rec.id)}" name="value" type="text" placeholder="새 값" value="${esc(rec.value ?? '')}">
      <button type="submit" class="primary">사람 결정으로 바꾸기</button>
      <button type="button" data-self-cancel>취소</button>
      <p class="rc-result" role="status"></p>
    </form>
  </li>`;
}

function renderTodo() {
  const hl = $('human-list');
  const cards = [...S.health.map(healthCardHTML), ...S.human.pending.map(humanCardHTML)];
  hl.innerHTML = cards.length ? cards.join('') : '<p class="empty">지금 정할 일이 없습니다. 에이전트가 사람 판단이 필요한 것을 만나면 여기에 올라옵니다.</p>';

  const rl = $('review-list');
  rl.innerHTML = S.reviews.size
    ? [...S.reviews.values()].map(it =>
      `<section class="review-item">${it.date ? `<p class="ri-date num">${esc(it.date)}</p>` : ''}${reviewCardHTML(it)}</section>`).join('')
    : '<p class="empty">승인을 기다리는 문서가 없습니다. 여러 명을 불러 회의를 열면 끝난 뒤 회의록과 결정사항 초안이 여기에 올라옵니다.</p>';

  // 바꾸는 중인 입력은 지우지 않는다 — 다른 이벤트로 목록이 다시 그려져도 입력이 남게
  const editing = document.activeElement?.closest?.('[data-self-id]')?.dataset.selfId;
  const sl = $('self-list');
  if (editing && sl.contains(document.activeElement)) return;
  sl.innerHTML = S.human.self.length
    ? S.human.self.map(selfRowHTML).join('')
    : '<li class="empty">아직 자체 확정한 것이 없습니다.</li>';
}

async function onHumanChoice(btn) {
  const card = btn.closest('[data-human-id]');
  const id = card?.dataset.humanId;
  if (!id) return;
  const buttons = card.querySelectorAll('button');
  const result = card.querySelector('.rc-result');
  const noteEl = card.querySelector('[data-human-note]');
  const note = noteEl ? noteEl.value.trim() : '';
  if (btn.dataset.humanChoice === 'free' && !note) {
    result.textContent = '메모 칸에 내용을 적은 뒤 다시 누르세요.';
    noteEl?.focus();
    return;
  }
  buttons.forEach(b => { b.disabled = true; });
  btn.setAttribute('aria-busy', 'true');
  result.textContent = '보내는 중';
  try {
    const data = await getJSON(`/api/human/${encodeURIComponent(id)}`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ choice: btn.dataset.humanChoice, note }),
    });
    if (data.error || data.ok === false) {
      result.textContent = `처리하지 못했습니다. ${data.error || '원인 미상'}. 다시 시도할 수 있습니다.`;
      buttons.forEach(b => { b.disabled = false; });
    } else {
      toast(`${btn.textContent}(으)로 정했습니다.`);
    }
  } catch (e) {
    result.textContent = `처리하지 못했습니다. ${e.message}. 다시 시도할 수 있습니다.`;
    buttons.forEach(b => { b.disabled = false; });
  } finally {
    btn.removeAttribute('aria-busy');
    refreshHuman();
  }
}

async function onSelfOverride(form) {
  const row = form.closest('[data-self-id]');
  const rec = S.human.self.find(r => r.id === row?.dataset.selfId);
  if (!rec) return;
  const value = form.elements.value.value.trim();
  const result = form.querySelector('.rc-result');
  if (!value) { result.textContent = '새 값을 입력해 주세요.'; return; }
  const buttons = form.querySelectorAll('button');
  buttons.forEach(b => { b.disabled = true; });
  result.textContent = '보내는 중';
  try {
    const data = await getJSON('/api/human-override', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ workspace: rec.workspace || '', ref: rec.id, value, note: '' }),
    });
    if (data.error || data.ok === false) {
      result.textContent = `바꾸지 못했습니다. ${data.error || '원인 미상'}.`;
      buttons.forEach(b => { b.disabled = false; });
      return;
    }
    toast('사람 결정으로 바꿨습니다.');
    document.activeElement?.blur();   // 입력 중이면 renderTodo가 목록을 지키므로 초점을 놓고 다시 그린다
    refreshHuman();
  } catch (e) {
    result.textContent = `바꾸지 못했습니다. ${e.message}.`;
    buttons.forEach(b => { b.disabled = false; });
  }
}

function toggleSelfForm(row, open) {
  const form = row.querySelector('[data-self-form]');
  const btn = row.querySelector('[data-self-change]');
  form.hidden = !open;
  btn.setAttribute('aria-expanded', String(open));
  if (open) { const inp = form.elements.value; inp.focus(); inp.select(); } else btn.focus();
}

function wireTodo() {
  const panel = $('todo-panel');
  panel.addEventListener('click', (e) => {
    const choice = e.target.closest('[data-human-choice]');
    if (choice) return onHumanChoice(choice);
    const dismiss = e.target.closest('[data-health-dismiss]');
    if (dismiss) {
      const id = dismiss.closest('[data-health-id]')?.dataset.healthId;
      S.health = S.health.filter(h => h.id !== id);
      renderTodo(); dirty.header = true; renderDirty();
      return;
    }
    const row = e.target.closest('[data-self-id]');
    if (row && e.target.closest('[data-self-change]')) return toggleSelfForm(row, row.querySelector('[data-self-form]').hidden);
    if (row && e.target.closest('[data-self-cancel]')) return toggleSelfForm(row, false);
  });
  panel.addEventListener('submit', (e) => {
    const form = e.target.closest('[data-self-form]');
    if (!form) return;
    e.preventDefault();
    onSelfOverride(form);
  });
  panel.addEventListener('keydown', (e) => {
    const form = e.target.closest?.('[data-self-form]');
    if (form && e.key === 'Escape') { e.preventDefault(); toggleSelfForm(form.closest('[data-self-id]'), false); }
  });
}

// ── 탭 ──
function setTab(tab, { focus = false } = {}) {
  ui.tab = tab === 'talk' ? 'talk' : 'todo';
  const talk = ui.tab === 'talk';
  for (const [id, on] of [['tab-todo', !talk], ['tab-talk', talk]]) {
    const b = $(id);
    b.setAttribute('aria-selected', String(on));
    b.tabIndex = on ? 0 : -1;
  }
  $('todo-panel').hidden = talk;
  $('talk-panel').hidden = !talk;
  if (talk && ui.atBottom) scrollToBottom();
  if (!talk) refreshHuman();
  if (focus) $(talk ? 'tab-talk' : 'tab-todo').focus();
}

function wireTabs() {
  const tabs = [$('tab-todo'), $('tab-talk')];
  tabs.forEach((b, i) => {
    b.addEventListener('click', () => setTab(i ? 'talk' : 'todo'));
    b.addEventListener('keydown', (e) => {
      if (e.key !== 'ArrowLeft' && e.key !== 'ArrowRight') return;
      e.preventDefault();
      setTab(i ? 'todo' : 'talk', { focus: true });
    });
  });
}

// ── 방 고르기 (지난 실행) ──
const MAX_RUNS = 40;
function noteRun(runId, label) {
  if (!runId) return;
  const had = S.runs.has(runId);
  if (had && (!label || S.runs.get(runId))) return;
  S.runs.set(runId, label || S.runs.get(runId) || '');
  if (S.runs.size > MAX_RUNS) {
    const old = S.runs.keys().next().value;
    if (old !== ui.runFilter) S.runs.delete(old);
  }
  runsDirty = true;
}
let runsDirty = false;
function renderRunSelect() {
  if (!runsDirty) return;
  runsDirty = false;
  const sel = $('run-select');
  const opts = ['<option value="">전체</option>'];
  // 최근 것이 위로 오게
  for (const [id, label] of [...S.runs.entries()].reverse()) {
    opts.push(`<option value="${esc(id)}">${esc(label ? `${label.slice(0, 40)} (${id.slice(-6)})` : id)}</option>`);
  }
  sel.innerHTML = opts.join('');
  sel.value = S.runs.has(ui.runFilter) ? ui.runFilter : '';
}

function setRunFilter(runId) {
  ui.runFilter = runId || '';
  let style = $('run-filter-style');
  if (!style) { style = document.createElement('style'); style.id = 'run-filter-style'; document.head.appendChild(style); }
  style.textContent = ui.runFilter
    ? `#msg-list > li:not([data-run="${ui.runFilter.replace(/["\\]/g, '\\$&')}"]) { display: none; }`
    : '';
  scrollToBottom();
}

function markReviewDone(runId, text) {
  document.querySelectorAll(`.review-card[data-run-id="${CSS.escape(runId)}"]`).forEach(card => {
    card.dataset.done = '1';
    card.querySelector('.rc-actions')?.remove();
    const r = card.querySelector('.rc-result');
    if (r) r.textContent = text;
  });
}

async function onReviewAction(btn) {
  const card = btn.closest('.review-card');
  const runId = card?.dataset.runId;
  if (!runId) return;
  const action = btn.dataset.review;
  if (action === 'preview') return openPreview(runId, btn);

  if (action === 'reject' && btn.dataset.confirm !== '1') {
    // 반려는 초안 파일을 지운다 — 한 번 더 눌러야 실행한다
    btn.dataset.confirm = '1';
    btn.textContent = '한 번 더 누르면 초안을 지웁니다';
    setTimeout(() => { if (btn.isConnected) { btn.dataset.confirm = ''; btn.textContent = '반려'; } }, 5000);
    return;
  }
  const buttons = document.querySelectorAll(`.review-card[data-run-id="${CSS.escape(runId)}"] button`);
  buttons.forEach(b => { b.disabled = true; });
  btn.setAttribute('aria-busy', 'true');
  const result = card.querySelector('.rc-result');
  if (result) result.textContent = action === 'approve' ? '승인하는 중' : '반려하는 중';
  try {
    const data = await getJSON(`/api/review/${encodeURIComponent(runId)}/${action}`, { method: 'POST' });
    if (data.ok) {
      S.reviews.delete(runId);
      let msg = '반려했습니다. 초안을 지웠습니다.';
      if (action === 'approve') {
        const notes = (data.results || []).map(r => `${r.title}: ${r.error ? '노션 기록 실패 — ' + r.error : r.result}`).join(' / ');
        msg = data.notion_ok === false
          ? `승인했습니다. 노션 기록 일부가 실패했습니다(POST /api/review/${runId}/republish로 다시 시도). ${notes}`
          : `승인했습니다. ${notes}`;
      }
      markReviewDone(runId, msg);
      toast(action === 'approve' ? (data.notion_ok === false ? '승인했지만 노션 기록이 실패했습니다.' : '승인하고 노션에 기록했습니다.') : '반려했습니다.');
    } else {
      const why = data.error || (data.results || []).filter(r => r.error).map(r => `${r.title}: ${r.error}`).join(', ') || '원인 미상';
      document.querySelectorAll(`.review-card[data-run-id="${CSS.escape(runId)}"] .rc-result`).forEach(r => { r.textContent = `처리하지 못했습니다. ${why}. 다시 시도할 수 있습니다.`; });
      buttons.forEach(b => { b.disabled = false; });
    }
  } catch (e) {
    if (result) result.textContent = `처리하지 못했습니다. ${e.message}. 다시 시도할 수 있습니다.`;
    buttons.forEach(b => { b.disabled = false; });
  } finally {
    btn.removeAttribute('aria-busy');
    dirty.header = true;
    renderDirty();
    // 결과 문구를 잠시 보인 뒤 목록을 서버 기준으로 다시 그린다
    setTimeout(refreshHuman, 2500);
  }
}

async function openPreview(runId, opener) {
  const body = $('preview-body');
  body.innerHTML = '<p class="empty">불러오는 중</p>';
  openDialog('preview-dialog', opener);
  try {
    const data = await getJSON(`/api/review/${encodeURIComponent(runId)}`);
    if (data.error) { body.innerHTML = `<p class="empty">${esc(data.error)}</p>`; return; }
    $('preview-title').textContent = data.agenda || '미리보기';
    body.innerHTML = (data.docs || []).map(d =>
      `<section class="doc"><h3>${esc(d.title)}</h3><pre>${esc(cap(d.content || '').text)}</pre></section>`).join('')
      || '<p class="empty">문서가 없습니다.</p>';
  } catch (e) {
    body.innerHTML = `<p class="empty">불러오지 못했습니다. ${esc(e.message)}</p>`;
  }
}

// ── 대화상자 ──
const openers = new Map();
function openDialog(id, opener) {
  const d = $(id);
  openers.set(id, opener || document.activeElement);
  if (!d.open) d.showModal();
}
function wireDialogs() {
  document.querySelectorAll('dialog').forEach(d => {
    d.addEventListener('click', (e) => {
      if (e.target === d || e.target.closest('[data-close]')) d.close();
    });
    d.addEventListener('close', () => {
      const o = openers.get(d.id);
      if (o && o.isConnected) o.focus();
    });
  });
}

function openAgent(a, opener) {
  $('agent-title').textContent = a.short;
  const goal = a.meta.goal ? String(a.meta.goal).trim() : '';
  const hist = a.history.slice(-8).reverse().map(h =>
    `<li><time class="num">${clock(h.t)}</time><div class="m-text clamped" style="--lines:4">${esc(h.text)}</div></li>`).join('');
  $('agent-body').innerHTML = `
    <div class="ap-head">
      <span class="ag-disc big" data-st="${a.status}">${esc(initials(a.role))}<i class="st-glyph" data-st="${a.status}"></i></span>
      <div>
        <p class="ap-role">${esc(a.role)}</p>
        <p class="ap-sub">${esc(a.crew || '')}${a.id ? ` <code>@${esc(a.id)}</code>` : ''}</p>
      </div>
    </div>
    <dl class="ap-stats">
      <div><dt>상태</dt><dd>${STATUS_LABEL[a.status]}</dd></div>
      <div><dt>완료한 차례</dt><dd class="num">${a.stats.done}/${a.stats.started}</dd></div>
      <div><dt>토큰</dt><dd class="num">${a.stats.tokens.toLocaleString()}</dd></div>
      <div><dt>오류</dt><dd class="num">${a.stats.errors}</dd></div>
    </dl>
    ${a.task && a.status !== 'idle' ? `<h3>지금 하는 일</h3><p class="ap-p">${esc(a.task)}</p>` : ''}
    ${goal ? `<h3>맡은 일</h3><p class="ap-p">${esc(goal)}</p>` : ''}
    <h3>최근 발언</h3>
    ${hist ? `<ol class="ap-hist">${hist}</ol>` : '<p class="empty">아직 발언이 없습니다.</p>'}
    <div class="ap-actions">
      ${a.meta.agent_id ? '<button type="button" class="primary" data-ap="mention">이 사람에게 지시하기</button>' : ''}
      <button type="button" data-ap="filter">메신저에서 이 사람만 보기</button>
    </div>`;
  $('agent-body').querySelector('[data-ap="mention"]')?.addEventListener('click', () => {
    $('agent-dialog').close();
    insertMention(a.meta.agent_id);
  });
  $('agent-body').querySelector('[data-ap="filter"]').addEventListener('click', () => {
    $('agent-dialog').close();
    setTab('talk');
    setAgentFilter(a.role, a.short);
  });
  openDialog('agent-dialog', opener);
}

// ── 메신저 필터·스크롤 ──
function setFilter(f) {
  ui.filter = f;
  $('msg-list').dataset.filter = f;
  document.querySelectorAll('.filters [role="radio"]').forEach(b => {
    const on = b.dataset.filter === f;
    b.setAttribute('aria-checked', String(on));
    b.tabIndex = on ? 0 : -1;
  });
  scrollToBottom();
}

function setAgentFilter(role, label) {
  ui.agentFilter = role;
  let style = $('agent-filter-style');
  if (!style) { style = document.createElement('style'); style.id = 'agent-filter-style'; document.head.appendChild(style); }
  if (role) {
    const v = role.replace(/["\\]/g, '\\$&');
    style.textContent = `#msg-list > li:not([data-agent="${v}"]) { display: none; }`;
    $('agent-filter-text').textContent = `${label}의 메시지만 보는 중`;
    $('agent-filter').hidden = false;
  } else {
    style.textContent = '';
    $('agent-filter').hidden = true;
  }
  scrollToBottom();
}

function scrollToBottom() {
  const s = $('msg-scroll');
  s.scrollTop = s.scrollHeight;
  ui.atBottom = true;
  ui.unread = 0;
  $('new-msgs').hidden = true;
}

function wireMessenger() {
  const s = $('msg-scroll');
  s.addEventListener('scroll', () => {
    ui.atBottom = s.scrollHeight - s.scrollTop - s.clientHeight < 48;
    if (ui.atBottom) { ui.unread = 0; $('new-msgs').hidden = true; }
  }, { passive: true });
  $('new-msgs').addEventListener('click', scrollToBottom);

  // 필터: 라디오 그룹 — 방향키로 이동
  const radios = [...document.querySelectorAll('.filters [role="radio"]')];
  radios.forEach((b, i) => {
    b.tabIndex = i === 0 ? 0 : -1;
    b.addEventListener('click', () => setFilter(b.dataset.filter));
    b.addEventListener('keydown', (e) => {
      const d = e.key === 'ArrowRight' || e.key === 'ArrowDown' ? 1 : e.key === 'ArrowLeft' || e.key === 'ArrowUp' ? -1 : 0;
      if (!d) return;
      e.preventDefault();
      const n = radios[(i + d + radios.length) % radios.length];
      setFilter(n.dataset.filter);
      n.focus();
    });
  });
  $('agent-filter-clear').addEventListener('click', () => setAgentFilter(null));

  // 펼치기·확인함 버튼 — 메시지가 계속 생기므로 위임으로 처리한다
  document.addEventListener('click', (e) => {
    const more = e.target.closest('[data-expand]');
    if (more) {
      const text = more.previousElementSibling;
      const clamped = text.classList.toggle('clamped');
      more.setAttribute('aria-expanded', String(!clamped));
      more.textContent = clamped ? more.dataset.label : '접기';
      return;
    }
    const rv = e.target.closest('[data-review]');
    if (rv) { onReviewAction(rv); return; }
    if (e.target.closest('[data-goto-todo]')) setTab('todo', { focus: true });
  });
  $('run-select').addEventListener('change', (e) => setRunFilter(e.target.value));

  $('font-down').addEventListener('click', () => changeFont(-1));
  $('font-up').addEventListener('click', () => changeFont(1));
}

function changeFont(delta) {
  const cur = parseInt(getComputedStyle(document.documentElement).getPropertyValue('--msg-size'), 10) || 14;
  const next = Math.max(12, Math.min(20, cur + delta));
  document.documentElement.style.setProperty('--msg-size', next + 'px');
  try { localStorage.setItem('msgFont', String(next)); } catch (_) {}
}

// ── 지시 입력 ──
const mention = { open: false, items: [], sel: 0, start: -1 };
const MENTION_RE = /@([a-zA-Z0-9-]*)$/;
// 사람이 아닌 멘션 — 디자인 회의 패널, 진행 중 회의에 의견 보내기 (src/gui/dispatch.py)
const SPECIAL_MENTIONS = [
  { agent_id: 'design', role: '디자인 회의', special: '프론트, PM, PjM, 백엔드, QA와 서기가 라운드로 논의' },
  { agent_id: 'meeting', role: '회의에 의견 보내기', special: '진행 중인 회의의 다음 라운드에 반영' },
];

function wireComposer() {
  const form = $('composer');
  const input = $('composer-input');
  form.addEventListener('submit', (e) => { e.preventDefault(); sendMessage(); });
  input.addEventListener('keydown', (e) => {
    if (mention.open && handleMentionKey(e)) return;
    if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) { e.preventDefault(); sendMessage(); }
  });
  input.addEventListener('input', () => { autosize(); updateMention(); });
  input.addEventListener('click', updateMention);
  input.addEventListener('blur', () => setTimeout(closeMention, 120));
}

function autosize() {
  const input = $('composer-input');
  input.style.height = 'auto';
  input.style.height = Math.min(input.scrollHeight, 168) + 'px';
}

let sending = false;
async function sendMessage() {
  if (sending) return;
  const input = $('composer-input');
  const btn = $('composer-send');
  const note = $('composer-note');
  const text = input.value.trim();
  if (!text) { note.dataset.kind = 'ask'; note.textContent = '지시 내용을 입력해 주세요.'; return; }
  sending = true;
  btn.disabled = true;
  btn.textContent = '보내는 중';
  note.dataset.kind = '';
  note.textContent = '담당자를 정하는 중입니다.';
  input.value = '';
  autosize();
  try {
    const data = await getJSON('/api/message', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ text }),
    });
    if (data.ask) {
      input.value = text;   // 되물었으면 원문을 돌려놓아 고쳐 보내게 한다
      autosize();
      note.dataset.kind = 'ask';
      note.textContent = data.human ? `${data.ask} 내 할 일 탭에서 정해 주세요.` : `${data.ask} 지시를 고쳐서 다시 보내 주세요.`;
      if (data.human) scheduleHumanRefresh();
    } else {
      note.dataset.kind = 'ok';
      note.textContent = `${data.mode === '회의' || (data.agents || []).length >= 2 ? '회의로' : '작업으로'} 접수했습니다: ${data.agenda || ''}${S.busy ? '. 앞선 실행이 끝나면 시작합니다.' : ''}`;
      scrollToBottom();
    }
  } catch (e) {
    input.value = text;
    autosize();
    note.dataset.kind = 'error';
    note.textContent = `보내지 못했습니다. ${e.message}. 내용은 입력창에 그대로 두었습니다.`;
  } finally {
    sending = false;
    btn.disabled = false;
    btn.textContent = '보내기';
    input.focus();
    scheduleStatusRefresh(200);
  }
}

function insertMention(agentId) {
  const input = $('composer-input');
  const v = input.value;
  const add = `@${agentId} `;
  input.value = v && !/\s$/.test(v) ? `${v} ${add}` : v + add;
  autosize();
  input.focus();
  input.setSelectionRange(input.value.length, input.value.length);
}

function updateMention() {
  const input = $('composer-input');
  const m = MENTION_RE.exec(input.value.slice(0, input.selectionStart));
  if (!m) return closeMention();
  const q = m[1].toLowerCase();
  mention.items = [...SPECIAL_MENTIONS, ...S.roster].filter(a => !q || a.agent_id.toLowerCase().includes(q) || (a.role || '').toLowerCase().includes(q));
  if (!mention.items.length) return closeMention();
  mention.open = true;
  mention.sel = 0;
  mention.start = input.selectionStart - m[0].length;
  renderMention();
}

function renderMention() {
  const pop = $('mention-pop');
  pop.innerHTML = mention.items.map((a, i) => {
    const ag = S.agents.get(a.role);
    const st = ag ? ag.status : 'idle';
    return `<div class="mp-item${a.special ? ' special' : ''}" role="option" id="mp-${i}" aria-selected="${i === mention.sel}" data-i="${i}">
      <span class="ag-disc sm" data-st="${st}">${a.special ? '◇' : esc(initials(a.role || a.agent_id))}</span>
      <span class="mp-text"><span class="mp-role">${esc(shortName(a.role || a.agent_id))}</span><code>@${esc(a.agent_id)}</code></span>
      <span class="mp-st">${a.special ? esc(a.special) : STATUS_LABEL[st]}</span>
      ${a.writer ? '<span class="mp-writer">파일 쓰기 가능</span>' : ''}
    </div>`;
  }).join('');
  pop.hidden = false;
  const input = $('composer-input');
  input.setAttribute('aria-expanded', 'true');
  input.setAttribute('aria-activedescendant', `mp-${mention.sel}`);
  pop.querySelectorAll('.mp-item').forEach(it => it.addEventListener('mousedown', (e) => { e.preventDefault(); pickMention(Number(it.dataset.i)); }));
  pop.querySelector(`#mp-${mention.sel}`)?.scrollIntoView({ block: 'nearest' });
}

function handleMentionKey(e) {
  if (e.isComposing) return false;
  if (e.key === 'ArrowDown') mention.sel = (mention.sel + 1) % mention.items.length;
  else if (e.key === 'ArrowUp') mention.sel = (mention.sel - 1 + mention.items.length) % mention.items.length;
  else if (e.key === 'Enter' || e.key === 'Tab') { pickMention(mention.sel); e.preventDefault(); return true; }
  else if (e.key === 'Escape') { closeMention(); e.preventDefault(); return true; }
  else return false;
  e.preventDefault();
  renderMention();
  return true;
}

function pickMention(i) {
  const a = mention.items[i];
  if (!a) return;
  const input = $('composer-input');
  const before = input.value.slice(0, mention.start);
  const after = input.value.slice(input.selectionStart);
  const insert = `@${a.agent_id} `;
  input.value = before + insert + after;
  const pos = before.length + insert.length;
  input.setSelectionRange(pos, pos);
  closeMention();
  input.focus();
}

function closeMention() {
  mention.open = false;
  $('mention-pop').hidden = true;
  const input = $('composer-input');
  input.setAttribute('aria-expanded', 'false');
  input.removeAttribute('aria-activedescendant');
}

// ── 크루 실행 ──
function buildCrewButtons(crews) {
  const box = $('crew-buttons');
  box.replaceChildren();
  crews.filter(c => !EXCLUDED_CREWS.includes(c.name)).forEach(c => {
    const b = document.createElement('button');
    b.type = 'button';
    b.textContent = c.name;
    b.title = c.description || '';
    b.addEventListener('click', () => runCrew(c.name, b));
    box.appendChild(b);
  });
  if (!box.children.length) box.innerHTML = '<span class="empty">실행할 수 있는 크루가 없습니다.</span>';
}

async function runCrew(name, btn) {
  btn.disabled = true;
  btn.setAttribute('aria-busy', 'true');
  try {
    const data = await getJSON(`/api/run/${encodeURIComponent(name)}`, { method: 'POST' });
    if (data.error) { toast(data.error, 'error'); return; }
    btn.classList.add('queued');
    toast(S.busy ? `${name}을(를) 대기열에 넣었습니다. 앞선 실행이 끝나면 시작합니다.` : `${name}을(를) 시작합니다.`);
    scheduleStatusRefresh(200);
  } catch (e) {
    toast(`${name}을(를) 실행하지 못했습니다. ${e.message}`, 'error');
  } finally {
    btn.disabled = false;
    btn.removeAttribute('aria-busy');
  }
}

// ── 상단바 ──
function wireTopbar() {
  $('review-btn').addEventListener('click', () => setTab('todo', { focus: true }));
  $('errors-btn').addEventListener('click', () => {
    setTab('talk');
    setAgentFilter(null);
    setFilter('error');
    $('msg-scroll').focus();
  });
  $('theme-btn').addEventListener('click', () => setTheme(!document.documentElement.classList.contains('light')));
  syncTheme();
  $('settings-btn').addEventListener('click', (e) => { syncSettings(); openDialog('settings-dialog', e.currentTarget); });
  $('reconnect-now').addEventListener('click', () => { conn.retryAt = 0; connect(); });
  window.addEventListener('online', () => { if (conn.state === 'retry') connect(); });
  document.addEventListener('visibilitychange', () => {
    if (!document.hidden && conn.state === 'retry') connect();
  });
}

function syncTheme() {
  const light = document.documentElement.classList.contains('light');
  const tb = $('theme-btn');
  tb.setAttribute('aria-pressed', String(light));
  tb.textContent = light ? '어두운 화면' : '밝은 화면';
}
function setTheme(light) {
  document.documentElement.classList.toggle('light', light);
  try { localStorage.setItem('theme', light ? 'light' : 'dark'); } catch (_) {}
  syncTheme();
  syncSettings();
}

// ── 화면 컨셉 (설정) ──
// AI: 도면 위 표식. 픽셀아트: 사람 캐릭터와 가구. 상태 기호·현황판·메신저·접근성은 같다.
const CONCEPTS = { ai: 'AI', pixel: '픽셀아트' };
function currentConcept() {
  return document.documentElement.dataset.concept === 'pixel' ? 'pixel' : 'ai';
}
function applyConcept(c, { save = true, announceIt = false } = {}) {
  c = c === 'pixel' ? 'pixel' : 'ai';
  document.documentElement.dataset.concept = c;
  if (c === 'pixel') {
    loadPixelFont();
    buildDecor($('floorplan'));
    for (const a of S.agents.values()) {
      if (!a.el.style.getPropertyValue('--sprite')) a.el.style.setProperty('--sprite', `url(${spriteFor(a.id)})`);
    }
  }
  if (save) { try { localStorage.setItem('concept', c); } catch (_) {} }
  syncSettings();
  if (announceIt) announce(`화면 컨셉을 ${CONCEPTS[c]}로 바꿨습니다`);
}
function syncSettings() {
  const c = currentConcept();
  document.querySelectorAll('input[name="concept"]').forEach(r => { r.checked = r.value === c; });
  const light = document.documentElement.classList.contains('light');
  document.querySelectorAll('input[name="theme"]').forEach(r => { r.checked = (r.value === 'light') === light; });
}
function wireSettings() {
  document.querySelectorAll('input[name="concept"]').forEach(r =>
    r.addEventListener('change', () => { if (r.checked) applyConcept(r.value, { announceIt: true }); }));
  document.querySelectorAll('input[name="theme"]').forEach(r =>
    r.addEventListener('change', () => { if (r.checked) setTheme(r.value === 'light'); }));
  const prev = $('concept-sprite');
  if (prev) prev.style.backgroundImage = `url(${spriteFor('product-manager')})`;
}

// 1초 시계 — 경과 시간, 멈춤 의심, 재연결 카운트다운
function tick() {
  if (S.run || conn.state === 'retry') renderTitleBlock();
  if (!$('progress-pop').hidden || conn.state !== 'open') renderProgress();
  if (conn.state === 'retry') updateRetryText();
}

// ── 시작 ──
async function init() {
  renderFloorplan($('floorplan'));
  if (location.search.includes('selftest')) selfCheck();
  wireDialogs();
  wireMessenger();
  wireComposer();
  wireTopbar();
  wireSettings();
  wireTabs();
  wireTodo();
  setFilter('all');
  setTab('todo');
  renderTodo();

  let agents = [], crews = [];
  try {
    [agents, crews] = await Promise.all([getJSON('/api/agents'), getJSON('/api/crews').catch(() => [])]);
  } catch (e) {
    toast(`에이전트 목록을 불러오지 못했습니다. ${e.message}. 새로고침해 보세요.`, 'error');
  }
  S.roster = agents.filter(a => a.agent_id);
  buildAgents(agents);
  applyConcept(currentConcept(), { save: false });  // 픽셀아트면 스프라이트·장식을 이때 만든다
  buildBoard();
  buildCrewButtons(crews);
  renderDirty();

  connect();   // 연결되면 복원 → 확인함 갱신까지 이어진다
  setInterval(tick, 1000);
}

init();
