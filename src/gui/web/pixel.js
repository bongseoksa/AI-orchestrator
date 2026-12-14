// 픽셀아트 컨셉 — 에이전트를 사람 캐릭터로, 사무실을 타일 바닥과 가구로 그린다.
//
// 이미지 파일은 없다. 캐릭터는 아래 글자 격자 템플릿을 에이전트 id 해시로 고른 색·머리 모양으로
// 칠해 canvas → data URL로 만든다(걷기 2프레임을 가로로 붙인 한 장). 같은 id는 늘 같은 사람이다.
// 상태는 컨셉과 상관없이 상태 기호(.st-glyph)와 발밑 표시로 읽는다 — 옷색은 신원, 상태색은 상태.

import { ZONES, seatPos } from './floor.js';

// 캐릭터 칸은 16×16이다. 사람은 가운데 12칸에 서고, 오른쪽 3칸에 역할 소품을 든다.
const W = 16, H = 16, PAD = 2;

// 몸 템플릿 (12칸 폭, PAD만큼 밀어 놓는다). S 피부, E 눈, T 옷, D 옷 그늘, P 바지, B 신발
const BODY = [
  '............',
  '............',
  '............',
  '...SSSSSS...',
  '..SSESSESS..',
  '..SSSSSSSS..',
  '...SSSSSS...',
  '....SSSS....',
  '..TTTTTTTT..',
  '.TTTTDDTTTT.',
  '.STTTDDTTTS.',
  '.STTTTTTTTS.',
  '..PPPPPPPP..',
];
const LEGS = [
  ['..PPP..PPP..', '..PPP..PPP..', '..BBB..BBB..'],  // 선 자세
  ['..PPP..PPP..', '.PPP....PPP.', '.BBB....BBB.'],  // 걷는 자세
];
// 머리 모양 — 행 번호: 덮어 칠할 칸 ('H' 머리, '.' 건드리지 않음)
const HAIR = {
  short: { 0: '....HHHH....', 1: '..HHHHHHHH..', 2: '..HHHHHHHH..', 3: '..HSSSSSSH..' },
  long: { 0: '...HHHHHH...', 1: '..HHHHHHHH..', 2: '.HHHHHHHHHH.', 3: '.HHSSSSSSHH.', 4: '.HSSESSESSH.', 5: '.HSSSSSSSSH.', 6: '.HHSSSSSSHH.' },
  spiky: { 0: '..H.HH.H.H..', 1: '..HHHHHHHH..', 2: '..HHHHHHHH..', 3: '..HHSSSSHH..' },
  bun: { 0: '.....HH.....', 1: '...HHHHHH...', 2: '..HHHHHHHH..', 3: '..HSSSSSSH..' },
};
const SKIN = ['#F2C9A0', '#E0AC7E', '#C68A5E', '#8D5A3B'];
const HAIR_C = ['#2B2118', '#5A3A22', '#8C5A2B', '#C9A15B', '#3B3B48', '#A0442E'];
// 모르는 에이전트용 옷색. 상태색(작업 청록, 도구 보라, 오류 빨강) 계열은 피했다.
const SHIRT = ['#3E6FB0', '#C7783A', '#5E7F4A', '#B8A04A', '#8A4F6B', '#6B6F7A', '#2F5A78', '#7D6B4A'];
const PANTS = ['#2E3340', '#4A3F35', '#3A4A5A'];
const OUTLINE = '#1A1410';

// ── 역할 복장 ──
// 옷(outfit), 모자(hat), 소품(item)으로 역할을 드러낸다. 이름은 가리키면(.ag-name) 보인다.
// 얼굴색과 머리색은 id 해시로 고른다(같은 역할이 둘이어도 사람은 구별된다).
const ROLES = {
  'doc-secretary':       { outfit: 'vest',    shirt: '#B89A6A', item: 'notebook',  glasses: true },
  'frontend-senior':     { outfit: 'hoodie',  shirt: '#C7783A', hat: 'headphones', item: 'tablet' },
  'ux-designer':         { outfit: 'hoodie',  shirt: '#8E6CC9', hat: 'none',       item: 'tablet' },
  'backend-senior':      { outfit: 'hoodie',  shirt: '#2F3E5A', item: 'server' },
  'fullstack-architect': { outfit: 'shirt', shirt: '#3E6FB0', hat: 'hardhat', item: 'blueprint' },
  'product-manager':     { outfit: 'suit',    shirt: '#4A5A78', tie: '#8A2E3B', item: 'phone' },
  'project-manager':     { outfit: 'lanyard', shirt: '#5E7F4A', item: 'clipboard' },
  'qa-engineer':         { outfit: 'lab',     shirt: '#E9ECEF', item: 'magnifier', glasses: true },
  'infra-expert':        { outfit: 'hivis',   shirt: '#E07B2E', hat: 'cap', capC: '#2F5A78', item: 'wrench' },
  'data-engineer':       { outfit: 'shirt',   shirt: '#B8A04A', item: 'chart' },
  'strategy-manager':    { outfit: 'suit',    shirt: '#2E3340', tie: '#3E6FB0', item: 'briefcase' },
  'external-advisor':    { outfit: 'coat',  shirt: '#7D6B4A', hat: 'beret', capC: '#8A4F6B', item: 'book', glasses: true },
  'codegen-developer':   { outfit: 'hoodie',  shirt: '#6B6F7A', item: 'laptop' },
  'notion-editor':       { outfit: 'shirt',   shirt: '#3A3A3A', item: 'pencil' },
};

// 옷 덧칠 — [행, 열(12칸 기준), 글자]
const OUTFIT = {
  shirt: [],
  hoodie: [[8, 4, 'W'], [8, 7, 'W'], [9, 4, 'W'], [9, 7, 'W']],             // 후드 끈
  suit: [[8, 4, 'W'], [8, 5, 'R'], [8, 6, 'R'], [8, 7, 'W'], [9, 5, 'R'], [9, 6, 'R'], [10, 5, 'R'], [10, 6, 'R'], [11, 5, 'R'], [11, 6, 'R']],
  lab: [[9, 5, 'I'], [9, 6, 'I'], [10, 5, 'I'], [10, 6, 'I'], [11, 5, 'T'], [11, 6, 'T'], [12, 2, 'T'], [12, 9, 'T'], [10, 3, 'R']],  // 흰 가운, 가슴 펜
  hivis: [[10, 2, 'Y'], [10, 3, 'Y'], [10, 4, 'Y'], [10, 7, 'Y'], [10, 8, 'Y'], [10, 9, 'Y'], [9, 5, 'I'], [9, 6, 'I'], [10, 5, 'I'], [10, 6, 'I']],
  vest: [[8, 5, 'W'], [8, 6, 'W'], [9, 5, 'W'], [9, 6, 'W'], [10, 5, 'W'], [10, 6, 'W'], [11, 5, 'W'], [11, 6, 'W']],
  lanyard: [[8, 3, 'R'], [8, 8, 'R'], [9, 4, 'R'], [9, 7, 'R'], [10, 5, 'W'], [10, 6, 'W'], [11, 5, 'W'], [11, 6, 'W'], [9, 5, 'T'], [9, 6, 'T']],
  coat: [[12, 2, 'T'], [12, 3, 'T'], [12, 8, 'T'], [12, 9, 'T'], [13, 2, 'D'], [13, 9, 'D'], [9, 5, 'W'], [9, 6, 'W']],
};

// 모자 — 행: 12칸 기준 줄. 머리 위를 덮는다
const HATS = {
  hardhat: { 0: '....YYYY....', 1: '...YYYYYY...', 2: '.YYYYYYYYYY.', 3: '..HSSSSSSH..' },
  cap: { 0: '............', 1: '..CCCCCCCC..', 2: '.CCCCCCCCCC.', 3: '..HSSSSSSH..' },
  beret: { 0: '......C.....', 1: '..CCCCCCCC..', 2: '.CCCCCCCCCCC', 3: '..HSSSSSSH..' },
  headphones: { 1: '..KKKKKKKK..', 4: 'KK........KK', 5: 'KK........KK' },
};

// 소품 — 오른손(16칸 기준 12열) 옆 13~15열. 행 번호: 줄
const ITEMS = {
  notebook: { 8: 'NNN', 9: 'NLN', 10: 'NNN', 11: 'NLN', 12: 'NNN' },
  tablet: { 8: 'KKK', 9: 'KpK', 10: 'KoK', 11: 'KyK', 12: 'KKK' },
  server: { 8: 'KKK', 9: 'KgK', 10: 'KKK', 11: 'KgK', 12: 'KKK', 13: 'K.K' },
  blueprint: { 7: 'bb.', 8: 'bw.', 9: 'bb.', 10: 'bb.', 11: 'bw.', 12: 'bb.' },
  phone: { 9: 'KK.', 10: 'Kc.', 11: 'KK.' },
  clipboard: { 7: '.k.', 8: 'kkk', 9: 'kNk', 10: 'kLk', 11: 'kNk', 12: 'kkk' },
  magnifier: { 6: 'OOO', 7: 'OcO', 8: 'OOO', 9: 'k..', 10: 'k..' },
  wrench: { 7: 'G.G', 8: 'GGG', 9: '.G.', 10: '.G.', 11: '.G.' },
  chart: { 7: 'NNN', 8: 'NNg', 9: 'Ngg', 10: 'ggg', 11: 'NNN' },
  briefcase: { 10: '.k.', 11: 'kkk', 12: 'kGk', 13: 'kkk' },
  book: { 8: 'rrr', 9: 'rrN', 10: 'rrN', 11: 'rrN', 12: 'rrr' },
  laptop: { 8: 'MMM', 9: 'MgM', 10: 'MgM', 11: 'MMM', 12: 'GGG' },
  pencil: { 6: '.y.', 7: '.y.', 8: '.y.', 9: '.y.', 10: '.y.', 11: '.p.' },
};
const ITEM_C = {
  N: '#F4EFE2', L: '#9AA0A8', K: '#2A2E36', p: '#E06A9A', o: '#E8B931', y: '#E8C547',
  g: '#7FD17F', b: '#4F7FC0', w: '#E6F0FA', c: '#BFE3F0', k: '#7A5230', O: '#5A5F68',
  G: '#A9AEB5', r: '#A33B3B', M: '#5A5F68',
};

function hash(s) {
  let h = 2166136261;
  for (let i = 0; i < s.length; i++) { h ^= s.charCodeAt(i); h = Math.imul(h, 16777619); }
  return h >>> 0;
}
const pick = (arr, h, salt) => arr[(h >>> salt) % arr.length];

function overlay(rows, map, ox) {
  for (const [y, row] of Object.entries(map)) {
    row.split('').forEach((c, x) => { if (c !== '.') rows[y][ox + x] = c; });
  }
}

function grid(look, frame) {
  const pad = '.'.repeat(PAD), tail = '.'.repeat(W - 12 - PAD);
  const rows = [...BODY, ...LEGS[frame]].map(r => (pad + r + tail).split(''));
  overlay(rows, HAIR[look.hair], PAD);
  for (const [y, x, c] of OUTFIT[look.outfit] || []) {
    if (y >= 13 && frame === 1) continue;   // 걷는 자세에선 코트 자락이 다리와 겹친다
    rows[y][PAD + x] = c;
  }
  if (look.glasses) [3, 4, 5, 6, 7, 8].forEach((x, i) => { rows[4][PAD + x] = i === 1 || i === 4 ? 'E' : 'G'; });
  if (look.hat && look.hat !== 'headphones') {
    for (const y of [0, 1]) for (let x = 0; x < W; x++) rows[y][x] = '.';   // 모자 위로 머리카락이 비치지 않게
  }
  if (look.hat) overlay(rows, HATS[look.hat], PAD);
  if (look.item) overlay(rows, ITEMS[look.item], PAD + 11);
  return rows;
}

function paint(ctx, rows, look, ox) {
  const color = {
    ...ITEM_C,
    S: look.skin, E: '#1A1410', G: '#1A1410', T: look.shirt, D: shade(look.shirt), P: look.pants,
    B: '#20180F', H: look.hairC, C: look.capC, W: '#F2F2EE', R: look.tie, I: '#9EC3E0',
    Y: '#F2D64B', K: '#2A2E36',
  };
  if (look.hat === 'hardhat') color.Y = '#E8B931';
  // 1) 외곽선 — 칠해진 칸의 상하좌우 빈칸을 진하게
  ctx.fillStyle = OUTLINE;
  for (let y = 0; y < H; y++) for (let x = 0; x < W; x++) {
    if (rows[y][x] !== '.') continue;
    const n = [[0, 1], [0, -1], [1, 0], [-1, 0]].some(([dx, dy]) => rows[y + dy]?.[x + dx] && rows[y + dy][x + dx] !== '.');
    if (n) ctx.fillRect(ox + x, y, 1, 1);
  }
  // 2) 몸과 소품 (소품 글자는 ITEM_C, 도구 칸의 'G'는 회색)
  for (let y = 0; y < H; y++) for (let x = 0; x < W; x++) {
    const c = rows[y][x];
    if (c === '.') continue;
    const inItem = x >= PAD + 11;
    ctx.fillStyle = (inItem ? ITEM_C[c] : color[c]) || color[c] || '#FF00FF';
    ctx.fillRect(ox + x, y, 1, 1);
  }
}

function shade(hex) {
  const n = parseInt(hex.slice(1), 16);
  const f = v => Math.max(0, Math.round(v * 0.72)).toString(16).padStart(2, '0');
  return `#${f(n >> 16)}${f((n >> 8) & 255)}${f(n & 255)}`;
}

export function lookFor(id) {
  const h = hash(id || '?');
  const role = ROLES[id] || {};
  return {
    hair: pick(Object.keys(HAIR), h, 0),
    skin: pick(SKIN, h, 3),
    hairC: pick(HAIR_C, h, 6),
    shirt: role.shirt || pick(SHIRT, h, 9),
    pants: pick(PANTS, h, 13),
    outfit: role.outfit || 'shirt',
    tie: role.tie || '#8A2E3B',
    hat: role.hat || null,
    capC: role.capC || '#B4553F',
    item: role.item || null,
    glasses: role.glasses ?? ((h >>> 17) % 4) === 0,
  };
}

const spriteCache = new Map();
/** 걷기 2프레임을 가로로 붙인 스프라이트(32×16) data URL. */
export function spriteFor(id) {
  if (spriteCache.has(id)) return spriteCache.get(id);
  const look = lookFor(id);
  const c = document.createElement('canvas');
  c.width = W * 2; c.height = H;
  const ctx = c.getContext('2d');
  paint(ctx, grid(look, 0), look, 0);
  paint(ctx, grid(look, 1), look, W);
  const url = c.toDataURL('image/png');
  spriteCache.set(id, url);
  return url;
}

// ── 가구 (장식) — 글자 격자, 칸 하나가 1픽셀 ──
const FURNITURE = {
  desk: { px: ['..MMMMMM......', '..MSSSSM......', '..MMMMMM......', '....MM........', 'WWWWWWWWWWWWWW', 'wwwwwwwwwwwwww', 'w............w', 'w............w'],
          col: { M: '#2A2E36', S: '#6FB7C9', W: '#9C6B3F', w: '#6E4A2B' } },
  table: { px: ['WWWWWWWWWWWWWWWWWWWWWWWW', 'WWWWWWWWWWWWWWWWWWWWWWWW', 'wwwwwwwwwwwwwwwwwwwwwwww', '.w....................w.', '.w....................w.'],
           col: { W: '#A87445', w: '#6E4A2B' } },
  plant: { px: ['..GG.G..', '.GGGGGG.', 'GGgGGgGG', '.GGGGGG.', '..GGGG..', '..PPPP..', '..PPPP..', '...PP...'],
           col: { G: '#4E8A3E', g: '#2F5E2A', P: '#B4553F' } },
  sofa: { px: ['.CCCCCCCCCCCCCC.', 'CCCCCCCCCCCCCCCC', 'CcccccccccccccC', 'CCCCCCCCCCCCCCCC', 'C..............C'],
          col: { C: '#5E6F9A', c: '#7C8DB8' } },
  cooler: { px: ['.BBBB.', '.BbbB.', '.BBBB.', 'WWWWWW', 'W.rr.W', 'WWWWWW', 'W....W', 'WWWWWW'],
            col: { B: '#6FB7C9', b: '#A9DCE6', W: '#D9DCE0', r: '#B4553F' } },
};

function furnitureURL(kind) {
  const f = FURNITURE[kind];
  const w = Math.max(...f.px.map(r => r.length)), h = f.px.length;
  const c = document.createElement('canvas');
  c.width = w; c.height = h;
  const ctx = c.getContext('2d');
  f.px.forEach((row, y) => row.split('').forEach((ch, x) => {
    if (ch === '.' || !f.col[ch]) return;
    ctx.fillStyle = f.col[ch];
    ctx.fillRect(x, y, 1, 1);
  }));
  return { url: c.toDataURL('image/png'), w, h };
}

function place(layer, kind, x, y, scale = 3, zone = 'lounge') {
  const { url, w, h } = furnitureURL(kind);
  const el = document.createElement('i');
  el.className = `px-deco px-${kind}`;
  el.dataset.zone = zone;   // 열린 방에 맞는 가구만 보인다 (office.css #floorplan[data-room])
  el.style.left = x + '%';
  el.style.top = y + '%';
  el.style.width = (w * scale) + 'px';
  el.style.height = (h * scale) + 'px';
  el.style.backgroundImage = `url(${url})`;
  layer.appendChild(el);
}

/** 장식 층(바닥 무늬 + 가구)을 한 번만 만든다. AI 컨셉에서는 CSS로 숨긴다. */
export function buildDecor(floorplan) {
  if (floorplan.querySelector('#decor-layer')) return;
  const svg = floorplan.querySelector('svg.plan');
  if (svg && !svg.querySelector('#px-defs')) {
    // 바닥 무늬 — 도면 SVG가 가로로 늘어나므로(8:5) 세로 칸을 1.6배로 잡아야 정사각으로 보인다
    const defs = document.createElementNS('http://www.w3.org/2000/svg', 'defs');
    defs.id = 'px-defs';
    defs.innerHTML = `
      <pattern id="px-wood" patternUnits="userSpaceOnUse" width="5" height="3.2">
        <rect width="5" height="3.2" class="pxf-a"/><rect y="1.6" width="5" height="1.6" class="pxf-b"/>
        <rect x="2.5" width="0.3" height="1.6" class="pxf-line"/><rect y="1.6" width="0.3" height="1.6" class="pxf-line"/></pattern>
      <pattern id="px-tile" patternUnits="userSpaceOnUse" width="4" height="6.4">
        <rect width="4" height="6.4" class="pxt-a"/><rect width="2" height="3.2" class="pxt-b"/><rect x="2" y="3.2" width="2" height="3.2" class="pxt-b"/></pattern>
      <pattern id="px-carpet" patternUnits="userSpaceOnUse" width="2" height="3.2">
        <rect width="2" height="3.2" class="pxc-a"/><rect width="1" height="1.6" class="pxc-b"/></pattern>`;
    svg.prepend(defs);
  }
  const layer = document.createElement('div');
  layer.id = 'decor-layer';
  layer.setAttribute('aria-hidden', 'true');
  // 작업실: 자리마다 책상 (자리 바로 아래) — 앞 두 줄만
  for (let i = 0; i < 10; i++) {
    const p = seatPos('work', i);
    if (p.y > ZONES.work.y + ZONES.work.h - 8) break;
    place(layer, 'desk', p.x, p.y + 8, 3, 'work');
  }
  // 회의실: 가운데 긴 탁자 둘 (작업실과 같은 자리라 회의실이 열릴 때만 보인다)
  const m = ZONES.meeting;
  place(layer, 'table', m.x + m.w / 2, m.y + m.h * 0.48, 4, 'meeting');
  place(layer, 'table', m.x + m.w / 2, m.y + m.h * 0.80, 4, 'meeting');
  // 라운지: 소파, 화분, 정수기
  const l = ZONES.lounge;
  place(layer, 'sofa', l.x + l.w * 0.80, l.y + l.h * 0.78, 3);
  place(layer, 'plant', l.x + l.w - 2.5, l.y + 5, 3);
  place(layer, 'plant', m.x + m.w - 3, m.y + 6, 3, 'room');
  place(layer, 'cooler', l.x + l.w * 0.62, l.y + l.h * 0.78, 3);
  const agentLayer = floorplan.querySelector('#agent-layer');
  floorplan.insertBefore(layer, agentLayer);
}

let fontLoaded = false;
/** 픽셀 글꼴(Galmuri, OFL-1.1)은 픽셀 컨셉을 처음 켤 때만 불러온다. */
export function loadPixelFont() {
  if (fontLoaded) return;
  fontLoaded = true;
  const link = document.createElement('link');
  link.rel = 'stylesheet';
  link.href = 'https://cdn.jsdelivr.net/npm/galmuri@2.40.3/dist/galmuri.css';
  document.head.appendChild(link);
}
