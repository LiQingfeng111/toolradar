/* ToolRadar UI v0.4 — Gitube-inspired card grid, light default with dark
 * preference, sidebar channels, cover art generated in the browser.
 *
 * The visual structure (cover card, avatar, reason pill, seg control, left
 * nav, interest chips) follows Andy7016/Gitube's design language (MIT).
 * The data comes from our own local API; cover colours are computed here
 * from the `cover` object the API attaches to each repo.
 */
'use strict';

const TOKEN = (location.hash.match(/token=([^&]+)/) || [])[1]
  || (new URLSearchParams(location.search).get('token') || '');

const state = {
  view: 'explore',
  channel: 'foryou',           // foryou | week | month | i:<id>
  sort: 'rising',              // rising | new | stars | profile | random
  interval: null,
  feed: { items: [], seen: new Set(), offset: 0, hasMore: true, loading: false, query: '' },
  config: null,
  profile: null,
  interests: [],
  selectedInterests: [],
  updateCount: 0,
};

// ---------- helpers ----------
function el(tag, attrs, ...children) {
  const node = document.createElement(tag);
  if (attrs) {
    for (const [k, v] of Object.entries(attrs)) {
      if (k === 'class') node.className = v;
      else if (k === 'text') node.textContent = v;
      else if (k === 'style' && typeof v === 'object') Object.assign(node.style, v);
      else if (k === 'html') node.innerHTML = v;
      else if (k.startsWith('on') && typeof v === 'function') node.addEventListener(k.slice(2), v);
      else if (v !== undefined && v !== null && v !== false) node.setAttribute(k, v === true ? '' : v);
    }
  }
  for (const c of children.flat()) {
    if (c === null || c === undefined || c === false) continue;
    node.appendChild(typeof c === 'string' ? document.createTextNode(c) : c);
  }
  return node;
}
async function api(path, opts) {
  const init = Object.assign({ method: 'GET', headers: {} }, opts || {});
  if (TOKEN) init.headers['X-ToolRadar-Token'] = TOKEN;
  if (init.json !== undefined) {
    init.method = init.method || 'POST';
    init.headers['Content-Type'] = 'application/json';
    init.body = JSON.stringify(init.json);
    delete init.json;
  }
  const res = await fetch(path, init);
  const text = await res.text();
  let data = null;
  try { data = text ? JSON.parse(text) : null; } catch (e) { data = { _raw: text }; }
  if (!res.ok) throw new Error((data && (data.error || data.message)) || ('HTTP ' + res.status));
  return data;
}
function toast(msg, ms) {
  const t = document.getElementById('toast');
  t.textContent = msg; t.classList.add('show');
  clearTimeout(toast._t); toast._t = setTimeout(() => t.classList.remove('show'), ms || 2400);
}
const fmtStars = (n) => {
  if (n == null) return '0';
  if (n >= 1000) return (n / 1000).toFixed(n >= 10000 ? 0 : 1) + 'k';
  return String(n);
};
const fmtBytes = (n) => {
  if (!n) return '';
  const u = ['B', 'KB', 'MB', 'GB']; let i = 0; let v = n;
  while (v >= 1024 && i < u.length - 1) { v /= 1024; i++; }
  return v.toFixed(1) + u[i];
};
const timeAgo = (iso) => {
  if (!iso) return '';
  const d = (Date.now() - Date.parse(iso)) / 86400000;
  if (d < 1) return '今天更新';
  if (d < 30) return Math.floor(d) + ' 天前更新';
  if (d < 365) return Math.floor(d / 30) + ' 个月前更新';
  return Math.floor(d / 365) + ' 年前更新';
};

// ---------- cover art (Gitube idea: language colour + deterministic grid) ----
function langColor(lang) {
  const m = {
    Python: '#3572A5', JavaScript: '#b8860b', TypeScript: '#3178c6', Rust: '#b7410e',
    Go: '#00ADD8', Java: '#b07219', C: '#555555', 'C++': '#f34b7d', 'C#': '#178600',
    Ruby: '#701516', PHP: '#4F5D95', Swift: '#F05138', Kotlin: '#A97BFF', Shell: '#2e8b57',
    HTML: '#c9412a', CSS: '#563d7c', Vue: '#41b883', Dart: '#00B4AB', Scala: '#c22d40',
    Makefile: '#427819', Dockerfile: '#384d54', Lua: '#000080', R: '#198CE7',
  };
  return m[lang] || null;
}
function hashString(s) {
  let h = 0x811c9dc5;
  for (let i = 0; i < s.length; i++) { h ^= s.charCodeAt(i); h = Math.imul(h, 0x01000193); }
  return h >>> 0;
}
function seededRandom(seed) {
  let a = seed;
  return () => {
    a |= 0; a = (a + 0x6d2b79f5) | 0;
    let t = Math.imul(a ^ (a >>> 15), 1 | a);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}
function rgbToHsl([r, g, b]) {
  r /= 255; g /= 255; b /= 255;
  const max = Math.max(r, g, b), min = Math.min(r, g, b);
  const l = (max + min) / 2;
  if (max === min) return [0, 0, l * 100];
  const d = max - min;
  const s = l > 0.5 ? d / (2 - max - min) : d / (max + min);
  let h = max === r ? (g - b) / d + (g < b ? 6 : 0) : max === g ? (b - r) / d + 2 : (r - g) / d + 4;
  return [h * 60, s * 100, l * 100];
}
function hslToRgb(h, s, l) {
  s /= 100; l /= 100;
  const k = (n) => (n + h / 30) % 12;
  const a = s * Math.min(l, 1 - l);
  const f = (n) => l - a * Math.max(-1, Math.min(k(n) - 3, Math.min(9 - k(n), 1)));
  return [Math.round(f(0) * 255), Math.round(f(8) * 255), Math.round(f(4) * 255)];
}
function hexToRgb(hex) {
  const m = /^#?([0-9a-f]{6})$/i.exec(hex || '');
  if (!m) return null;
  const n = parseInt(m[1], 16);
  return [(n >> 16) & 255, (n >> 8) & 255, n & 255];
}
function coverStyle(r) {
  // Prefer GitHub's own language colour from the API response; fall back to our map.
  const base = (r.cover && r.cover.colors && r.cover.colors[(r.language || '').toLowerCase()]) || langColor(r.language);
  const seed = hashString(r.full_name || 'x');
  let rgb;
  if (base) {
    const [h, s, l] = rgbToHsl(hexToRgb(base));
    rgb = hslToRgb((h + (seed % 29) - 14 + 360) % 360, Math.min(90, s + 4), Math.max(18, Math.min(78, l + ((seed >>> 5) % 15) - 7)));
  } else {
    rgb = hslToRgb(seed % 360, 42 + (seed % 17), 40 + (seed % 9));
  }
  return { bg: `rgb(${rgb.join(',')})`, seed };
}
function coverGrid(seed, rows = 6, cols = 8) {
  const rand = seededRandom(seed);
  const cells = [];
  for (let x = 0; x < cols; x++) for (let y = 0; y < rows; y++) {
    const lit = rand() < 0.42 * (0.45 + 0.55 * (x / (cols - 1)));
    cells.push(lit ? 1 + Math.floor(rand() * 3) : 0);
  }
  return cells;
}

// ---------- top status ----------
async function refreshStatus() {
  const box = document.getElementById('status');
  try {
    const s = await api('/api/stats');
    box.textContent = '';
    if (s.discover && s.discover.running) box.appendChild(el('span', { class: 'pill', text: '抓取中…' }));
    box.appendChild(el('span', { class: 'pill', title: '总收录 / 今日推荐 / 收藏',
      text: `${s.total_repos} 工具 · 今日 ${s.today_count} · ★ ${s.favorites}` }));
    const btn = el('button', { class: 'pill', onclick: async () => {
      try { await api('/api/discover/run', { json: {} }); toast('已开始抓取'); refreshStatus(); }
      catch (e) { toast(e.message); }
    } }, s.discover && s.discover.running ? '抓取中…' : '抓取');
    if (s.discover && s.discover.running) btn.disabled = true;
    box.appendChild(btn);
    if (s.token_source === 'none') {
      box.appendChild(el('span', { class: 'pill', title: '未配置 GitHub Token：搜索限速 10 次/分钟',
        onclick: () => switchView('settings') }, '未配置 Token'));
    }
  } catch (e) { box.textContent = '服务未连接'; }
}
async function refreshUpdateBadge() {
  try {
    const inv = await api('/api/updates');
    state.updateCount = inv.new_count || 0;
    const dot = document.getElementById('update-dot');
    if (dot) dot.hidden = state.updateCount === 0;
  } catch (e) {}
}

// ---------- sidebar ----------
async function renderSidebar() {
  const ch = document.getElementById('channels');
  ch.innerHTML = '';
  const channels = [
    ['foryou', '推荐'], ['daily', '今日飙升'], ['week', '本周新星'],
    ['month', '本月热门'], ['classic', '经典'],
  ];
  for (const [id, label] of channels) {
    ch.appendChild(el('button', { class: 'ch' + (state.channel === id ? ' on' : ''),
      onclick: () => { state.channel = id; renderExplore(); renderSidebar(); } }, label));
  }
  const chips = document.getElementById('interest-chips');
  chips.innerHTML = '';
  try {
    const i = await api('/api/interests');
    state.interests = i.items; state.selectedInterests = i.selected || [];
  } catch (e) { return; }
  for (const it of state.interests.slice(0, 12)) {
    const on = state.selectedInterests.includes(it.id);
    chips.appendChild(el('button', { class: 'chip' + (on ? ' on' : ''), title: it.topics.join(', '),
      onclick: async () => {
        const set = new Set(state.selectedInterests);
        if (set.has(it.id)) set.delete(it.id); else set.add(it.id);
        state.selectedInterests = Array.from(set);
        await api('/api/config', { json: { prefs: { interests: state.selectedInterests } } });
        // A preference change means "the next fetch follows this": ask the
        // server to start a preference-driven discovery in the background.
        try { await api('/api/discover/run', { json: {} }); } catch (e) {}
        renderSidebar();
      } }, it.label));
  }
}

// ---------- EXPLORE ----------
async function renderExplore() {
  const main = document.getElementById('main'); main.innerHTML = '';
  const wrap = el('div', {});
  main.appendChild(wrap);
  const channelTitle = { foryou: '推荐', daily: '今日飙升', week: '本周新星', month: '本月热门', classic: '经典' }[state.channel] || '探索';
  const sorts = [['rising', '正在火'], ['new', '最新'], ['stars', '高星'], ['profile', '懂你'], ['random', '随机']];
  wrap.appendChild(el('div', { class: 'feed-head' },
    el('div', {},
      el('div', { class: 'feed-title' }, channelTitle),
      el('div', { class: 'feed-sub' }, state.channel === 'foryou'
        ? '按热度 + 你的画像排序' : state.channel === 'week' ? '创建 7 天内、按星增速' : '创建 30 天内、按星增速')),
    el('div', { class: 'seg' },
      ...sorts.map(([k, label]) => el('button', { class: state.sort === k ? 'on' : '', onclick: () => {
        state.sort = k; resetFeed(); renderExplore();
      } }, label))),
    el('button', { class: 'btn', style: { marginLeft: 'auto' },
      onclick: () => refreshFeed() }, '换一批')
  ));
  state.feed.grid = el('div', { class: 'grid' });
  wrap.appendChild(state.feed.grid);
  for (const r of state.feed.items) state.feed.grid.appendChild(repoCard(r));
  state.feed.end = el('div', { class: 'end-cap' });
  wrap.appendChild(state.feed.end);

  if (window._scrollObs) window._scrollObs.disconnect();
  window._scrollObs = new IntersectionObserver((entries) => {
    for (const en of entries) if (en.isIntersecting) loadFeedPage();
  }, { root: main, rootMargin: '500px' });
  window._scrollObs.observe(state.feed.end);
  if (state.feed.items.length === 0) await loadFeedPage();
}
function resetFeed() {
  const f = state.feed;
  f.items = []; f.seen = new Set(); f.offset = 0; f.hasMore = true;
  if (f.grid) f.grid.innerHTML = '';
  if (f.end) f.end.textContent = '';
}
async function refreshFeed() {
  // "换一批" must actually produce a *different* batch from GitHub, not just
  // re-order the local pool: call /api/feed/next, which pulls one fresh
  // search round (profile-driven queries) and then returns the next page.
  // Fallback: if the network pull fails, re-pull locally (never blank).
  const f = state.feed;
  toast('正在抓取新一批…');
  f.items = []; f.offset = 0; f.hasMore = true;
  if (f.grid) f.grid.innerHTML = '';
  if (f.end) f.end.textContent = '';
  const params = channelParams();
  params.set('limit', '24'); params.set('offset', '0');
  try {
    const data = await api('/api/feed/next?' + params.toString());
    for (const r of data.items) { f.items.push(r); f.seen.add(r.full_name); if (f.grid) f.grid.appendChild(repoCard(r)); }
    f.offset = data.offset; f.hasMore = data.has_more;
    if (f.end) f.end.textContent = f.hasMore ? '' : '— 已经到底了 —';
    toast('已换一批');
  } catch (e) {
    await loadFeedPage();
    toast('抓取失败，已用本地数据：' + e.message);
  }
}
function channelParams() {
  const p = new URLSearchParams();
  // Special columns (daily/weekly/monthly/classic) are their own sort value:
  // they are star-weighted and deliberately ignore the personal profile.
  if (state.channel === 'foryou') p.set('sort', state.sort);
  else if (state.channel === 'week') p.set('sort', 'weekly');
  else if (state.channel === 'month') p.set('sort', 'monthly');
  else if (state.channel === 'daily') p.set('sort', 'daily');
  else if (state.channel === 'classic') p.set('sort', 'classic');
  else p.set('sort', 'rising');
  return p;
}
async function loadFeedPage(noCache) {
  const f = state.feed;
  if (f.loading || !f.hasMore) return;
  f.loading = true;
  if (f.end) f.end.innerHTML = '<span class="spin"></span> 正在加载更多…';
  try {
    const params = channelParams();
    params.set('limit', '24'); params.set('offset', String(f.offset));
    if (noCache) params.set('nocache', '1');
    if (f.seen.size) params.set('seen', Array.from(f.seen).join(','));
    if (f.query) params.set('search', f.query);
    if (f.offset > 0 && !f.hasMore) {
      const more = await api('/api/feed/more?' + params.toString());
      for (const r of more.items) { f.items.push(r); f.seen.add(r.full_name); if (f.grid) f.grid.appendChild(repoCard(r)); }
      f.offset = more.offset; f.hasMore = more.has_more;
      if (f.end) f.end.textContent = f.hasMore ? '' : '— 已经到底了 —';
      return;
    }
    const data = await api('/api/feed?' + params.toString());
    for (const r of data.items) { f.items.push(r); f.seen.add(r.full_name); if (f.grid) f.grid.appendChild(repoCard(r)); }
    f.offset = data.offset; f.hasMore = data.has_more;
    if (f.end) f.end.textContent = f.hasMore ? '' : '— 已经到底了 —';
  } catch (e) {
    if (f.end) f.end.textContent = '加载失败：' + e.message;
  } finally { f.loading = false; }
}

function repoCard(r) {
  const cov = coverStyle(r);
  const cells = coverGrid(cov.seed);
  const grid = el('div', { class: 'card__grid', style: { gridTemplateColumns: 'repeat(8, 7px)' } });
  for (const lv of cells) grid.appendChild(el('div', { class: 'cell' + (lv ? ' l' + lv : '') }));
  const reasons = Array.isArray(r.score_reason) ? r.score_reason : [];
  const interestReason = (Array.isArray(r._reasons) && r._reasons[0]) || reasons[0] || null;
  const owner = (r.owner || (r.full_name || '').split('/')[0]);
  const initial = owner.slice(0, 1).toUpperCase();
  return el('div', { class: 'card' },
    el('div', { class: 'card__cover', style: { background: cov.bg }, onclick: () => openReader('feed', r.full_name) },
      r.preview_image
        ? el('img', { class: 'cover-img', src: r.preview_image, alt: r.name || r.full_name, loading: 'lazy' })
        : el('div', { class: 'bgtext', text: r.name || r.full_name }),
      grid,
      r.language ? el('span', { class: 'badge-lang', text: r.language }) : null,
      el('span', { class: 'stars', text: '★ ' + fmtStars(r.stars) })
    ),
    el('div', { class: 'card__body' },
      r.avatar_url
        ? el('img', { class: 'avatar', src: r.avatar_url, alt: owner, loading: 'lazy' })
        : el('div', { class: 'avatar', style: { background: cov.bg }, text: initial }),
      el('div', { class: 'card__text' },
        el('div', { class: 'card__title', title: r.full_name, onclick: () => openReader('feed', r.full_name), text: r.name || r.full_name }),
        el('div', { class: 'card__desc', text: r.description || '（无描述）' }),
        el('div', { class: 'card__meta' }, owner + ' · ' + timeAgo(r.pushed_at)),
        interestReason ? el('span', { class: 'reason', text: interestReason }) : null,
        el('div', { class: 'btn-primary-row' },
          el('button', { class: 'btn sm primary', onclick: () => openReader('feed', r.full_name) }, '查看 / 下载'),
          el('button', { class: 'btn sm', onclick: async () => {
            await api('/api/favorites', { json: { full_name: r.full_name, on: true } });
            toast('已收藏'); refreshStatus();
          } }, '收藏'),
          el('button', { class: 'btn sm ghost', onclick: async () => {
            await api('/api/dismiss', { json: { full_name: r.full_name } });
            toast('已忽略'); refreshFeed();
          } }, '忽略')
        )
      ),
      el('div', { class: 'card__actions' },
        el('button', { class: 'btn-star', title: '收藏', onclick: async () => {
          await api('/api/favorites', { json: { full_name: r.full_name, on: true } }); toast('已收藏');
        } }, '☆')
      )
    )
  );
}

// ---------- UPDATES ----------
async function renderUpdates() {
  const main = document.getElementById('main'); main.innerHTML = '';
  const wrap = el('div', {}); main.appendChild(wrap);
  wrap.appendChild(el('div', { class: 'feed-head' },
    el('div', { class: 'feed-title' }, '更新'),
    el('button', { class: 'btn', style: { marginLeft: 'auto' }, onclick: async () => {
      toast('正在检查更新…');
      try { const r = await api('/api/updates/check'); toast(`检查了 ${r.checked} 个，发现 ${r.updated} 个新版本`); renderUpdates(); refreshUpdateBadge(); }
      catch (e) { toast(e.message); }
    } }, '检查更新')));
  const inv = await api('/api/updates');
  if (!inv.items.length) { wrap.appendChild(el('div', { class: 'empty', text: '还没有下载过工具。去「探索」找一个，点「查看 / 下载」装一个回来。' })); return; }
  for (const it of inv.items) wrap.appendChild(updateCard(it));
}
function updateCard(it) {
  const anns = Array.isArray(it.announcements) ? it.announcements : [];
  const isSource = it.kind === 'source';
  const card = el('div', { class: 'upd-card' + (it.has_update && !it.update_seen ? ' new' : '') });
  card.appendChild(el('div', { class: 'upd-head' },
    el('span', { class: 'upd-name', text: it.full_name }),
    it.has_update ? el('span', { class: 'chip on', text: '有新版本' }) : el('span', { class: 'chip', text: '已是最新' }),
    el('span', { class: 'chip', text: isSource ? '源码' : '发布包' })));
  card.appendChild(el('div', { class: 'upd-ver' },
    el('span', { text: '已装：' + (it.tag || '（未知）') }),
    it.latest_tag ? el('span', { text: '→' }) : null,
    it.latest_tag ? el('span', { class: 'new-tag', text: '最新：' + it.latest_tag }) : null));
  if (it.local_path) card.appendChild(el('div', { class: 'muted', text: '位置：' + it.local_path }));
  if (anns.length) {
    card.appendChild(el('div', { class: 'section-title' }, '更新公告'));
    card.appendChild(el('div', { class: 'upd-notes', text: anns[0].body || '（该版本没有公告文字）' }));
  }
  card.appendChild(el('div', { class: 'btn-primary-row' },
    it.has_update ? el('button', { class: 'btn primary', onclick: () => startDownload(it.full_name, isSource ? 'source' : 'release', '') },
      isSource ? '更新源码' : '下载新版本') : null,
    el('button', { class: 'btn', onclick: () => openDetail(it.full_name) }, '查看详情'),
    el('button', { class: 'btn ghost', onclick: async () => { await api('/api/updates/seen', { json: { full_name: it.full_name } }); renderUpdates(); refreshUpdateBadge(); } }, '标为已读')));
  return card;
}

// ---------- downloads / settings ----------
async function renderDownloads() {
  const main = document.getElementById('main'); main.innerHTML = '';
  const data = await api('/api/downloads');
  if (!data.items.length) { main.appendChild(el('div', { class: 'empty', text: '还没有下载记录。' })); return; }
  for (const d of data.items) {
    main.appendChild(el('div', { class: 'card-panel' },
      el('div', {}, el('b', {}, d.full_name), el('span', { class: 'chip', text: d.status, style: { marginLeft: '8px' } })),
      el('div', { class: 'muted', text: d.asset_name + (d.tag ? ' · ' + d.tag : '') }),
      d.local_path ? el('div', { class: 'muted', text: '位置：' + d.local_path }) : null,
      d.error ? el('div', { class: 'muted', text: '错误：' + d.error }) : null));
  }
}
async function renderSettings() {
  const main = document.getElementById('main'); main.innerHTML = '';
  try { state.config = await api('/api/config'); } catch (e) { main.appendChild(el('div', { class: 'empty', text: e.message })); return; }
  const c = state.config;
  const top = await api('/api/profile').catch(() => null);
  const box = el('div', { class: 'grid2' });
  const left = el('div', { class: 'card-panel' },
    el('h3', {}, 'GitHub 访问'),
    el('div', { class: 'field' }, el('label', { text: 'GitHub Token（只需公开仓库读取权限；留空 = 不改）' }),
      el('input', { type: 'password', id: 'token-input', placeholder: 'ghp_... 或 github_pat_...' })),
    el('button', { class: 'btn primary', onclick: async () => {
      const tok = document.getElementById('token-input').value.trim();
      await api('/api/config', { json: { token: tok } }); toast(tok ? 'Token 已保存' : 'Token 已清除'); renderSettings(); refreshStatus();
    } }, '保存 Token'),
    el('div', { class: 'section-title' }, '下载目录'),
    el('div', { class: 'field' }, el('input', { type: 'text', id: 'target-dir', value: c.target_dir || '', placeholder: c.target_dir_effective })),
    el('button', { class: 'btn', onclick: async () => { await api('/api/config', { json: { target_dir: document.getElementById('target-dir').value.trim() } }); toast('已保存'); } }, '保存目录'));
  const right = el('div', { class: 'card-panel' },
    el('h3', {}, '你的画像'),
    top ? el('div', { class: 'muted', text: top.top_topics.slice(0, 8).map(([t, w]) => `${t} ${w.toFixed(1)}`).join(' · ') || '还没有画像：选兴趣或收藏/下载几个工具' }) : null,
    el('div', { class: 'section-title' }, '抓取与推荐'),
    el('div', { class: 'field' }, el('label', { text: '语言（逗号分隔）' }),
      el('input', { type: 'text', id: 'pref-langs', value: (c.prefs?.languages || []).join(', ') })),
    el('div', { class: 'field' }, el('label', { text: '主题/领域（逗号分隔）' }),
      el('input', { type: 'text', id: 'pref-topics', value: (c.prefs?.topics || []).join(', ') })),
    el('div', { class: 'grid2' },
      el('div', { class: 'field' }, el('label', { text: '最小 Star' }), el('input', { type: 'number', id: 'pref-stars', value: c.prefs?.min_stars ?? 20 })),
      el('div', { class: 'field' }, el('label', { text: '新项目天数' }), el('input', { type: 'number', id: 'pref-age', value: c.prefs?.max_age_days ?? 30 }))),
    el('div', { class: 'grid2' },
      el('div', { class: 'field' }, el('label', { text: '每日推荐数量' }), el('input', { type: 'number', id: 'pref-limit', value: c.daily_limit ?? 60 })),
      el('div', { class: 'field' }, el('label', { text: '每天几点抓取（0-23）' }), el('input', { type: 'number', id: 'pref-hour', value: c.daily_hour ?? 9 }))),
    el('div', { class: 'field' }, el('label', { text: '下载镜像前缀（每行一个，留空 = 直连）' }),
      el('textarea', { id: 'pref-mirrors', rows: '3', style: { fontFamily: 'Consolas, monospace', fontSize: '12px' } },
        (c.mirror_prefixes || []).join('\n'))),
    el('button', { class: 'btn primary', onclick: savePrefs }, '保存偏好'));
  box.appendChild(left); box.appendChild(right); main.appendChild(box);
}
async function savePrefs() {
  const split = (s) => s.split(/[,，]/).map(x => x.trim()).filter(Boolean);
  const mirrors = (document.getElementById('pref-mirrors')?.value || '')
    .split(/\n/).map(x => x.trim()).filter(Boolean);
  const res = await api('/api/config', { json: {
    refetch: true,
    daily_limit: parseInt(document.getElementById('pref-limit').value || '60', 10),
    daily_hour: parseInt(document.getElementById('pref-hour').value || '9', 10),
    mirror_prefixes: mirrors,
    prefs: { languages: split(document.getElementById('pref-langs').value), topics: split(document.getElementById('pref-topics').value),
      min_stars: parseInt(document.getElementById('pref-stars').value || '20', 10), max_age_days: parseInt(document.getElementById('pref-age').value || '30', 10) } } });
  toast(res.refetch_started ? '已保存偏好，正在按偏好抓取…' : '已保存偏好');
  refreshStatus();
}

// ---------- swipe reader (TikTok / B站-style vertical scroll) ----------
// Open from a feed card: full-screen stacked panels, wheel / arrow / touch
// swipe moves to the next repo without going back to the grid. `state.reader`
// keeps the queue and index.
const reader = { items: [], index: 0, root: null };

async function openReader(source, fullName) {
  reader.items = state.feed.items.map(r => r.full_name);
  reader.index = Math.max(0, reader.items.indexOf(fullName));
  if (reader.items.length === 0) reader.items = [fullName];
  const mask = el('div', { class: 'reader-mask' });
  reader.root = el('div', { class: 'reader' });
  const hint = el('div', { class: 'reader-hint' }, '↑ ↓ 滑动 / 滚轮 / 方向键切换 · Esc 关闭');
  const closer = el('button', { class: 'reader-close', title: '关闭', onclick: closeReader }, '×');
  mask.appendChild(reader.root);
  mask.appendChild(hint);
  mask.appendChild(closer);
  const mr = document.getElementById('modal-root');
  mr.innerHTML = ''; mr.appendChild(mask);
  await renderReaderPanel();
  mask.addEventListener('wheel', (e) => {
    if (Math.abs(e.deltaY) < 30) return;
    const panel = document.querySelector('.reader-panel');
    if (panel) {
      const atBottom = panel.scrollTop + panel.clientHeight >= panel.scrollHeight - 8;
      const atTop = panel.scrollTop <= 2;
      // Inside a long README, first let the panel scroll; only switch when
      // there is nowhere left to scroll (scroll-snap feel).
      if (e.deltaY > 0 && !atBottom) return;
      if (e.deltaY < 0 && !atTop) return;
    }
    e.preventDefault();
    if (reader._lock) return;
    reader._lock = true;
    setTimeout(() => { reader._lock = false; }, 420);
    if (e.deltaY > 0) readerNext(); else readerPrev();
  }, { passive: false });
  // touch swipe
  let ty = 0;
  mask.addEventListener('touchstart', (e) => { ty = e.touches[0].clientY; }, { passive: true });
  mask.addEventListener('touchend', (e) => {
    const dy = e.changedTouches[0].clientY - ty;
    if (Math.abs(dy) > 60) { if (dy < 0) readerNext(); else readerPrev(); }
  }, { passive: true });
  document.addEventListener('keydown', readerKeyHandler);
  startDwellTracking(fullName);
}
function readerKeyHandler(e) {
  if (!document.querySelector('.reader-mask')) { document.removeEventListener('keydown', readerKeyHandler); return; }
  if (e.key === 'ArrowDown' || e.key === 'PageDown' || e.key === ' ') { e.preventDefault(); readerNext(); }
  else if (e.key === 'ArrowUp' || e.key === 'PageUp') { e.preventDefault(); readerPrev(); }
  else if (e.key === 'Escape') closeReader();
}
function readerNext() {
  if (reader.index + 1 >= reader.items.length) { toast('已经是最后一个'); return; }
  reader.index += 1; renderReaderPanel();
}
function readerPrev() {
  if (reader.index <= 0) { toast('已经是第一个'); return; }
  reader.index -= 1; renderReaderPanel();
}
async function renderReaderPanel() {
  if (!reader.root) return;
  const full = reader.items[reader.index];
  reader.root.innerHTML = '';
  const loading = el('div', { class: 'reader-panel reader-loading' }, el('span', { class: 'spin' }), ' 加载中…');
  reader.root.appendChild(loading);
  try {
    const d = await api('/api/detail?full_name=' + encodeURIComponent(full) + '&force=0');
    const r = d.repo || {}; const rel = d.release || {};
    const bg = r.preview_image ? `url(${r.preview_image})` : '';
    reader.root.innerHTML = '';
    const panel = el('div', { class: 'reader-panel' });
    const head = el('div', { class: 'reader-head' },
      el('div', { class: 'reader-title' }, el('h2', {}, r.full_name || full)),
      el('div', { class: 'reader-meta' },
        r.language ? el('span', { class: 'chip', text: r.language }) : null,
        el('span', { text: '★ ' + fmtStars(r.stars) }),
        el('span', { text: 'fork ' + fmtStars(r.forks) }),
        r.pushed_at ? el('span', { text: timeAgo(r.pushed_at) }) : null,
        el('span', { class: 'muted', text: `第 ${reader.index + 1} / ${reader.items.length} 个` })));
    const cover = el('div', { class: 'reader-cover', style: bg ? { backgroundImage: bg } : {} },
      !r.preview_image ? el('div', { class: 'reader-cover-fallback', text: r.full_name }) : null);
    const body = el('div', { class: 'reader-body' });
    if (r.description) body.appendChild(el('p', { class: 'reader-desc', text: r.description }));
    if (d.summary) body.appendChild(el('div', { class: 'hint-box' }, el('div', { text: d.summary })));
    // Direct downloads inside the reader: the recommended release asset
    // (or, when there is no release, the source bundle). No modal hop.
    const assets = ((rel.assets || [])).filter(a => !a.meta);
    assets.sort((a, b) => Number(b.recommended) - Number(a.recommended));
    const best = assets[0];
    body.appendChild(el('div', { class: 'reader-actions' },
      best
        ? el('button', { class: 'btn primary', onclick: () => startDownload(full, 'release', best.name) },
            '下载 ' + best.name.slice(0, 28) + (best.name.length > 28 ? '…' : ''))
        : el('button', { class: 'btn primary', onclick: () => startDownload(full, 'source', '') }, '下载源码'),
      el('button', { class: 'btn', onclick: () => openDetail(full) }, '全部资产 / 详情'),
      el('a', { class: 'btn', href: r.html_url, target: '_blank' }, 'GitHub ↗'),
      el('button', { class: 'btn', onclick: readerNext }, '下一个 ↓')));
    body.appendChild(el('div', { class: 'section-title' }, 'README'));
    if (d.readme_html) body.appendChild(el('div', { class: 'readme md reader-readme', html: d.readme_html }));
    else body.appendChild(el('pre', { class: 'readme reader-readme', text: (d.readme || '').slice(0, 40000) || '（无 README）' }));
    panel.appendChild(head); panel.appendChild(cover); panel.appendChild(body);
    reader.root.appendChild(panel);
    startDwellTracking(full);
  } catch (e) {
    reader.root.innerHTML = '';
    reader.root.appendChild(el('div', { class: 'reader-panel reader-loading' }, '加载失败：' + e.message));
  }
}
function closeReader() {
  document.removeEventListener('keydown', readerKeyHandler);
  const mr = document.getElementById('modal-root'); mr.innerHTML = '';
  stopDwellTracking();
}

// ---------- detail modal ----------
async function openDetail(fullName) {
  showModal(el('div', { class: 'modal' }, el('div', { class: 'empty' }, el('span', { class: 'spin' }), ' 加载中…')));
  try { await openDetailInner(fullName, false); }
  catch (e) { showModal(el('div', { class: 'modal' }, el('h2', {}, '出错'), el('p', { text: e.message }), closeButton())); }
}
async function openDetailInner(fullName, force) {
  const d = await api('/api/detail?full_name=' + encodeURIComponent(fullName) + (force ? '&force=1' : ''));
  const r = d.repo || {}; const rel = d.release || {};
  const root = el('div', { class: 'modal' });
  root.appendChild(el('div', { class: 'modal-head' },
    el('div', {}, el('h2', {}, r.full_name || fullName),
      el('div', { class: 'muted', style: { display: 'flex', gap: '8px', flexWrap: 'wrap' } },
        r.language ? el('span', { text: r.language }) : null,
        el('span', { text: '★ ' + fmtStars(r.stars) + ' · fork ' + fmtStars(r.forks) }),
        r.created_at ? el('span', { text: '创建 ' + r.created_at.slice(0, 10) }) : null,
        r.pushed_at ? el('span', { text: '更新 ' + r.pushed_at.slice(0, 10) }) : null)),
    closeButton()));
  if (r.description) root.appendChild(el('p', { text: r.description }));
  if (d.summary) root.appendChild(el('div', { class: 'hint-box' }, el('div', { class: 'section-title', style: { margin: '0 0 4px' } }, '中文摘要（AI 可选，已配置翻译源）'), el('div', { text: d.summary })));
  if (r.downloaded_at) root.appendChild(el('div', { class: 'hint-box' }, el('div', { text: '已下载到：' + (r.download_path || '') })));
  root.appendChild(el('div', { class: 'section-title' }, '安装包（Releases）'));
  if (rel.error) root.appendChild(el('div', { class: 'muted', text: '读取 Release 失败：' + rel.error }));
  else if (!rel.has_release) root.appendChild(el('div', { class: 'muted', text: '该仓库没有 Release，可用源码下载。' }));
  else {
    const assets = (rel.assets || []).filter(a => !a.meta);
    assets.sort((a, b) => Number(b.recommended) - Number(a.recommended));
    if (!assets.length) root.appendChild(el('div', { class: 'muted', text: '最新 Release 没有可下载资产，可用源码下载。' }));
    else assets.slice(0, 12).forEach(a => root.appendChild(el('div', { class: 'asset-row' + (a.recommended ? ' reco' : '') },
      el('div', {}, el('div', {}, a.recommended ? el('span', { class: 'chip on', text: '本机推荐' }) : null, el('span', { text: ' ' + a.name })),
        el('div', { class: 'muted', text: [a.platform, a.arch, fmtBytes(a.size)].filter(Boolean).join(' · ') })),
      el('button', { class: 'btn primary', onclick: () => startDownload(fullName, 'release', a.name) }, '下载'))));
  }
  root.appendChild(el('div', { class: 'section-title' }, '源码'));
  root.appendChild(el('div', { class: 'btn-primary-row' },
    el('button', { class: 'btn', onclick: () => startDownload(fullName, 'source', '') }, '下载源码并生成使用说明'),
    el('button', { class: 'btn ghost', onclick: () => openDetailInner(fullName, true).catch(e => toast(e.message)) }, '刷新'),
    el('a', { class: 'btn ghost', href: r.html_url, target: '_blank' }, '在 GitHub 打开 ↗')));
  root.appendChild(el('div', { class: 'section-title' }, 'README'));
  if (d.readme_html) {
    root.appendChild(el('div', { class: 'readme md' , html: d.readme_html }));
  } else {
    root.appendChild(el('pre', { class: 'readme', text: (d.readme || '').slice(0, 60000) || (d.readme_error ? '读取失败：' + d.readme_error : '（无 README）') }));
  }
  showModal(root);
  startDwellTracking(fullName);
}
// ---- dwell tracking (KuaiRand "effective play time" idea, Gitube's rule) ----
// A "read" only counts when the detail modal is open AND the window is
// visible + focused, for more than 30 seconds; reported once per repo/24h.
function startDwellTracking(fullName) {
  stopDwellTracking();
  const started = performance.now();
  let active = 0;
  let last = started;
  const tick = () => {
    const now = performance.now();
    const visible = !document.hidden && document.hasFocus();
    if (visible) active += now - last;
    last = now;
    if (active >= 30000) {
      stopDwellTracking();
      api('/api/feedback', { json: { full_name: fullName, action: 'dwell' } }).catch(() => {});
    }
  };
  window._dwellTimer = setInterval(tick, 5000);
  window._dwellStop = () => clearInterval(window._dwellTimer);
}
function stopDwellTracking() {
  if (window._dwellTimer) { clearInterval(window._dwellTimer); window._dwellTimer = null; }
}
function startDownload(fullName, kind, asset) {
  showModal(el('div', { class: 'modal' }, el('h2', {}, '下载 ' + fullName), el('div', { class: 'muted' }, el('span', { class: 'spin' }), ' 准备中…')));
  api('/api/download', { json: { full_name: fullName, kind, asset } }).then(d => {
    const key = d.download_key;
    const box = el('div', { class: 'modal' });
    const line = el('div', { text: '连接中…' });
    const bar = el('div', { class: 'progress' }, el('div', {}));
    box.appendChild(el('h2', {}, '下载 ' + fullName)); box.appendChild(line); box.appendChild(bar); box.appendChild(closeButton());
    showModal(box);
    const timer = setInterval(async () => {
      try {
        const s = await api('/api/download/status', { json: { key } });
        const p = s.progress || {};
        const pct = p.total ? Math.min(100, Math.round((p.done || 0) / p.total * 100)) : 0;
        bar.firstChild.style.width = pct + '%'; line.textContent = p.stage || '';
        if (s.result) {
          clearInterval(timer);
          if (s.result.ok) {
            box.innerHTML = ''; box.appendChild(el('h2', {}, '已下载'));
            box.appendChild(el('div', { class: 'hint-box' }, el('div', { text: '位置：' + s.result.path }),
              ...(s.result.hints ? [el('div', { class: 'muted', text: '使用说明：' + s.result.hints.hints_path }),
                ...((s.result.next_steps && s.result.next_steps.length ? s.result.next_steps : (s.result.hints.commands || []).slice(0, 3)).map(c => el('div', { class: 'mono', text: c })),
                el('div', { class: 'btn-primary-row' }, el('button', { class: 'btn sm', onclick: () => window.chrome?.webview?.postMessage('open-downloads') }, '打开下载目录')))] : [])));
            box.appendChild(el('div', { class: 'btn-primary-row' }, el('button', { class: 'btn', onclick: () => { closeModal(); refreshUpdateBadge(); } }, '关闭')));
          } else {
            box.innerHTML = ''; box.appendChild(el('h2', {}, '下载失败')); box.appendChild(el('p', { text: s.result.error || '未知错误' }));
            const atts = s.result.attempts || [];
            if (atts.length) {
              box.appendChild(el('div', { class: 'section-title' }, '尝试过的地址（镜像按顺序回退）'));
              for (const a of atts) {
                box.appendChild(el('div', { class: 'asset-row' + (a.ok ? ' reco' : '') },
                  el('div', {}, el('div', { class: 'mono', text: a.url }),
                    el('div', { class: 'muted', text: (a.ok ? '成功' : '失败') + (a.error ? ' · ' + a.error : '') }))));
              }
            }
            box.appendChild(closeButton());
          }
        }
      } catch (e) { clearInterval(timer); line.textContent = '状态查询失败：' + e.message; }
    }, 600);
  }).catch(e => showModal(el('div', { class: 'modal' }, el('h2', {}, '下载失败'), el('p', { text: e.message }), closeButton())));
}
function showModal(node) {
  const root = document.getElementById('modal-root'); root.innerHTML = '';
  const mask = el('div', { class: 'modal-mask', onclick: (e) => { if (e.target === mask) closeModal(); } }, node);
  root.appendChild(mask);
}
function closeModal() { stopDwellTracking(); document.getElementById('modal-root').innerHTML = ''; }
function closeButton() { return el('button', { class: 'close', title: '关闭', onclick: closeModal }, '×'); }

// ---------- view switching ----------
function switchView(view) {
  document.querySelectorAll('.nav-item').forEach(x => x.classList.toggle('active', x.dataset.view === view));
  state.view = view;
  const views = { explore: renderExplore, updates: renderUpdates, downloads: renderDownloads, settings: renderSettings };
  (views[view] || renderExplore)();
}
document.querySelectorAll('.nav-item').forEach(t => t.addEventListener('click', () => switchView(t.dataset.view)));
document.getElementById('search-btn').addEventListener('click', async () => {
  state.feed.query = document.getElementById('search').value.trim();
  resetFeed();
  switchView('explore');
  if (state.feed.query) await renderSearchResults(state.feed.query);
});
async function renderSearchResults(q) {
  const main = document.getElementById('main');
  const rows = (await api('/api/search?q=' + encodeURIComponent(q) + '&limit=30')).items || [];
  main.innerHTML = '';
  main.appendChild(el('div', { class: 'feed-head' },
    el('div', { class: 'feed-title' }, '搜索：' + q),
    el('div', { class: 'feed-sub' }, rows.length + ' 个结果'),
    el('button', { class: 'btn', style: { marginLeft: 'auto' }, onclick: () => {
      state.feed.query = ''; switchView('explore');
    } }, '清除搜索')));
  const grid = el('div', { class: 'grid' });
  main.appendChild(grid);
  for (const r of rows) grid.appendChild(repoCard(r));
}
document.getElementById('search').addEventListener('keydown', (e) => {
  if (e.key === 'Enter') { document.getElementById('search-btn').click(); }
});

(async function boot() {
  try { state.config = await api('/api/config'); } catch (e) {}
  refreshStatus(); refreshUpdateBadge(); renderSidebar(); renderExplore();
  setInterval(refreshStatus, 8000);
  setInterval(refreshUpdateBadge, 60000);
})();
const inShell = !!(window.chrome && window.chrome.webview && window.chrome.webview.postMessage);
if (inShell) {
  const statusEl = document.getElementById('status');
  if (statusEl) statusEl.appendChild(el('button', { class: 'pill', onclick: () => window.chrome.webview.postMessage('open-downloads') }, '打开下载目录'));
}

