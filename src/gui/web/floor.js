// 사무실 평면도 — 방·문·복도를 도면처럼 그리고, 에이전트가 복도를 따라 걸어 다니게 한다.
// 좌표는 층 전체를 100×100으로 본 비율이고, 도면(SVG)·자리·이동 경로가 전부 여기서 나온다.
// 두 벌로 두면 반드시 어긋난다.
//
//   ┌──────────┐ ┌──────────┐
//   │ 작업실    │ │ 회의실    │     문: 작업실 우하단 / 회의실 좌하단 / 라운지 좌상단
//   └──────╯ ──┘ └─╰ ───────┘
//   ━━━━━━━━━━━━━━━━━━━━━━━━━      ← 복도 (LANE_Y)
//   ┌─╮ ─────────────────────┐
//   │ 라운지                  │
//   └────────────────────────┘

export const LANE_Y = 59;
export const ZONES = {
  work:    { x: 3,  y: 4,  w: 44, h: 48, label: '작업실', door: { x: 41, y: 52 }, inside: 47, padY: 14 },
  meeting: { x: 53, y: 4,  w: 44, h: 48, label: '회의실', door: { x: 59, y: 52 }, inside: 47, padY: 14 },
  lounge:  { x: 3,  y: 66, w: 94, h: 30, label: '라운지', door: { x: 9,  y: 66 }, inside: 71, padY: 13 },
};
const CORRIDORS = [
  { x: 3,  y: 52, w: 94, h: 14 },
  { x: 47, y: 4,  w: 6,  h: 48 },
];
const DOOR_W = 6;          // 문 폭 (x 단위)
const ASPECT = 8 / 5;      // #floorplan의 가로:세로 — x 1단위가 y 1.6단위와 같은 픽셀 길이다
const SEAT = { padX: 5, colStep: 7.8, rowStep: 12 };
const seatsTaken = { work: new Set(), meeting: new Set(), lounge: new Set() };

const reduceMotion = () => matchMedia('(prefers-reduced-motion: reduce)').matches;
const SVG_NS = 'http://www.w3.org/2000/svg';

// ── 도면 ──
export function renderFloorplan(root) {
  const svg = document.createElementNS(SVG_NS, 'svg');
  svg.setAttribute('viewBox', '0 0 100 100');
  svg.setAttribute('preserveAspectRatio', 'none');
  svg.setAttribute('aria-hidden', 'true');
  svg.classList.add('plan');

  const parts = [];
  for (const c of CORRIDORS) parts.push(`<rect class="corridor" x="${c.x}" y="${c.y}" width="${c.w}" height="${c.h}"/>`);
  // 복도 중앙선 — 사람이 지나는 길을 일점쇄선으로 표시한다 (도면 관례)
  parts.push(`<line class="lane" x1="4" y1="${LANE_Y}" x2="96" y2="${LANE_Y}"/>`);

  for (const [key, z] of Object.entries(ZONES)) {
    parts.push(`<rect class="room-fill" id="fill-${key}" x="${z.x}" y="${z.y}" width="${z.w}" height="${z.h}"/>`);
    parts.push(`<path class="wall" d="${wallPath(z)}"/>`);
    parts.push(doorSymbol(key, z));
  }
  svg.innerHTML = parts.join('');
  root.prepend(svg);

  // 방 이름은 HTML로 둔다 — SVG를 non-uniform으로 늘리면 글자가 찌그러진다.
  for (const [key, z] of Object.entries(ZONES)) {
    const label = document.createElement('div');
    label.className = 'room-label';
    label.id = `label-${key}`;
    label.style.left = (z.x + 1.6) + '%';
    label.style.top = (z.y + 2.2) + '%';
    label.innerHTML = `<span class="rl-name">${z.label}</span><span class="rl-count" id="count-${key}"></span>`;
    root.appendChild(label);
  }
}

// 벽은 사각형 네 변에서 문 폭만큼을 비운 선이다.
function wallPath(z) {
  const { x, y, w, h, door } = z;
  const gapL = door.x - DOOR_W / 2, gapR = door.x + DOOR_W / 2;
  const top = y, bottom = y + h;
  const seg = (wy) => (Math.abs(door.y - wy) < 0.01
    ? `M${x},${wy} H${gapL} M${gapR},${wy} H${x + w}`
    : `M${x},${wy} H${x + w}`);
  return `${seg(top)} ${seg(bottom)} M${x},${top} V${bottom} M${x + w},${top} V${bottom}`;
}

// 문 기호: 경첩에서 방 안쪽으로 열린 문짝 + 1/4 원호 (건축 도면의 여닫이문 표기)
function doorSymbol(key, z) {
  const { door } = z;
  const hinge = door.x - DOOR_W / 2;
  const intoRoomDown = Math.abs(door.y - z.y) < 0.01;   // 위쪽 벽의 문이면 방은 아래에 있다
  const leafLen = DOOR_W * ASPECT;
  const tipY = intoRoomDown ? door.y + leafLen : door.y - leafLen;
  const sweep = intoRoomDown ? 0 : 1;
  return `<g class="door" id="door-${key}">
    <line class="door-leaf" x1="${hinge}" y1="${door.y}" x2="${hinge}" y2="${tipY}"/>
    <path class="door-swing" d="M${hinge},${tipY} A${DOOR_W},${leafLen} 0 0 ${sweep} ${door.x + DOOR_W / 2},${door.y}"/>
  </g>`;
}

export function pulseDoor(zone) {
  const el = document.getElementById(`door-${zone}`);
  if (!el) return;
  el.classList.add('open');
  setTimeout(() => el.classList.remove('open'), 700);
}

export function updateRoomCounts(agents) {
  const n = { work: 0, meeting: 0, lounge: 0 };
  for (const a of agents) if (n[a.zone] !== undefined) n[a.zone]++;
  for (const k of Object.keys(n)) {
    const el = document.getElementById(`count-${k}`);
    if (el) el.textContent = n[k] ? `${n[k]}명` : '';
  }
}

// ── 자리 ──
export function seatPos(zone, idx) {
  const z = ZONES[zone];
  const cols = Math.max(1, Math.floor((z.w - SEAT.padX) / SEAT.colStep));
  return {
    x: z.x + SEAT.padX + (idx % cols) * SEAT.colStep,
    y: z.y + z.padY + Math.floor(idx / cols) * SEAT.rowStep,
  };
}

function takeSeat(a, zone) {
  const used = seatsTaken[zone];
  let i = 0;
  while (used.has(i)) i++;
  used.add(i);
  a.seat = { zone, idx: i };
  return seatPos(zone, i);
}

function releaseSeat(a) {
  if (!a.seat) return;
  seatsTaken[a.seat.zone].delete(a.seat.idx);
  a.seat = null;
}

function setPos(a, p) {
  // 걷는 방향 — 픽셀아트 캐릭터가 가는 쪽을 보게 한다 (AI 컨셉에서는 쓰지 않는다)
  if (Math.abs(p.x - a.pos.x) > 0.3) a.el.dataset.face = p.x < a.pos.x ? 'left' : 'right';
  a.pos = { x: p.x, y: p.y };
  a.el.style.left = p.x + '%';
  a.el.style.top = p.y + '%';
}

// 순간 이동 — 첫 배치, 재접속 복원, 동작 줄이기 설정에서 쓴다.
export function placeInZone(a, zone) {
  releaseSeat(a);
  a.walkToken++;
  a.zone = a.placed = zone;
  a.el.classList.remove('walking');
  a.el.style.transition = 'none';
  setPos(a, takeSeat(a, zone));
  requestAnimationFrame(() => { a.el.style.transition = ''; });
}

export function moveToZone(a, zone, { instant = false } = {}) {
  if (a.zone === zone && !instant) return;
  if (instant || reduceMotion()) { placeInZone(a, zone); return; }
  a.zone = zone;
  releaseSeat(a);
  const seat = takeSeat(a, zone);
  const token = ++a.walkToken;
  // 여럿이 같이 불려가도 출발 시각이 제각각이어야 문 앞에서 뭉치지 않는다.
  setTimeout(() => { if (a.walkToken === token) walk(a, zone, seat, token); }, Math.random() * 1200);
}

// 경로는 전부 직각으로 꺾인다 — 사람은 벽을 뚫고 대각선으로 가지 않는다.
export function buildPath(a, to, seat) {
  const pts = [];
  const from = a.placed;
  if (from) {
    const f = ZONES[from];
    pts.push({ x: f.door.x, y: a.pos.y });
    pts.push({ x: f.door.x, y: f.inside });
    pts.push({ x: f.door.x, y: f.door.y, door: from });
    pts.push({ x: f.door.x, y: a.lane });
  } else {
    // 걷던 중 지시가 바뀐 경우 — 방금 넘은 문의 열로 돌아가야 벽을 뚫지 않는다.
    const back = a.viaDoor ? ZONES[a.viaDoor].door.x : a.pos.x;
    pts.push({ x: back, y: a.pos.y });
    pts.push({ x: back, y: a.lane });
  }
  const t = ZONES[to];
  pts.push({ x: t.door.x, y: a.lane });
  pts.push({ x: t.door.x, y: t.door.y, door: to });
  pts.push({ x: t.door.x, y: t.inside });
  pts.push({ x: t.door.x, y: seat.y });
  pts.push(seat);
  return pts;
}

const sleep = ms => new Promise(r => setTimeout(r, ms));

async function walk(a, to, seat, token) {
  const path = buildPath(a, to, seat);
  a.el.classList.add('walking');
  for (const p of path) {
    if (a.walkToken !== token) return;
    if (p.door) { a.placed = null; a.viaDoor = p.door; pulseDoor(p.door); }
    const d = Math.hypot(p.x - a.pos.x, p.y - a.pos.y);
    if (d < 0.3) { setPos(a, p); continue; }
    const ms = Math.max(140, d * 24 * a.pace);
    a.el.style.transition = `left ${ms}ms linear, top ${ms}ms linear`;
    setPos(a, p);
    await sleep(ms);
  }
  if (a.walkToken !== token) return;
  a.placed = to;
  a.el.classList.remove('walking');
}

// 좌표를 손대면 조용히 깨지는 것만 본다: 대각선 이동, 문이 아닌 곳으로 벽 통과, 방 밖으로 나간 자리.
// ?selftest 를 붙여 열면 콘솔에 결과가 찍힌다.
export function selfCheck() {
  const fail = [];
  const zones = Object.keys(ZONES);
  const wallHit = (prev, p) => {
    if (Math.abs(p.x - prev.x) > 0.01) return null;
    const [lo, hi] = [Math.min(prev.y, p.y), Math.max(prev.y, p.y)];
    for (const [k, z] of Object.entries(ZONES)) {
      if (p.x < z.x || p.x > z.x + z.w) continue;
      for (const wall of [z.y, z.y + z.h])
        if (wall > lo + 0.01 && wall < hi - 0.01 && Math.abs(p.x - z.door.x) > 0.01) return k;
    }
    return null;
  };
  for (const to of zones) {
    const cases = zones.map(z => ({ placed: z, pos: seatPos(z, 5) }));
    cases.push({ placed: null, viaDoor: to, pos: { x: 30, y: LANE_Y } });
    zones.forEach(z => cases.push({ placed: null, viaDoor: z, pos: seatPos(z, 4) }));
    for (const c of cases) {
      const a = { ...c, lane: LANE_Y + 2.4 };
      const path = buildPath(a, to, seatPos(to, 0));
      let prev = a.pos;
      for (const p of path) {
        if (Math.abs(p.x - prev.x) > 0.01 && Math.abs(p.y - prev.y) > 0.01)
          fail.push(`대각선 이동 ${c.placed || 'corridor'}→${to}: (${prev.x},${prev.y})→(${p.x},${p.y})`);
        const hit = wallHit(prev, p);
        if (hit) fail.push(`벽 통과 ${c.placed || 'corridor'}→${to}: ${hit} 벽을 x=${p.x}에서 넘음`);
        prev = p;
      }
    }
    const z = ZONES[to];
    for (let i = 0; i < 13; i++) {
      const s = seatPos(to, i);
      if (s.x < z.x || s.x > z.x + z.w || s.y < z.y || s.y > z.y + z.h)
        fail.push(`자리 ${to}#${i}가 방 밖: (${s.x.toFixed(1)},${s.y.toFixed(1)})`);
    }
    if (Math.abs(z.door.y - z.y) > 0.01 && Math.abs(z.door.y - (z.y + z.h)) > 0.01)
      fail.push(`${to} 문이 벽 위에 없음`);
  }
  console[fail.length ? 'error' : 'log']('floorplan selfCheck:', fail.length ? fail : 'ok');
  return fail;
}
