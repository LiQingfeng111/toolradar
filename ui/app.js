/* ToolRadar UI — vanilla JS, no build step.
 *
 * Design constraints:
 * - Works over plain HTTP from the local server; no framework needed.
 * - Every mutating feature goes through the same /api endpoints the CLI uses.
 * - Readable, not pretty: cards + inline actions first.
 */
'use strict';

// The shell can pass the token via the URL fragment (#token=...) or a
// query parameter (?token=...). Fragments are not sent to the server and
// are invisible in server logs; query params exist so that a native shell
// that cannot easily append to the fragment still works.
const TOKEN = (location.hash.match(/token=([^&]+)/) || [])[1]
  || (new URLSearchParams(location.search).get('token') || '');
const state = { view: 'today', items: [], total: 0, query: '', lang: '', config: null };

// ---------- helpers ----------
function el(tag, attrs, ...children) {
  const node = document.createElement(tag);
  if (attrs) {
    for (const [k, v] of Object.entries(attrs)) {
      if (k === 'class') node.className = v;
      else if (k === 'text') node.textContent = v;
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
  toast._t = setTimeout(() => t.classList.remove('show'), ms || 2600);
}

function fmtStars(n) {
  if (n === null || n === undefined) return '0';
  if (n >= 1000) return (n / 1000).toFixed(n >= 10000 ? 0 : 1) + 'k';
  return String(n);
}

function fmtBytes(n) {
  if (!n) return '';
  const u = ['B', 'KB', 'MB', 'GB'];
  let i = 0; let v = n;
  while (v >= 1024 && i < u.length - 1) { v /= 1024; i++; }
  return v.toFixed(1) + u[i];
}

// ---------- top bar / status ----------
async function refreshStatus() {
  const box = document.getElementById('status');
  try {
    const s = await api('/api/stats');
    box.textContent = '';
    if (s.discover && s.discover.running) {
      box.appendChild(el('span', { class: 'badge amber', text: '抓取中：' + (s.discover.stage || '准备') }));
    } else if (s.last_error) {
      box.appendChild(el('span', { class: 'badge amber', title: s.last_error, text: '上次抓取出错' }));
    }
    box.appendChild(el('span', { class: 'muted', text: `共 ${s.total_repos} 个工具 · 今日 ${s.today_count} · 收藏 ${s.favorites}` }));
    const btn = el('button', { onclick: async () => {
      try { await api('/api/discover/run', { json: {} }); toast('已开始抓取，请稍候…'); refreshStatus(); }
      catch (e) { toast('启动失败：' + e.message); }
    } }, s.discover && s.discover.running ? '抓取中…' : '立即抓取');
    if (s.discover && s.discover.running) btn.disabled = true;
    box.appendChild(btn);
  } catch (e) {
    box.textContent = '服务未连接：' + e.message;
  }
}

// ---------- views ----------
async function renderToday() {
  const main = document.getElementById('main');
  main.innerHTML = '';
  // Make it obvious which data directory the UI is reading and whether a
  // GitHub token is active; this is what tells the user why "抓取" might
  // return 0 new items.
  const health = await api('/api/health').catch(() => null);
  if (health) {
    const tokLabel = health.token_source === 'saved' ? '已保存（加密）' : health.token_source === 'env' ? '环境变量' : '未配置';
    const bar = el('div', { class: 'muted', style: 'margin-bottom:8px' },
      `数据目录：${health.home} · Token：${tokLabel}`);
    if (health.token_source === 'none') {
      bar.appendChild(el('span', { class: 'badge amber', style: 'margin-left:8px', text: '未配置 Token：搜索限速 10 次/分钟' }));
      bar.appendChild(el('button', { class: 'btn', style: 'margin-left:8px',
        onclick: () => document.querySelector('.tab[data-view=settings]').click() }, '去设置 Token'));
    }
    main.appendChild(bar);
    // Rate-limit snapshot (cheap cached call; shows remaining searches).
    try {
      const q = await api('/api/quota');
      if (q && q.search) {
        bar.appendChild(el('span', { style: 'margin-left:10px' },
          el('span', { class: 'badge ' + (q.search.remaining > 0 ? 'green' : 'amber'),
            text: `GitHub 搜索剩余 ${q.search.remaining}/${q.search.limit}` })));
      }
    } catch (e) {}
  }
  const bar = el('div', { class: 'toolbar' },
    el('input', { type: 'search', placeholder: '筛选工具（名称/描述）', value: state.query,
      oninput: async (e) => { state.query = e.target.value; await loadToday(); } }),
    el('select', { onchange: async (e) => { state.lang = e.target.value; await loadToday(); } },
      el('option', { value: '', text: '全部语言' }),
      ...(state.config?.prefs?.languages || []).map(l => el('option', { value: l, text: l }))),
    el('button', { class: 'btn', onclick: async () => { await api('/api/discover/run', { json: {} }); refreshStatus(); } }, '重新抓取'),
    el('span', { class: 'muted', id: 'today-count' })
  );
  main.appendChild(bar);
  const list = el('div', { id: 'list' });
  main.appendChild(list);
  await loadToday();
}

async function loadToday() {
  const params = new URLSearchParams({ limit: '60' });
  if (state.query) params.set('search', state.query);
  if (state.lang) params.set('lang', state.lang);
  try {
    const data = await api('/api/recommendations?' + params.toString());
    state.items = data.items;
    const list = document.getElementById('list');
    if (!list) return;
    const cnt = document.getElementById('today-count');
    if (cnt) cnt.textContent = `${data.total} 个推荐`;
    list.innerHTML = '';
    if (!data.items.length) {
      list.appendChild(el('div', { class: 'empty' },
        '还没有数据。点右上角「立即抓取」，或到设置里填 GitHub Token 后重试。'));
      return;
    }
    for (const r of data.items) list.appendChild(repoCard(r));
  } catch (e) {
    document.getElementById('list').innerHTML = `<div class="empty">加载失败：${escapeHtml(e.message)}</div>`;
  }
}

function repoCard(r) {
  const reasons = Array.isArray(r.score_reason) ? r.score_reason : [];
  const topics = Array.isArray(r.topics) ? r.topics : [];
  const card = el('div', { class: 'card' },
    el('h3', {},
      el('a', { class: 'link', href: r.html_url, target: '_blank', style: 'font-weight:600;font-size:15px;margin-left:0',
        onclick: () => api('/api/feedback', { json: { full_name: r.full_name, action: 'view' } }).catch(() => {}) },
        r.full_name),
      el('span', { class: 'muted', style: 'margin-left:8px', text: '★ ' + fmtStars(r.stars) })
    ),
    el('div', { class: 'meta' },
      r.language ? el('span', { class: 'badge gray', text: r.language }) : null,
      ...reasons.slice(0, 3).map(x => el('span', { class: 'badge', text: x })),
      ...topics.slice(0, 4).map(t => el('span', { class: 'badge gray', text: '#' + t })),
      r.downloaded ? el('span', { class: 'badge green', text: '已下载' }) : null
    ),
    el('div', { class: 'desc', text: r.description || '（无描述）' }),
    el('div', { class: 'row' },
      el('button', { class: 'btn primary', onclick: () => openDetail(r.full_name) }, '查看 / 下载'),
      el('button', { class: 'btn', onclick: async () => {
          await api('/api/favorites', { json: { full_name: r.full_name, on: true } });
          toast('已收藏'); loadToday(); refreshStatus();
      } }, '收藏'),
      el('button', { class: 'btn', onclick: async () => {
          await api('/api/dismiss', { json: { full_name: r.full_name } });
          toast('已忽略'); loadToday();
      } }, '忽略'),
      el('a', { class: 'link', href: r.html_url, target: '_blank' }, '在 GitHub 打开')
    )
  );
  return card;
}

// ---------- detail modal ----------
async function openDetail(fullName) {
  showModal(el('div', { class: 'modal' }, el('div', { class: 'empty', text: '加载中…' })));
  try {
    await openDetailInner(fullName, false);
  } catch (e) {
    showModal(el('div', { class: 'modal' }, el('h2', {}, '出错'),
      el('p', { text: e.message }), closeButton()));
  }
}

async function openDetailInner(fullName, force) {
  const d = await api('/api/detail?full_name=' + encodeURIComponent(fullName) + (force ? '&force=1' : ''));
  const r = d.repo || {};
  const rel = d.release || {};
  const root = el('div', { class: 'modal' });
  root.appendChild(el('div', { class: 'modal-head' },
    el('div', {}, el('h2', {}, r.full_name || fullName),
      el('div', { class: 'meta', style: 'color:#6b7280;font-size:12px' },
        (r.language ? el('span', { text: r.language + ' · ' }) : null),
        el('span', { text: '★ ' + fmtStars(r.stars) + ' · fork ' + fmtStars(r.forks) }),
        el('span', { text: ' · 创建 ' + (r.created_at || '').slice(0, 10) }),
        el('span', { text: ' · 更新 ' + (r.pushed_at || '').slice(0, 10) }))),
    closeButton()
  ));
  root.appendChild(el('p', { class: 'desc', text: r.description || '' }));

  // downloaded state
  if (r.downloaded_at) {
    const hb = el('div', { class: 'hint-box' },
      el('div', { text: '已下载到：' + (r.download_path || '') }),
      el('div', { class: 'muted', text: '使用说明见下载目录下的 使用说明.md（生成成功时）。' }));
    root.appendChild(hb);
  }

  // release assets
  const relBox = el('div', {});
  if (rel.error) relBox.appendChild(el('div', { class: 'muted', text: '读取 Release 失败：' + rel.error }));
  else if (rel.has_release === false || !rel.has_release) relBox.appendChild(el('div', { class: 'muted', text: '该仓库没有 Release，可用源码下载。' }));
  else {
    const assets = (rel.assets || []).filter(a => !a.meta);
    // Put the recommended (current-platform) asset first, then same-platform,
    // then everything else — matches what the user almost always wants.
    assets.sort((a, b) => Number(b.recommended) - Number(a.recommended)
      || Number(b.platform === rel.platform) - Number(a.platform === rel.platform));
    if (!assets.length) relBox.appendChild(el('div', { class: 'muted', text: '最新 Release 没有可下载资产，可用源码下载。' }));
    else assets.slice(0, 12).forEach(a => {
      relBox.appendChild(el('div', { class: 'asset-row' },
        el('div', {},
          el('div', {}, a.recommended ? el('span', { class: 'badge green', text: '推荐' }) : null,
            el('span', { text: a.name })),
          el('div', { class: 'muted', text: [a.platform, a.arch, fmtBytes(a.size)].filter(Boolean).join(' · ') })),
        el('button', { class: 'btn primary', onclick: () => startDownload(fullName, 'release', a.name) }, '下载')
      ));
    });
  }
  root.appendChild(el('div', { class: 'section-title' }, '安装包（Releases）'));
  root.appendChild(relBox);
  root.appendChild(el('div', { class: 'section-title' }, '源码'));
  root.appendChild(el('div', { class: 'row' },
    el('button', { class: 'btn', onclick: () => startDownload(fullName, 'source', '') }, '下载源码并生成使用说明'),
    el('button', { class: 'btn', onclick: () => openDetailInner(fullName, true).catch(e => toast(e.message)) }, '刷新'),
    el('a', { class: 'link', href: r.html_url, target: '_blank' }, '在 GitHub 打开')
  ));

  root.appendChild(el('div', { class: 'section-title' }, 'README（原文）'));
  const readmeBox = el('pre', { class: 'readme', text: (d.readme || '').slice(0, 60000) || (d.readme_error ? '读取失败：' + d.readme_error : '（无 README）') });
  root.appendChild(readmeBox);

  showModal(root);

  // remember download progress panel container
  if (window._dlBox) root.appendChild(window._dlBox);
}

function startDownload(fullName, kind, asset) {
  showModal(el('div', { class: 'modal' }, el('h2', {}, '下载 ' + fullName),
    el('div', { class: 'muted', text: '准备中…' })));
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
                el('div', { class: 'muted', style: 'margin-top:6px', text: '使用说明：' + s.result.hints.hints_path }),
                ...((s.result.next_steps && s.result.next_steps.length ? s.result.next_steps
                  : (s.result.hints.commands || []).slice(0, 3)).map(c => el('div', { style: 'font-family:monospace;font-size:12px', text: c })))
              ] : [])));
            box.appendChild(el('div', { class: 'row' },
              el('button', { class: 'btn', onclick: () => { closeModal(); loadToday(); refreshStatus(); } }, '关闭')));
          } else {
            box.innerHTML = '';
            box.appendChild(el('h2', {}, '下载失败'));
            box.appendChild(el('p', { text: s.result.error || '未知错误' }));
            box.appendChild(closeButton());
          }
        }
      } catch (e) { clearInterval(timer); line.textContent = '状态查询失败：' + e.message; }
    }, 600);
  }).catch(e => {
    showModal(el('div', { class: 'modal' }, el('h2', {}, '下载失败'), el('p', { text: e.message }), closeButton()));
  });
}

// ---------- favorites / downloads / settings ----------
async function renderFavorites() {
  const main = document.getElementById('main'); main.innerHTML = '';
  const data = await api('/api/favorites');
  if (!data.items.length) { main.appendChild(el('div', { class: 'empty', text: '还没有收藏。在今日发现里点「收藏」。' })); return; }
  for (const r of data.items) main.appendChild(repoCard(r));
}

async function renderDownloads() {
  const main = document.getElementById('main'); main.innerHTML = '';
  const data = await api('/api/downloads');
  if (!data.items.length) { main.appendChild(el('div', { class: 'empty', text: '还没有下载记录。' })); return; }
  const ul = el('ul', { class: 'downloads-list' });
  for (const d of data.items) {
    ul.appendChild(el('li', { class: 'card' },
      el('h3', {}, d.full_name, el('span', { class: 'badge ' + (d.status === 'done' ? 'green' : 'gray'), style: 'margin-left:8px', text: d.status })),
      el('div', { class: 'desc', text: d.asset_name + (d.tag ? ' · ' + d.tag : '') }),
      d.local_path ? el('div', { class: 'muted', text: '位置：' + d.local_path }) : null,
      d.error ? el('div', { class: 'muted', style: 'color:#b91c1c', text: '错误：' + d.error }) : null,
      el('div', { class: 'muted', text: (d.finished_at || d.started_at || '') })
    ));
  }
  main.appendChild(ul);
}

async function renderSettings() {
  const main = document.getElementById('main'); main.innerHTML = '';
  try { state.config = await api('/api/config'); } catch (e) { main.appendChild(el('div', { class: 'empty', text: e.message })); return; }
  const c = state.config;
  const box = el('div', { class: 'grid2' });

  // token & mirrors
  const left = el('div', { class: 'card' },
    el('h3', {}, 'GitHub 访问'),
    el('div', { class: 'muted', text: 'Token 来源：' + (c.token_source === 'saved' ? '已保存（DPAPI 加密）' : c.token_source === 'env' ? '环境变量' : '未配置（限速 10 次/分钟）') }),
    el('div', { class: 'field' },
      el('label', { text: 'GitHub Token（Personal Access Token，只需 public repo 读取权限；留空 = 不改）' }),
      el('input', { type: 'password', id: 'token-input', placeholder: 'ghp_... 或 github_pat_...' })),
    el('div', { class: 'row' },
      el('button', { class: 'btn primary', onclick: async () => {
        const tok = document.getElementById('token-input').value.trim();
        try { await api('/api/config', { json: { token: tok } }); toast(tok ? 'Token 已保存' : 'Token 已清除'); renderSettings(); refreshStatus(); }
        catch (e) { toast(e.message); }
      } }, '保存 Token'),
      el('button', { class: 'btn', onclick: async () => {
        try { const r = await api('/api/token-check'); toast('search 剩余 ' + (r.rate?.search?.remaining ?? '?') + ' / ' + (r.rate?.search?.limit ?? '?')); }
        catch (e) { toast(e.message); }
      } }, '检查限速')
    ),
    el('div', { class: 'section-title' }, '下载目录'),
    el('div', { class: 'field' },
      el('input', { type: 'text', id: 'target-dir', value: c.target_dir || '', placeholder: c.target_dir_effective })),
    el('div', { class: 'row' },
      el('button', { class: 'btn', onclick: async () => {
        await api('/api/config', { json: { target_dir: document.getElementById('target-dir').value.trim() } });
        toast('已保存'); renderSettings();
      } }, '保存目录'),
      el('span', { class: 'muted', text: '留空 = 默认 ' + c.target_dir_effective })
    )
  );

  // preferences
  const right = el('div', { class: 'card' },
    el('h3', {}, '推荐偏好'),
    el('div', { class: 'field' },
      el('label', { text: '语言（逗号分隔，如 Python, TypeScript）' }),
      el('input', { type: 'text', id: 'pref-langs', value: (c.prefs?.languages || []).join(', ') })),
    el('div', { class: 'field' },
      el('label', { text: '主题/领域（逗号分隔，如 ai, cli, video）' }),
      el('input', { type: 'text', id: 'pref-topics', value: (c.prefs?.topics || []).join(', ') })),
    el('div', { class: 'grid2' },
      el('div', { class: 'field' }, el('label', { text: '最小 Star 数' }),
        el('input', { type: 'number', id: 'pref-stars', value: c.prefs?.min_stars ?? 20 })),
      el('div', { class: 'field' }, el('label', { text: '最长多久内的新项目（天）' }),
        el('input', { type: 'number', id: 'pref-age', value: c.prefs?.max_age_days ?? 30 }))),
    el('div', { class: 'grid2' },
      el('div', { class: 'field' }, el('label', { text: '每日推荐数量' }),
        el('input', { type: 'number', id: 'pref-limit', value: c.daily_limit ?? 60 })),
      el('div', { class: 'field' }, el('label', { text: '每日几点自动抓取（0-23）' }),
        el('input', { type: 'number', id: 'pref-hour', value: c.daily_hour ?? 9 }))),
    el('div', { class: 'row' },
      el('button', { class: 'btn primary', onclick: savePrefs }, '保存偏好')
    )
  );

  main.appendChild(box);
  box.appendChild(left); box.appendChild(right);

  // agent / MCP info
  const agent = el('div', { class: 'card', style: 'margin-top:12px' },
    el('h3', {}, 'Agent 集成'),
    el('div', { class: 'muted', text: 'ToolRadar 通过本地 MCP 服务 / CLI 向任何 agent 暴露同一份匹配能力：输入当前任务描述，返回相关 GitHub 工具。' }),
    el('div', { class: 'section-title' }, 'MCP（推荐 — 支持 Claude Code、Codex、Cursor、Dsh 等 MCP 客户端）'),
    el('pre', { class: 'readme', style: 'max-height:160px', text: mcpSnippet() }),
    el('div', { class: 'section-title' }, 'CLI 直接调用'),
    el('pre', { class: 'readme', style: 'max-height:120px', text: 'python -m toolradar.cli match "把网页转成 PDF"\npython -m toolradar.cli list --limit 20' })
  );
  main.appendChild(agent);
}

function mcpSnippet() {
  const home = (state.config && state.config.home) || '';
  return JSON.stringify({
    mcpServers: {
      toolradar: {
        command: 'python',
        args: ['-m', 'toolradar.mcp'],
        cwd: state.config?.app_dir || ''
      }
    }
  }, null, 2);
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
  try { await api('/api/config', { json: body }); toast('已保存偏好'); state.query = ''; }
  catch (e) { toast(e.message); }
}

// ---------- modal ----------
function showModal(node) {
  const root = document.getElementById('modal-root');
  root.innerHTML = '';
  const mask = el('div', { class: 'modal-mask', onclick: (e) => { if (e.target === mask) closeModal(); } }, node);
  root.appendChild(mask);
}
function closeModal() { document.getElementById('modal-root').innerHTML = ''; }
function closeButton() {
  return el('button', { class: 'close', title: '关闭', onclick: () => { closeModal(); loadToday(); refreshStatus(); } }, '×');
}

function escapeHtml(s) {
  return String(s).replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}

// ---------- boot ----------
document.querySelectorAll('.tab').forEach(t => t.addEventListener('click', () => {
  document.querySelectorAll('.tab').forEach(x => x.classList.remove('active'));
  t.classList.add('active');
  state.view = t.dataset.view;
  const views = { today: renderToday, favorites: renderFavorites, downloads: renderDownloads, settings: renderSettings };
  (views[state.view] || renderToday)();
}));

(async function boot() {
  try { state.config = await api('/api/config'); } catch (e) {}
  refreshStatus();
  renderToday();
  setInterval(() => { if (state.view === 'today') refreshStatus(); }, 5000);
})();

// Desktop-shell bridge: inside WebView2 (ToolRadar.exe) the native window
// owns the download folder. The browser shell ignores this button.
const inShell = !!(window.chrome && window.chrome.webview && window.chrome.webview.postMessage);
if (inShell) {
  const statusEl = document.getElementById('status');
  if (statusEl) {
    statusEl.appendChild(el('button', { onclick: () => window.chrome.webview.postMessage('open-downloads') }, '打开下载目录'));
  }
}
