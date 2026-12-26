/* ToolRadar UI — vanilla JS, no build step.
 *
 * Two top-level experiences:
 *  - 探索 (explore): an endless feed. Paginates /api/feed with a cursor and
 *    a `seen` set (so items never repeat), appends on scroll, supports the
 *    刷一刷 (refresh) gesture which re-ranks with fresh heat.
 *  - 更新 (updates): the update inbox for downloaded tools. Shows latest tag
 *    vs installed tag, release announcement text, and "mark seen".
 *
 * Design goal: dark, calm, big readable cards, one primary action per card.
 * Everything else (detail modal, download progress, settings) stays compact.
 */
'use strict';

const TOKEN = (location.hash.match(/token=([^&]+)/) || [])[1]
  || (new URLSearchParams(location.search).get('token') || '');

const state = {
  view: 'explore',
  feed: { items: [], seen: new Set(), offset: 0, hasMore: true, loading: false, sort: 'rising', query: '' },
  config: null,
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
  if (!res.ok) {
    const msg = (data && (data.error || data.message)) || ('HTTP ' + res.status);
    throw new Error(msg);
  }
  return data;
}

function toast(msg, ms) {
  const t = document.getElementById('toast');
  t.textContent = msg;
  t.classList.add('show');
  clearTimeout(toast._t);
  toast._t = setTimeout(() => t.classList.remove('show'), ms || 2400);
}

const fmtStars = (n) => {
  if (n === null || n === undefined) return '0';
  if (n >= 1000) return (n / 1000).toFixed(n >= 10000 ? 0 : 1) + 'k';
  return String(n);
};
const fmtBytes = (n) => {
  if (!n) return '';
  const u = ['B', 'KB', 'MB', 'GB'];
  let i = 0; let v = n;
  while (v >= 1024 && i < u.length - 1) { v /= 1024; i++; }
  return v.toFixed(1) + u[i];
};
const esc = (s) => String(s).replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

// ---------- top status ----------
async function refreshStatus() {
  const box = document.getElementById('status');
  try {
    const s = await api('/api/stats');
    box.textContent = '';
    if (s.discover && s.discover.running) {
      box.appendChild(el('span', { class: 'pill', text: '抓取中…' }));
    }
    box.appendChild(el('span', { class: 'pill', title: '总收录 / 今日推荐 / 收藏',
      text: `${s.total_repos} 工具 · 今日 ${s.today_count} · ★ ${s.favorites}` }));
    const btn = el('button', { class: 'pill', onclick: async () => {
      try { await api('/api/discover/run', { json: {} }); toast('已开始抓取'); refreshStatus(); }
      catch (e) { toast(e.message); }
    } }, s.discover && s.discover.running ? '抓取中…' : '抓取');
    if (s.discover && s.discover.running) btn.disabled = true;
    box.appendChild(btn);
    if (s.token_source === 'none') {
      box.appendChild(el('span', { class: 'badge amber', title: '未配置 GitHub Token：搜索限速 10 次/分钟',
        text: '未配置 Token', onclick: () => switchView('settings'), style: { cursor: 'pointer' } }));
    }
  } catch (e) {
    box.textContent = '服务未连接';
  }
}

async function refreshUpdateBadge() {
  try {
    const inv = await api('/api/updates');
    state.updateCount = inv.new_count || 0;
    const dot = document.getElementById('update-dot');
    if (dot) dot.hidden = state.updateCount === 0;
    const tab = document.querySelector('.tab[data-view=updates]');
    if (tab) tab.title = state.updateCount ? `${state.updateCount} 个更新` : '没有更新';
  } catch (e) { /* silent */ }
}

// ---------- EXPLORE (endless feed) ----------
async function renderExplore() {
  const main = document.getElementById('main');
  main.innerHTML = '';
  const wrap = el('div', { class: 'wrap' });
  main.appendChild(wrap);

  const head = el('div', { class: 'feed-head' },
    el('div', {},
      el('div', { class: 'feed-title' }, '探索'),
      el('div', { class: 'feed-sub' }, '新出的、正在火的 GitHub 工具 —— 往下刷，总能刷到新的')),
    el('div', { class: 'seg' },
      ...[['rising', '正在火'], ['new', '最新'], ['stars', '高星']].map(([k, label]) =>
        el('button', { class: state.feed.sort === k ? 'on' : '', onclick: () => {
          state.feed.sort = k; state.feed.items = []; state.feed.seen = new Set();
          state.feed.offset = 0; state.feed.hasMore = true;
          renderExplore();
        } }, label)))
  );
  wrap.appendChild(head);

  const searchRow = el('div', { class: 'toolbar' },
    el('input', { type: 'search', placeholder: '按名称/描述筛选（本地库）', value: state.feed.query,
      oninput: (e) => { state.feed.query = e.target.value; } }),
    el('button', { class: 'btn', onclick: () => {
      state.feed.items = []; state.feed.seen = new Set(); state.feed.offset = 0; state.feed.hasMore = true;
      loadFeedPage();
    } }, '搜索'),
    el('button', { class: 'btn ghost', onclick: refreshFeed }, '刷一刷')
  );
  wrap.appendChild(searchRow);

  state.feed.list = el('div', {});
  wrap.appendChild(state.feed.list);
  for (const r of state.feed.items) state.feed.list.appendChild(newsCard(r));

  state.feed.end = el('div', { class: 'end-cap' });
  wrap.appendChild(state.feed.end);

  // infinite scroll: when the bottom sentinel enters view, fetch next page.
  if (window._scrollObs) window._scrollObs.disconnect();
  window._scrollObs = new IntersectionObserver((entries) => {
    for (const en of entries) {
      if (en.isIntersecting) loadFeedPage();
    }
  }, { root: main, rootMargin: '400px' });
  window._scrollObs.observe(state.feed.end);

  if (state.feed.items.length === 0) await loadFeedPage();
  else state.feed.end.textContent = '';
}

async function loadFeedPage() {
  const f = state.feed;
  if (f.loading || !f.hasMore) return;
  f.loading = true;
  if (f.end) f.end.innerHTML = '<span class="spin"></span> 正在加载更多…';
  try {
    const params = new URLSearchParams({ limit: '24', sort: f.sort, offset: String(f.offset) });
    if (f.seen.size) params.set('seen', Array.from(f.seen).join(','));
    if (f.query) params.set('search', f.query);
    // When the local pool is exhausted, ask the server to pull one fresh
    // batch from GitHub before answering (keeps the "刷不完" promise alive).
    if (f.offset > 0 && !f.hasMore) {
      const more = await api('/api/feed/more?' + params.toString());
      for (const r of more.items) {
        f.items.push(r); f.seen.add(r.full_name);
        if (f.list) f.list.appendChild(newsCard(r));
      }
      f.offset = more.offset; f.hasMore = more.has_more;
      if (f.end) f.end.textContent = f.hasMore ? '' : '— 已经到底了 —';
      return;
    }
    const data = await api('/api/feed?' + params.toString());
    for (const r of data.items) {
      f.items.push(r); f.seen.add(r.full_name);
      if (f.list) f.list.appendChild(newsCard(r));
    }
    f.offset = data.offset;
    f.hasMore = data.has_more;
    if (f.end) f.end.textContent = f.hasMore ? '' : '— 已经到底了 —';
  } catch (e) {
    if (f.end) f.end.textContent = '加载失败：' + e.message;
  } finally {
    f.loading = false;
  }
}

async function refreshFeed() {
  const f = state.feed;
  f.items = []; f.seen = new Set(); f.offset = 0; f.hasMore = true;
  if (f.list) f.list.innerHTML = '';
  await loadFeedPage();
  toast('已刷新');
}

function newsCard(r) {
  const reasons = Array.isArray(r.score_reason) ? r.score_reason : [];
  const topics = Array.isArray(r.topics) ? r.topics : [];
  const age = r.created_at ? (Date.now() - Date.parse(r.created_at)) / 86400000 : 0;
  const vel = age > 0 ? (r.stars / age) : 0;
  return el('div', { class: 'news-card', onclick: (e) => {
      if (e.target.closest('button') || e.target.closest('a')) return;
      openDetail(r.full_name);
    } },
    el('div', { class: 'heat' },
      el('span', { class: 'badge purple', text: '🔥 ' + (vel > 0 ? vel.toFixed(0) : '0') + ' 星/天' }),
      reasons.slice(0, 2).map(x => el('span', { class: 'badge gray', text: x })),
      r.downloaded ? el('span', { class: 'badge green', text: '已下载' }) : null
    ),
    el('div', { class: 'card-title' },
      el('span', { class: 'repo', text: r.full_name }),
      el('span', { class: 'stars', text: '★ ' + fmtStars(r.stars) })
    ),
    el('div', { class: 'meta' },
      r.language ? el('span', { class: 'badge gray', text: r.language }) : null,
      ...topics.slice(0, 4).map(t => el('span', { class: 'badge gray', text: '#' + t })),
      r.created_at ? el('span', { text: '创建 ' + r.created_at.slice(0, 10) }) : null
    ),
    el('div', { class: 'card-desc', text: r.description || '（无描述）' }),
    el('div', { class: 'row' },
      el('button', { class: 'btn primary', onclick: () => openDetail(r.full_name) }, '查看 / 下载'),
      el('button', { class: 'btn', onclick: async () => {
        await api('/api/favorites', { json: { full_name: r.full_name, on: true } });
        toast('已收藏'); refreshStatus();
      } }, '收藏'),
      el('button', { class: 'btn ghost', onclick: async () => {
        await api('/api/dismiss', { json: { full_name: r.full_name } });
        toast('已忽略，将不再出现');
        state.feed.seen.add(r.full_name);
        if (state.feed.list) state.feed.list.querySelectorAll('.news-card').forEach(n => {
          if (n.textContent.includes(r.full_name)) n.remove();
        });
      } }, '忽略'),
      el('a', { class: 'link', href: r.html_url, target: '_blank' }, 'GitHub ↗')
    )
  );
}

// ---------- UPDATES (installed tools inbox) ----------
async function renderUpdates() {
  const main = document.getElementById('main');
  main.innerHTML = '';
  const wrap = el('div', { class: 'wrap wide' });
  main.appendChild(wrap);

  wrap.appendChild(el('div', { class: 'feed-head' },
    el('div', {},
      el('div', { class: 'feed-title' }, '更新'),
      el('div', { class: 'feed-sub' }, '你下载过的工具有没有新版本，以及每个版本改了什么')),
    el('button', { class: 'btn', onclick: async () => {
      toast('正在检查更新…');
      try {
        const r = await api('/api/updates/check');
        toast(`检查了 ${r.checked} 个，发现 ${r.updated} 个新版本`);
        renderUpdates(); refreshUpdateBadge();
      } catch (e) { toast(e.message); }
    } }, '检查更新')
  ));

  const inv = await api('/api/updates');
  if (!inv.items.length) {
    wrap.appendChild(el('div', { class: 'empty' },
      '还没有下载过工具。去「探索」找一个，点「查看 / 下载」装一个回来，这里就会出现它的更新。'));
    return;
  }
  for (const it of inv.items) wrap.appendChild(updateCard(it));
}

function updateCard(it) {
  const anns = Array.isArray(it.announcements) ? it.announcements : [];
  const isSource = it.kind === 'source';
  const card = el('div', { class: 'upd-card' + (it.has_update && !it.update_seen ? ' new' : '') });
  card.appendChild(el('div', { class: 'upd-head' },
    el('span', { class: 'upd-name', text: it.full_name }),
    it.has_update
      ? el('span', { class: 'badge green', text: '有新版本' })
      : el('span', { class: 'badge gray', text: '已是最新' }),
    it.kind === 'source' ? el('span', { class: 'badge gray', text: '源码' }) : el('span', { class: 'badge gray', text: '发布包' })
  ));
  card.appendChild(el('div', { class: 'upd-ver' },
    el('span', { text: '已装：' + (it.tag || '（未知）') }),
    it.latest_tag ? el('span', { text: '→' }) : null,
    it.latest_tag ? el('span', { class: 'new-tag', text: '最新：' + it.latest_tag }) : null
  ));
  if (it.local_path) card.appendChild(el('div', { class: 'kv', text: '位置：' + it.local_path }),
    el('div', { class: 'kv' }));
  if (it.last_checked) card.appendChild(el('div', { class: 'kv', text: '上次检查：' + it.last_checked.substring(0, 19).replace('T', ' ') }));
  if (anns.length) {
    card.appendChild(el('div', { class: 'section-title' }, '更新公告'));
    card.appendChild(el('div', { class: 'upd-notes', text: anns[0].body || '（该版本没有公告文字）' }));
    if (anns.length > 1) {
      card.appendChild(el('div', { class: 'kv', style: { marginTop: '6px' },
        text: `（还有 ${anns.length - 1} 个旧版本的公告）` }));
    }
  }
  card.appendChild(el('div', { class: 'row' },
    it.has_update ? el('button', { class: 'btn primary', onclick: () => {
        // Re-download latest: source = clone latest pull, release = best asset.
        startDownload(it.full_name, isSource ? 'source' : 'release', '');
      } }, isSource ? '更新源码' : '下载新版本') : null,
    el('button', { class: 'btn', onclick: () => openDetail(it.full_name) }, '查看详情'),
    el('button', { class: 'btn ghost', onclick: async () => {
        await api('/api/updates/seen', { json: { full_name: it.full_name } });
        renderUpdates(); refreshUpdateBadge();
      } }, '标为已读')
  ));
  return card;
}

// ---------- downloads (raw history) ----------
async function renderDownloads() {
  const main = document.getElementById('main'); main.innerHTML = '';
  const wrap = el('div', { class: 'wrap' }); main.appendChild(wrap);
  const data = await api('/api/downloads');
  if (!data.items.length) { wrap.appendChild(el('div', { class: 'empty', text: '还没有下载记录。' })); return; }
  for (const d of data.items) {
    wrap.appendChild(el('div', { class: 'card' },
      el('div', {}, el('b', {}, d.full_name),
        el('span', { class: 'badge ' + (d.status === 'done' ? 'green' : 'gray'), text: d.status, style: { marginLeft: '8px' } })),
      el('div', { class: 'muted', text: d.asset_name + (d.tag ? ' · ' + d.tag : '') }),
      d.local_path ? el('div', { class: 'kv', text: '位置：' + d.local_path }) : null,
      d.error ? el('div', { class: 'kv', text: '错误：' + d.error }) : null,
      el('div', { class: 'kv', text: d.finished_at || d.started_at || '' })
    ));
  }
}

// ---------- settings ----------
async function renderSettings() {
  const main = document.getElementById('main'); main.innerHTML = '';
  const wrap = el('div', { class: 'wrap' }); main.appendChild(wrap);
  try { state.config = await api('/api/config'); } catch (e) { wrap.appendChild(el('div', { class: 'empty', text: e.message })); return; }
  const c = state.config;
  const box = el('div', { class: 'grid2' });

  const left = el('div', { class: 'card' },
    el('h3', {}, 'GitHub 访问'),
    el('div', { class: 'muted', text: 'Token 来源：' + (c.token_source === 'saved' ? '已保存（DPAPI 加密）' : c.token_source === 'env' ? '环境变量' : '未配置（限速 10 次/分钟）') }),
    el('div', { class: 'field' },
      el('label', { text: 'GitHub Token（只需公开仓库读取权限；留空 = 不改）' }),
      el('input', { type: 'password', id: 'token-input', placeholder: 'ghp_... 或 github_pat_...' })),
    el('div', { class: 'row' },
      el('button', { class: 'btn primary', onclick: async () => {
        const tok = document.getElementById('token-input').value.trim();
        try { await api('/api/config', { json: { token: tok } }); toast(tok ? 'Token 已保存' : 'Token 已清除'); renderSettings(); refreshStatus(); }
        catch (e) { toast(e.message); }
      } }, '保存 Token')),
    el('div', { class: 'section-title' }, '下载目录'),
    el('div', { class: 'field' }, el('input', { type: 'text', id: 'target-dir', value: c.target_dir || '', placeholder: c.target_dir_effective })),
    el('div', { class: 'row' },
      el('button', { class: 'btn', onclick: async () => {
        await api('/api/config', { json: { target_dir: document.getElementById('target-dir').value.trim() } });
        toast('已保存'); renderSettings();
      } }, '保存目录'),
      el('span', { class: 'muted', text: '留空 = 默认 ' + c.target_dir_effective }))
  );

  const right = el('div', { class: 'card' },
    el('h3', {}, '推荐与抓取'),
    el('div', { class: 'field' }, el('label', { text: '语言（逗号分隔）' }),
      el('input', { type: 'text', id: 'pref-langs', value: (c.prefs?.languages || []).join(', ') })),
    el('div', { class: 'field' }, el('label', { text: '主题/领域（逗号分隔）' }),
      el('input', { type: 'text', id: 'pref-topics', value: (c.prefs?.topics || []).join(', ') })),
    el('div', { class: 'grid2' },
      el('div', { class: 'field' }, el('label', { text: '最小 Star' }),
        el('input', { type: 'number', id: 'pref-stars', value: c.prefs?.min_stars ?? 20 })),
      el('div', { class: 'field' }, el('label', { text: '新项目天数' }),
        el('input', { type: 'number', id: 'pref-age', value: c.prefs?.max_age_days ?? 30 }))),
    el('div', { class: 'grid2' },
      el('div', { class: 'field' }, el('label', { text: '每日推荐数量' }),
        el('input', { type: 'number', id: 'pref-limit', value: c.daily_limit ?? 60 })),
      el('div', { class: 'field' }, el('label', { text: '每天几点抓取（0-23）' }),
        el('input', { type: 'number', id: 'pref-hour', value: c.daily_hour ?? 9 }))),
    el('div', { class: 'row' }, el('button', { class: 'btn primary', onclick: savePrefs }, '保存偏好'))
  );

  wrap.appendChild(box); box.appendChild(left); box.appendChild(right);
}

async function savePrefs() {
  const split = (s) => s.split(/[,，]/).map(x => x.trim()).filter(Boolean);
  const body = {
    daily_limit: parseInt(document.getElementById('pref-limit').value || '60', 10),
    daily_hour: parseInt(document.getElementById('pref-hour').value || '9', 10),
    prefs: {
      languages: split(document.getElementById('pref-langs').value),
      topics: split(document.getElementById('pref-topics').value),
      min_stars: parseInt(document.getElementById('pref-stars').value || '20', 10),
      max_age_days: parseInt(document.getElementById('pref-age').value || '30', 10),
    }
  };
  try { await api('/api/config', { json: body }); toast('已保存偏好'); }
  catch (e) { toast(e.message); }
}

// ---------- detail modal ----------
async function openDetail(fullName) {
  showModal(el('div', { class: 'modal' }, el('div', { class: 'empty' }, el('span', { class: 'spin' }), ' 加载中…')));
  try { await openDetailInner(fullName, false); }
  catch (e) { showModal(el('div', { class: 'modal' }, el('h2', {}, '出错'), el('p', { text: e.message }), closeButton())); }
}

async function openDetailInner(fullName, force) {
  const d = await api('/api/detail?full_name=' + encodeURIComponent(fullName) + (force ? '&force=1' : ''));
  const r = d.repo || {};
  const rel = d.release || {};
  const root = el('div', { class: 'modal' });
  root.appendChild(el('div', { class: 'modal-head' },
    el('div', {},
      el('h2', {}, r.full_name || fullName),
      el('div', { class: 'meta' },
        r.language ? el('span', { text: r.language + ' · ' }) : null,
        el('span', { text: '★ ' + fmtStars(r.stars) + ' · fork ' + fmtStars(r.forks) }),
        r.created_at ? el('span', { text: ' · 创建 ' + r.created_at.slice(0, 10) }) : null,
        r.pushed_at ? el('span', { text: ' · 更新 ' + r.pushed_at.slice(0, 10) }) : null)),
    closeButton())
  );
  if (r.description) root.appendChild(el('p', { class: 'card-desc', text: r.description }));

  if (r.downloaded_at) {
    root.appendChild(el('div', { class: 'hint-box' },
      el('div', { text: '已下载到：' + (r.download_path || '') }),
      el('div', { class: 'muted', text: '使用说明在下载目录的 使用说明.md' })));
  }

  root.appendChild(el('div', { class: 'section-title' }, '安装包（Releases）'));
  if (rel.error) root.appendChild(el('div', { class: 'muted', text: '读取 Release 失败：' + rel.error }));
  else if (!rel.has_release) root.appendChild(el('div', { class: 'muted', text: '该仓库没有 Release，可用源码下载。' }));
  else {
    const assets = (rel.assets || []).filter(a => !a.meta);
    assets.sort((a, b) => Number(b.recommended) - Number(a.recommended)
      || Number(b.platform === rel.platform) - Number(a.platform === rel.platform));
    if (!assets.length) root.appendChild(el('div', { class: 'muted', text: '最新 Release 没有可下载资产，可用源码下载。' }));
    else assets.slice(0, 12).forEach(a => {
      root.appendChild(el('div', { class: 'asset-row' + (a.recommended ? ' reco' : '') },
        el('div', {},
          el('div', {}, a.recommended ? el('span', { class: 'badge green', text: '本机推荐' }) : null,
            el('span', { text: a.name, style: { marginLeft: a.recommended ? '6px' : '0' } })),
          el('div', { class: 'muted', text: [a.platform, a.arch, fmtBytes(a.size)].filter(Boolean).join(' · ') })),
        el('button', { class: 'btn primary', onclick: () => startDownload(fullName, 'release', a.name) }, '下载')
      ));
    });
  }

  root.appendChild(el('div', { class: 'section-title' }, '源码'));
  root.appendChild(el('div', { class: 'row' },
    el('button', { class: 'btn', onclick: () => startDownload(fullName, 'source', '') }, '下载源码并生成使用说明'),
    el('button', { class: 'btn ghost', onclick: () => openDetailInner(fullName, true).catch(e => toast(e.message)) }, '刷新'),
    el('a', { class: 'link', href: r.html_url, target: '_blank' }, '在 GitHub 打开 ↗')
  ));

  root.appendChild(el('div', { class: 'section-title' }, 'README（原文）'));
  root.appendChild(el('pre', { class: 'readme',
    text: (d.readme || '').slice(0, 60000) || (d.readme_error ? '读取失败：' + d.readme_error : '（无 README）') }));

  showModal(root);
}

function startDownload(fullName, kind, asset) {
  showModal(el('div', { class: 'modal' }, el('h2', {}, '下载 ' + fullName),
    el('div', { class: 'muted' }, el('span', { class: 'spin' }), ' 准备中…')));
  api('/api/download', { json: { full_name: fullName, kind: kind, asset: asset } }).then(d => {
    const key = d.download_key;
    const box = el('div', { class: 'modal' });
    const line = el('div', { text: '连接中…' });
    const bar = el('div', { class: 'progress' }, el('div', {}));
    box.appendChild(el('h2', {}, '下载 ' + fullName));
    box.appendChild(line); box.appendChild(bar); box.appendChild(closeButton());
    showModal(box);
    const timer = setInterval(async () => {
      try {
        const s = await api('/api/download/status', { json: { key } });
        const p = s.progress || {};
        const pct = p.total ? Math.min(100, Math.round((p.done || 0) / p.total * 100)) : 0;
        bar.firstChild.style.width = pct + '%';
        line.textContent = p.stage || '';
        if (s.result) {
          clearInterval(timer);
          if (s.result.ok) {
            box.innerHTML = '';
            box.appendChild(el('h2', {}, '已下载'));
            box.appendChild(el('div', { class: 'hint-box' },
              el('div', { text: '位置：' + s.result.path }),
              ...(s.result.hints ? [
                el('div', { class: 'muted', text: '使用说明：' + s.result.hints.hints_path }),
                ...((s.result.next_steps && s.result.next_steps.length ? s.result.next_steps
                  : (s.result.hints.commands || []).slice(0, 3)).map(c => el('div', { class: 'mono', text: c })))
              ] : [])));
            box.appendChild(el('div', { class: 'row' },
              el('button', { class: 'btn', onclick: () => { closeModal(); refreshUpdateBadge(); } }, '关闭')));
          } else {
            box.innerHTML = '';
            box.appendChild(el('h2', {}, '下载失败'));
            box.appendChild(el('p', { text: s.result.error || '未知错误' }));
            box.appendChild(closeButton());
          }
        }
      } catch (e) { clearInterval(timer); line.textContent = '状态查询失败：' + e.message; }
    }, 600);
  }).catch(e => showModal(el('div', { class: 'modal' }, el('h2', {}, '下载失败'), el('p', { text: e.message }), closeButton())));
}

// ---------- modal helpers ----------
function showModal(node) {
  const root = document.getElementById('modal-root');
  root.innerHTML = '';
  const mask = el('div', { class: 'modal-mask', onclick: (e) => { if (e.target === mask) closeModal(); } }, node);
  root.appendChild(mask);
}
function closeModal() { document.getElementById('modal-root').innerHTML = ''; }
function closeButton() {
  return el('button', { class: 'close', title: '关闭', onclick: () => { closeModal(); } }, '×');
}

// ---------- view switching ----------
function switchView(view) {
  document.querySelectorAll('.tab').forEach(x => x.classList.toggle('active', x.dataset.view === view));
  state.view = view;
  const views = { explore: renderExplore, updates: renderUpdates, downloads: renderDownloads, settings: renderSettings };
  (views[view] || renderExplore)();
}
document.querySelectorAll('.tab').forEach(t => t.addEventListener('click', () => switchView(t.dataset.view)));

// ---------- boot ----------
(async function boot() {
  try { state.config = await api('/api/config'); } catch (e) {}
  refreshStatus();
  refreshUpdateBadge();
  renderExplore();
  setInterval(refreshStatus, 8000);
  setInterval(refreshUpdateBadge, 60000);
})();

// Desktop-shell bridge: inside WebView2 (ToolRadar.exe) the native window
// owns the download folder.
const inShell = !!(window.chrome && window.chrome.webview && window.chrome.webview.postMessage);
if (inShell) {
  const statusEl = document.getElementById('status');
  if (statusEl) statusEl.appendChild(el('button', { class: 'pill', onclick: () => window.chrome.webview.postMessage('open-downloads') }, '打开下载目录'));
}
