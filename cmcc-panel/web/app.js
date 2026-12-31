/* 移动活动助手 v4.4.6 —— 极简 App 式控制台 */
'use strict';

/* ==================== 常量 ==================== */
const LS = { token: 'cmcc.panel.token', user: 'cmcc.panel.user', remember: 'cmcc.panel.remember', theme: 'cmcc.panel.theme', account: 'cmcc.panel.account', adminTab: 'cmcc.panel.adminTab' };
const ADMIN_TABS = {
  users: { title: '用户管理', sub: '创建用户、分配角色与密码' },
  scripts: { title: '上传脚本', sub: '上传 .py 自动注册为新活动' },
  notify: { title: '推送渠道', sub: '为每个用户单独启用推送' },
  system: { title: '系统设置', sub: '执行参数与运维诊断' },
};
const GROUP_COLORS = {
  daily: '#3b5bdb', lottery: '#e8590c', lingxi: '#d6336c', ai: '#7048e8', game: '#0c8599',
  bill: '#f76707', mall: '#0ca678', seckill: '#e03131', region: '#2b8a3e', cloud: '#1971c2', more: '#868e96',
  uploaded: '#7048e8',
};
const VIEW_META = {
  home: { title: '首页', sub: '当前账号的自动托管状态' },
  tasks: { title: '活动', sub: '按账号匹配的活动与开关' },
  feed: { title: '动态', sub: '运行记录、中奖与通知' },
  me: { title: '我的', sub: '账号、自动化、推送与系统' },
};
const ADMIN_VIEW = 'me';
function groupMeta(gid) {
  const g = (STATE.groups || []).find((x) => x.id === gid);
  return { id: gid, name: (g && g.name) || gid, desc: (g && g.desc) || '', color: GROUP_COLORS[gid] || '#868e96' };
}
const RUN_STATUS = { queued: '排队中', running: '执行中', success: '成功', failed: '失败', canceled: '已取消' };
const BATCH_EXCLUDE = new Set([
  'seckill_wed', 'seckill_hs_1000', 'seckill_hs_1200', 'seckill_hs_1400',
  'ext_unified_seckill', 'full_run', 'daily_sign', 'ext_yuri_run_all',
]);
const ICON_SVGS = {
  zap: '<polygon points="13 2 4 14 11 14 10 22 20 9 13 9 13 2"/>',
  home: '<path d="M3 10.5 12 3l9 7.5"/><path d="M5.5 9.5V20h13V9.5"/><path d="M9.5 20v-6h5v6"/>',
  list: '<line x1="8" y1="6" x2="20" y2="6"/><line x1="8" y1="12" x2="20" y2="12"/><line x1="8" y1="18" x2="20" y2="18"/><circle cx="4" cy="6" r="1" fill="currentColor"/><circle cx="4" cy="12" r="1" fill="currentColor"/><circle cx="4" cy="18" r="1" fill="currentColor"/>',
  activity: '<polyline points="2.5 12 7 12 10 4.5 14 19.5 17 12 21.5 12"/>',
  sliders: '<line x1="4" y1="7" x2="20" y2="7"/><circle cx="9" cy="7" r="2.2" fill="var(--surface)"/><line x1="4" y1="17" x2="20" y2="17"/><circle cx="15" cy="17" r="2.2" fill="var(--surface)"/>',
  bell: '<path d="M18 8.5a6 6 0 0 0-12 0c0 6-2.5 7.5-2.5 7.5h17S18 14.5 18 8.5z"/><path d="M10 19a2 2 0 0 0 4 0"/>',
  refresh: '<polyline points="22 4.5 22 10 16.5 10"/><polyline points="2 19.5 2 14 7.5 14"/><path d="M4.2 9.5a8 8 0 0 1 13.2-3L22 10M2 14l4.6 3.5a8 8 0 0 0 13.2-3"/>',
  x: '<line x1="6" y1="6" x2="18" y2="18"/><line x1="18" y1="6" x2="6" y2="18"/>',
  copy: '<rect x="9" y="9" width="12" height="12" rx="2.5"/><path d="M5 15H4.5A1.5 1.5 0 0 1 3 13.5v-9A1.5 1.5 0 0 1 4.5 3h9A1.5 1.5 0 0 1 15 4.5V5"/>',
  download: '<path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="7 10 12 15 17 10"/><line x1="12" y1="15" x2="12" y2="3"/>',
  search: '<circle cx="11" cy="11" r="7"/><line x1="16.5" y1="16.5" x2="21" y2="21"/>',
  chevron: '<polyline points="9 5 16 12 9 19"/>',
  play: '<path d="M7 4.8v14.4a.8.8 0 0 0 1.2.7l11.5-7.2a.8.8 0 0 0 0-1.4L8.2 4.1A.8.8 0 0 0 7 4.8z" fill="currentColor" stroke="none"/>',
  moon: '<path d="M20.5 14.5A8.5 8.5 0 0 1 9.5 3.5a8.5 8.5 0 1 0 11 11z"/>',
  sun: '<circle cx="12" cy="12" r="4.2"/><path d="M12 2.5v2.2M12 19.3v2.2M4.2 4.2l1.6 1.6M18.2 18.2l1.6 1.6M2.5 12h2.2M19.3 12h2.2M4.2 19.8l1.6-1.6M18.2 5.8l1.6-1.6"/>',
  logout: '<path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4"/><polyline points="16 17 21 12 16 7"/><line x1="21" y1="12" x2="9" y2="12"/>',
  plus: '<line x1="12" y1="5" x2="12" y2="19"/><line x1="5" y1="12" x2="19" y2="12"/>',
  gift: '<rect x="3.5" y="8" width="17" height="4" rx="1"/><path d="M5 12v7.5A1.5 1.5 0 0 0 6.5 21h11a1.5 1.5 0 0 0 1.5-1.5V12"/><line x1="12" y1="8" x2="12" y2="21"/><path d="M12 8H8.6a2 2 0 1 1 0-4C11 4 12 8 12 8z"/><path d="M12 8h3.4a2 2 0 1 0 0-4C13 4 12 8 12 8z"/>',
  shield: '<path d="M12 2.5 4.5 5.5v6c0 4.6 3.1 7.9 7.5 10 4.4-2.1 7.5-5.4 7.5-10v-6L12 2.5z"/><polyline points="8.5 12 11 14.5 15.5 9.5"/>',
  clock: '<circle cx="12" cy="12" r="9"/><polyline points="12 7.5 12 12 15.5 14"/>',
  alert: '<path d="M12 3.5 2.8 19.5h18.4L12 3.5z"/><line x1="12" y1="10" x2="12" y2="14.5"/><circle cx="12" cy="17.2" r=".6" fill="currentColor"/>',
  check: '<polyline points="4.5 12.5 9.5 17.5 19.5 6.5"/>',
  trash: '<polyline points="4 7 20 7"/><path d="M9 7V4.5h6V7"/><path d="M6.5 7l1 12.5A1.5 1.5 0 0 0 9 21h6a1.5 1.5 0 0 0 1.5-1.5L17.5 7"/>',
  spark: '<path d="M12 2.5 14.2 9l6.8 2-6.8 2-2.2 6.5L9.8 13 3 11l6.8-2L12 2.5z"/>',
  play_circle: '<circle cx="12" cy="12" r="9"/><polygon points="10 8.5 16 12 10 15.5" fill="currentColor" stroke="none"/>',
  upload: '<path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="7 9 12 4 17 9"/><line x1="12" y1="4" x2="12" y2="15"/>',
  users: '<circle cx="9" cy="8" r="3.2"/><path d="M3 20v-1.5A4.5 4.5 0 0 1 7.5 14h3A4.5 4.5 0 0 1 15 18.5V20"/><path d="M16 5.2a3 3 0 0 1 0 5.6"/><path d="M17 14.4a4.2 4.2 0 0 1 4 4.1V20"/>',
};
function icon(name) {
  return '<span class="ic"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">' + (ICON_SVGS[name] || '') + '</svg></span>';
}
function hydrateIcons(root) {
  (root || document).querySelectorAll('[data-ic]').forEach((el) => {
    el.innerHTML = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">' + (ICON_SVGS[el.dataset.ic] || '') + '</svg>';
    if (!el.classList.contains('ic')) el.classList.add('ic');
  });
}
const $ = (s, r) => (r || document).querySelector(s);
const $$ = (s, r) => Array.from((r || document).querySelectorAll(s));
function esc(v) {
  return String(v == null ? '' : v).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}
function pad(n) { return String(n).padStart(2, '0'); }
function fmtTime(iso) {
  if (!iso) return '—';
  const d = new Date(iso);
  if (isNaN(d.getTime())) return '—';
  return `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
}
function fmtShort(iso) {
  if (!iso) return '—';
  const d = new Date(iso);
  if (isNaN(d.getTime())) return '—';
  return `${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}
function fmtInterval(min) {
  min = Number(min || 0);
  if (!min) return '自动';
  if (min < 60) return min + ' 分钟';
  if (min < 1440) return (min / 60).toFixed(min % 60 ? 1 : 0) + ' 小时';
  return (min / 1440).toFixed(1) + ' 天';
}
function isToday(iso) {
  if (!iso) return false;
  const d = new Date(iso), n = new Date();
  return d.getFullYear() === n.getFullYear() && d.getMonth() === n.getMonth() && d.getDate() === n.getDate();
}
function duration(run) {
  if (!run) return '—';
  const a = run.started_at || run.queued_at, b = run.ended_at;
  if (!a || !b) return '—';
  const s = Math.max(0, Math.round((new Date(b) - new Date(a)) / 1000));
  return s < 60 ? s + ' 秒' : Math.floor(s / 60) + ' 分 ' + (s % 60) + ' 秒';
}
function runSummary(run) {
  const s = String(run.summary || '').trim();
  if (!s) return run.status === 'running' ? '正在执行…' : '暂无摘要';
  return s.split('\n').filter(Boolean).slice(-1)[0].slice(0, 140);
}
function maskPhone(p) {
  const v = String(p || '');
  return v.length >= 7 ? v.slice(0, 3) + '****' + v.slice(-4) : v || '未设置';
}
function emptyBlock(ic, text) {
  return `<div class="empty">${icon(ic)}<div>${esc(text)}</div></div>`;
}
function signalBadge(sig) {
  const map = {
    success: ['ok', '成功'], prize: ['ok', '中奖'], already_done: ['brand', '已领取'],
    rate_limit: ['warn', '限频退避'], expired: ['bad', '凭证失效'], stale_cookie: ['warn', '旧会话'],
    offline: ['', '活动下线'], timeout: ['warn', '超时'], failure: ['bad', '失败'],
    error: ['bad', '异常'], unknown: ['', '待学习'], rate: ['warn', '限频'],
  };
  const m = map[sig] || ['', sig || '待学习'];
  return `<span class="badge ${m[0]}">${esc(m[1])}</span>`;
}
function statusDot(status) {
  return `<span class="tstate ${status === 'success' ? 'ok' : status === 'failed' ? 'bad' : status === 'running' || status === 'queued' ? 'info' : ''}"></span>`;
}

/* ==================== 状态 ==================== */
const STATE = {
  token: '', needLogin: false, connected: false,
  version: '—', configVersion: '—', groups: [], tasks: [], accounts: [], account_status: [],
  settings: {}, queue: 0, offsetMs: 0,
  runs: [], prizes: [], schedules: [], timers: [], notifications: [], unread: 0,
  auto: {}, channels: [],
  selectedAccount: null, accountId: localStorage.getItem(LS.account) || '',
  workScope: 'account', feedScope: 'account',
  view: 'home', feedTab: 'runs', meTab: 'account',
  taskSearch: '', taskState: 'all', taskGroup: 'all', openGroups: new Set(),
  smsOpen: undefined, addAccountOpen: false, smsChannel: 'isolated', activateMode: 'sms', syncFile: null,
  smsError: '', smsSentPhone: '', smsLastSend: 0,
  qaCountdown: 0, qaTimer: null, qaError: '', qaSentPhone: '',
  prizeSummary: null, nativePending: 0,
  earnings: null, assets: null, earnMonth: '', earnKind: '',
  role: '', userName: '', users: [], scripts: [], scriptFiles: [], scriptStats: {},
  scriptFilter: 'all', scriptSearch: '', scriptFile: null, userMenuOpen: false,
  notifyUsers: [], notifyValues: {}, notifyEvents: {}, notifyEnabled: true, notifyTargetUser: '', internalTools: [],
  taskTotal: 0, internalTotal: 0, planTotal: 0,
  booting: false, loggingIn: false,
  runFilter: 'all', runSearch: '', prizeSearch: '',
  activeRunId: 0, activeRun: null, runLogLines: [], logFilter: '', logFollow: true,
  notifyAddId: '', smsCountdown: 0, smsTimer: null,
  refreshTimer: null, lastErrAt: 0, es: null, modalResolve: null, loaded: false,
};

/* ==================== 通用交互 ==================== */
let toastTimer = null;
function toast(message, kind) {
  const el = $('#toast');
  clearTimeout(toastTimer);
  el.textContent = message;
  el.className = 'toast' + (kind ? ' ' + kind : '');
  el.hidden = false;
  toastTimer = setTimeout(() => { el.hidden = true; }, 3200);
}
function confirmDialog(title, desc, okText, danger) {
  return new Promise((resolve) => {
    STATE.modalResolve = resolve;
    $('#modal-title').textContent = title;
    $('#modal-desc').textContent = desc;
    $('#modal-ok').textContent = okText || '确定';
    $('#modal-ok').className = 'btn ' + (danger ? 'danger' : 'primary');
    $('#modal').hidden = false;
  });
}
function closeModal(result) {
  $('#modal').hidden = true;
  if (STATE.modalResolve) { const fn = STATE.modalResolve; STATE.modalResolve = null; fn(result); }
}
function setConnected(ok) {
  STATE.connected = ok;
  const el = $('#conn');
  if (el) {
    el.classList.toggle('bad', !ok);
    $('#conn-text').textContent = ok ? '已连接' : '重连中';
  }
}

async function api(path, options) {
  const opts = options || {};
  const headers = {};
  if (opts.body !== undefined) headers['Content-Type'] = 'application/json';
  if (STATE.token) headers['X-Panel-Token'] = STATE.token;
  let res;
  try {
    res = await fetch(path, { method: opts.method || 'GET', headers, body: opts.body === undefined ? undefined : JSON.stringify(opts.body) });
  } catch (err) {
    setConnected(false);
    throw new Error('服务暂时不可用，请稍后重试');
  }
  const text = await res.text();
  let data = {};
  if (text) { try { data = JSON.parse(text); } catch (e) { data = { error: text.slice(0, 300) }; } }
  if (!res.ok) {
    if (res.status === 401 || data.need_login) {
      if (!STATE.loggingIn && !STATE.booting) showLogin(data.error || '登录已过期，请重新登录');
      throw new Error('请先登录');
    }
    throw new Error(data.error || '请求失败 HTTP ' + res.status);
  }
  setConnected(true);
  return data;
}

/* ==================== 数据 ==================== */
async function refreshAll() {
  const q = STATE.accountId ? '?account_id=' + encodeURIComponent(STATE.accountId) : '';
  const state = await api('/api/state' + q);
  if (STATE.accountId && state.accounts && state.accounts.length && !state.selected_account) {
    // 之前记住的账号已被删除：回到默认账号
    localStorage.removeItem(LS.account);
    STATE.accountId = '';
    return refreshAll();
  }
  STATE.role = state.role || '';
  STATE.userName = state.user || localStorage.getItem(LS.user) || '';
  STATE.version = state.version || STATE.version;
  STATE.configVersion = state.config_version || '—';
  STATE.groups = state.groups || [];
  STATE.tasks = state.tasks || [];
  STATE.accounts = state.accounts || [];
  STATE.account_status = state.account_status || [];
  STATE.selectedAccount = state.selected_account || null;
  if (STATE.selectedAccount) {
    STATE.accountId = STATE.selectedAccount.id;
    localStorage.setItem(LS.account, STATE.accountId);
  }
  STATE.settings = state.settings || {};
  STATE.queue = state.queue || 0;
  STATE.offsetMs = new Date(state.server_time).getTime() - Date.now();
  STATE.auto = state.auto || STATE.auto;
  STATE.channels = state.channels || STATE.channels;
  STATE.nativePending = state.native_pending || 0;
  applyRoleChrome();
  if (STATE.role === 'admin') {
    const [users, scripts, notifyUsers] = await Promise.all([
      api('/api/users'), api('/api/scripts'), api('/api/notify/users'),
    ]);
    STATE.users = users.users || [];
    STATE.scripts = scripts.scripts || [];
    STATE.scriptFiles = scripts.files || [];
    STATE.scriptStats = scripts.stats || {};
    STATE.notifyUsers = notifyUsers.users || [];
    STATE.internalTools = state.internal_tools || [];
    STATE.taskTotal = state.task_total || 0;
    STATE.internalTotal = state.internal_total || 0;
    STATE.planTotal = state.plan_total || 0;
    const runs = await api('/api/runs?limit=30');
    STATE.runs = runs.runs || [];
    STATE.prizes = []; STATE.notifications = []; STATE.unread = 0;
    const savedTab = localStorage.getItem(LS.adminTab);
    if (!ADMIN_TABS[STATE.meTab]) STATE.meTab = ADMIN_TABS[savedTab] ? savedTab : 'users';
    const target = STATE.notifyTargetUser || STATE.userName || (STATE.users[0] || {}).user || '';
    STATE.notifyTargetUser = target;
    const np = await api('/api/notify/channels?user=' + encodeURIComponent(target));
    STATE.channels = np.channels || [];
    STATE.notifyValues = np.values || {};
    STATE.notifyEvents = np.events || {};
    STATE.notifyEnabled = np.enabled !== false;
  } else {
    STATE.users = []; STATE.scripts = []; STATE.scriptFiles = []; STATE.scriptStats = {}; STATE.notifyUsers = [];
    STATE.notifyTargetUser = STATE.userName || '';
    const np = await api('/api/notify/channels');
    STATE.channels = np.channels || [];
    STATE.notifyValues = np.values || {};
    STATE.notifyEvents = np.events || {};
    STATE.notifyEnabled = np.enabled !== false;
    await pullActivity();
  }
  STATE.loaded = true;
  renderAll();
  const target = isAdmin() ? ADMIN_VIEW : (VIEW_META[STATE.view] ? STATE.view : 'home');
  const title = isAdmin() ? (ADMIN_TABS[STATE.meTab] || ADMIN_TABS.users).title : VIEW_META[target].title;
  if (target !== STATE.view || $('#page-title').textContent !== title) setView(target);
  applyRoleChrome();
  syncActiveRun();
}
async function pullActivity() {
  const all = STATE.feedScope === 'all';
  const aid = all ? '' : STATE.accountId;
  const aq = aid ? 'account_id=' + encodeURIComponent(aid) : '';
  const eq = [];
  if (aid) eq.push('account_id=' + encodeURIComponent(aid));
  if (STATE.earnMonth) eq.push('month=' + encodeURIComponent(STATE.earnMonth));
  if (STATE.earnKind) eq.push('kind=' + encodeURIComponent(STATE.earnKind));
  const eqs = eq.length ? '?' + eq.join('&') : '';
  const [runs, prizes, schedules, timers, notifications, summary, earnings, assets] = await Promise.all([
    api('/api/runs?limit=100' + (aq ? '&' + aq : '')),
    api('/api/prizes' + (aq ? '?' + aq : '')),
    api('/api/schedules'), api('/api/timers'), api('/api/notifications'),
    api('/api/prizes/summary' + (aq ? '?' + aq : '')),
    api('/api/earnings' + eqs),
    api('/api/account/assets' + (aid ? '?account_id=' + encodeURIComponent(aid) : '')),
  ]);
  STATE.runs = runs.runs || [];
  STATE.prizes = prizes.prizes || [];
  STATE.prizeSummary = summary || null;
  STATE.earnings = earnings || null;
  STATE.assets = assets || null;
  STATE.schedules = schedules.schedules || [];
  STATE.timers = timers.timers || [];
  STATE.notifications = notifications.notifications || [];
  STATE.unread = notifications.unread || 0;
}
function scheduleRefresh(delay) {
  clearTimeout(STATE.refreshTimer);
  STATE.refreshTimer = setTimeout(() => {
    refreshAll().catch((err) => {
      if (err.message === '请先登录') return;
      const now = Date.now();
      if (now - STATE.lastErrAt > 8000) { STATE.lastErrAt = now; toast(err.message, 'err'); }
    });
  }, delay || 600);
}
function renderAll() {
  renderChrome();
  // 用户正在输入时不重绘内容区，避免打断输入 / 丢焦点
  const el = document.activeElement;
  const typing = el && el.matches && el.matches('input, textarea, select')
    && ['view-me', 'view-tasks', 'view-feed'].some((id) => {
      const root = document.getElementById(id);
      return root && root.contains(el);
    });
  if (!typing) renderCurrent();
  fillSmsSelect();
  fillTaskSelects();
}
function currentAccount() {
  const list = STATE.accounts || [];
  return list.find((a) => a.id === STATE.accountId) || list[0] || null;
}
function primaryStatus() {
  const list = STATE.account_status || [];
  const cur = currentAccount();
  return (cur && list.find((s) => s.id === cur.id)) || list.find((s) => s.enabled && s.keepalive_ok) || list[0] || null;
}
function accountBar() {
  const list = STATE.accounts || [];
  if (!list.length) return '';
  const cur = currentAccount();
  const st = (STATE.account_status || []).find((s) => s.id === (cur && cur.id));
  const healthy = !!(st && st.keepalive_ok && !st.need_sms);
  const sel = list.length > 1
    ? `<select id="account-switch" class="input acct-select">${list.map((a) => `<option value="${esc(a.id)}" ${cur && a.id === cur.id ? 'selected' : ''}>${esc(a.name || '主号')} · ${maskPhone(a.phone)}</option>`).join('')}</select>`
    : `<span class="acct-name">${esc((cur && cur.name) || '主号')} · ${maskPhone(cur && cur.phone)}</span>`;
  const sc = STATE.selectedAccount || {};
  return `<div class="acct-bar">
    <span class="acct-avatar">${esc(((cur && cur.name) || '主').slice(0, 1))}</span>
    <div class="acct-main">${sel}
      <small>${esc(sc.province_name || '中国移动')}${st ? ` · ${healthy ? '自动续期中' : '需要验证码'}` : ''} · 适用 ${sc.task_applicable != null ? sc.task_applicable : '—'} 项活动</small>
    </div>
    <a class="acct-link" data-go="me" data-mt="account">管理账号 →</a>
  </div>`;
}
function isAdmin() { return STATE.role === 'admin'; }
function applyRoleChrome() {
  const admin = isAdmin();
  $$('.user-only').forEach((el) => {
    el.hidden = admin;
    el.classList.toggle('active', !admin && el.dataset.view === STATE.view);
  });
  $$('.admin-only').forEach((el) => {
    el.hidden = !admin;
    if (el.dataset.adminTab) el.classList.toggle('active', admin && el.dataset.adminTab === STATE.meTab);
  });
  if (admin && location.hash !== '#/' + ADMIN_VIEW) {
    history.replaceState(null, '', '#/' + ADMIN_VIEW);
  }
  const uname = STATE.userName || localStorage.getItem(LS.user) || (admin ? 'admin' : '用户');
  const ch = esc(uname.slice(0, 1).toUpperCase());
  ['#avatar-char', '#ud-avatar'].forEach((sel) => { const el = $(sel); if (el) el.textContent = ch; });
  const uEl = $('#ud-user'), rEl = $('#ud-role');
  if (uEl) uEl.textContent = uname;
  if (rEl) rEl.textContent = admin ? '管理员端' : '用户端';
  const badge = $('#role-badge');
  if (badge) {
    badge.textContent = admin ? '管理员端' : '用户端';
    badge.className = 'role-badge ' + (admin ? 'admin' : 'user');
  }
  const bell = $('#bell-btn');
  if (bell) bell.hidden = admin;
}
function renderChrome() {
  const admin = isAdmin();
  const active = STATE.runs.filter((r) => r.status === 'running' || r.status === 'queued').length;
  const cur = currentAccount();
  const curSt = (STATE.account_status || []).find((s) => cur && s.id === cur.id);
  const needSms = !!(curSt && curSt.need_sms);
  const hasAlert = !STATE.accounts.length || needSms;
  $('#rail-tasks').textContent = (STATE.tasks || []).filter((t) => !t.internal && t.applicable !== false).length;
  $('#rail-hot').hidden = !active;
  $('#rail-dot').hidden = !hasAlert;
  $('#tab-hot').hidden = !active;
  $('#tab-dot').hidden = !hasAlert;
  $('#bell-dot').hidden = !STATE.unread;
  applyRoleChrome();

  const strip = $('#alert-strip');
  if (admin) { strip.hidden = true; return; }
  if (!STATE.accounts.length) {
    strip.hidden = false;
    strip.innerHTML = `${icon('alert')}<span>还没有配置账号</span><a class="btn sm primary" data-go="me" data-mt="account">去添加</a>`;
  } else if (needSms) {
    strip.hidden = false;
    strip.innerHTML = `${icon('alert')}<span>${esc((cur && cur.name) || '当前账号')} 的会话已过期，点右侧「去验证」用短信验证码重新激活</span><a class="btn sm primary" data-go="me" data-mt="account">去验证</a>`;
  } else strip.hidden = true;
}
function renderCurrent() {
  switch (STATE.view) {
    case 'home': renderHome(); break;
    case 'tasks': renderTasks(); break;
    case 'feed': renderFeed(); break;
    case 'me': renderMe(); break;
  }
}

/* ==================== 首页 ==================== */
function renderHome() {
  const st = primaryStatus();
  const mine = STATE.tasks.filter((t) => !t.internal && t.applicable !== false);
  const enabledCount = mine.filter((t) => t.enabled !== false).length;
  const homeRuns = STATE.feedScope === 'all' ? STATE.runs.filter((r) => r.account_id === STATE.accountId || !r.account_id) : STATE.runs;
  const todayRuns = homeRuns.filter((r) => isToday(r.ended_at || r.started_at || r.queued_at));
  const okToday = todayRuns.filter((r) => r.status === 'success').length;
  const failToday = todayRuns.filter((r) => r.status === 'failed').length;
  const rate = todayRuns.length ? Math.round(okToday / todayRuns.length * 100) : 0;
  const healthy = !!(st && st.keepalive_ok && !st.need_sms);
  const auto = STATE.auto || {};
  const autoOn = !!auto.enabled;
  const configured = (STATE.channels || []).filter((c) => c.configured).length;
  const circ = 2 * Math.PI * 44;
  const dash = circ * (1 - rate / 100);

  $('#view-home').innerHTML = accountBar() + `
    <div class="engine">
      <div class="engine-left">
        <div class="ring ${rate >= 60 ? 'ok' : rate < 30 && todayRuns.length ? 'warn' : ''}">
          <svg viewBox="0 0 104 104">
            <circle class="track" cx="52" cy="52" r="44"></circle>
            <circle class="fill" cx="52" cy="52" r="44" stroke-dasharray="${circ.toFixed(1)}" stroke-dashoffset="${dash.toFixed(1)}"></circle>
          </svg>
          <div class="ring-val"><b>${rate}%</b><span>今日成功率</span></div>
        </div>
        <div class="engine-copy">
          <div class="eyebrow ${healthy && autoOn ? '' : 'warn'}"><i></i>${healthy && autoOn ? '自动托管运行中' : healthy ? '账号已就绪 · 托管暂停' : '需要验证码激活'}</div>
          <h2>${healthy ? '一切正常，正在自动运行' : '验证一次，之后全自动'}</h2>
          <p>${healthy ? `网页票据每 10 分钟无感续期，不顶手机 App${st.keepalive_at ? ' · 上次 ' + fmtTime(st.keepalive_at) : ''} · 已启用 ${enabledCount}/${mine.length} 项活动` : '完成短信验证码登录即可开启自动续期与 AI 排程'}</p>
          <div class="engine-btns">
            <button class="btn primary" data-act="run-all">${icon('play')} 立即运行一轮</button>
            ${healthy ? `<button class="btn ghost" data-act="keepalive">${icon('refresh')} 立即续期</button>`
              : `<button class="btn ghost" data-go="me" data-mt="account">${icon('shield')} 去验证</button>`}
          </div>
        </div>
      </div>
      <div class="engine-stats">
        <div class="estat"><b class="ok">${okToday}</b><span>今日成功</span></div>
        <div class="estat"><b class="${failToday ? 'bad' : ''}">${failToday}</b><span>今日失败</span></div>
        <div class="estat"><b>${auto.active_plans || 0}</b><span>AI 托管计划</span></div>
      </div>
    </div>

    <div class="bento">
      <div class="panel">
        <div class="panel-head"><h3>接下来自动运行</h3><a data-go="me" data-mt="auto">调度详情 →</a></div>
        ${(auto.upcoming || []).length ? '<div class="tl">' + auto.upcoming.slice(0, 4).map((p) => `
          <div class="tl-item">
            <span class="tl-time">${fmtTime(p.next_run)}</span>
            <div class="tl-main"><b>${esc(p.task_name)}</b><small>${esc(p.note || fmtInterval(p.interval_min) + ' · ' + (p.account_name || '自动'))}</small></div>
            ${signalBadge(p.last_signal)}
          </div>`).join('') + '</div>'
          : emptyBlock('clock', '账号激活后，AI 会自动排程全部任务')}
      </div>
      <div class="panel">
        <div class="panel-head"><h3>今日概览</h3><span>${fmtShort(new Date().toISOString())}</span></div>
        <div class="mini-grid">
          <div class="mini"><b>${mine.length}</b><span>本账号活动</span></div>
          <div class="mini"><b>${STATE.prizes.length}</b><span>累计中奖</span></div>
          <div class="mini"><b>${auto.decisions_today || 0}</b><span>AI 今日调整</span></div>
          <div class="mini"><b>${configured}<small style="font-size:11px;color:var(--ink-3)"> / ${(STATE.channels || []).length}</small></b><span>推送渠道</span></div>
        </div>
        <div class="bars-head"><span>近 12 小时执行分布</span><span>绿=成功 · 红=失败</span></div>
        ${hourlyBars()}
      </div>
    </div>

    ${assetPanel()}

    <div class="panel">
      <div class="panel-head"><h3>最近动态</h3><a data-go="feed">查看全部 →</a></div>
      ${homeRuns.length ? '<div class="feed-stream">' + homeRuns.slice(0, 8).map((r) => `
        <div class="stream-row" data-open-run="${r.id}">
          <span class="sdot ${r.status === 'success' ? 'ok' : r.status === 'failed' ? 'bad' : 'info'}"></span>
          <div class="stream-main"><b>${esc(r.task_name || r.task_id)}</b><small class="${r.status === 'failed' ? 'err' : ''}">${esc(runSummary(r))}</small></div>
          <span class="stream-time">${fmtShort(r.ended_at || r.started_at || r.queued_at)}</span>
        </div>`).join('') + '</div>'
        : emptyBlock('activity', '还没有运行记录，点「立即运行一轮」开始')}
    </div>`;
}
function assetPanel() {
  const a = STATE.assets || {};
  const flow = a.flow;
  const st = primaryStatus() || {};
  let leftMin = null;
  if (st.h5_expire_at) {
    const exp = Number(st.h5_expire_at);
    if (exp > 1e12) leftMin = Math.max(0, Math.round((exp - (Date.now() + STATE.offsetMs)) / 60000));
  }
  const mode = st.session_mode === 'isolated' ? '独立设备会话' : st.session_mode === 'native' ? '原生会话' : '网页会话';
  const loginCls = st.keepalive_ok && !st.need_sms ? 'ok' : 'warn';
  const loginTxt = st.keepalive_ok && !st.need_sms ? '登录正常' : (st.need_sms ? '需要重新验证' : '待激活');
  const riskTxt = st.native_risk_blocked ? '风控冷却中' : '';
  const parts = (flow && flow.parts) || [];
  return `<div class="panel asset-panel">
    <div class="panel-head"><h3>号码资产</h3><span>${a.flow_at ? '更新于 ' + fmtShort(a.flow_at) : ''}</span></div>
    <div class="asset-grid">
      <div class="asset-block">
        <div class="asset-k"><span>剩余流量</span><b>${flow ? flow.total_g + ' G' : '—'}</b></div>
        ${parts.length ? `<div class="asset-bar">${parts.map((p, i) => `<i class="sg${i % 3}" style="flex:${Math.max(1, p.g)}" title="${esc(p.label)} ${p.g}G"></i>`).join('')}</div>
        <div class="asset-legend">${parts.map((p) => `<span><i class="dot${parts.indexOf(p) % 3}"></i>${esc(p.label)} ${p.g}G</span>`).join('')}</div>`
          : `<p class="muted" style="font-size:12px">运行一次「流量余量速查」即可显示</p>`}
      </div>
      <div class="asset-block">
        <div class="asset-k"><span>登录健康</span><span class="badge ${loginCls}">${loginTxt}</span></div>
        <div class="health-line"><span>会话方式</span><b>${mode}</b></div>
        <div class="health-line"><span>网页票据</span><b>${leftMin != null ? (leftMin > 0 ? '剩余 ' + leftMin + ' 分钟' : '已过期') : '—'}</b></div>
        <div class="health-line"><span>独立设备</span><b>${st.device_isolated ? '已激活' : (riskTxt || '未激活')}</b></div>
      </div>
    </div>
  </div>`;
}
function hourlyBars() {
  const now = new Date();
  const buckets = Array.from({ length: 12 }, () => ({ ok: 0, bad: 0 }));
  STATE.runs.forEach((r) => {
    const t = new Date(r.ended_at || r.started_at || r.queued_at);
    if (isNaN(t.getTime())) return;
    const diff = Math.round((now - t) / 3600000);
    if (diff >= 0 && diff < 12) {
      const i = 11 - diff;
      if (r.status === 'success') buckets[i].ok++;
      else if (r.status === 'failed') buckets[i].bad++;
    }
  });
  const max = Math.max(1, ...buckets.map((b) => b.ok + b.bad));
  return '<div class="bars">' + buckets.map((b, i) => {
    const h = Math.round((b.ok + b.bad) / max * 44);
    const cls = b.bad > b.ok ? 'bad' : (b.ok + b.bad) ? 'has' : '';
    const label = pad((now.getHours() - 11 + i + 24) % 24);
    return `<div class="bar-col" title="${label}:00 · 成功 ${b.ok} / 失败 ${b.bad}"><div class="bar ${cls}" style="height:${Math.max(3, h)}px"></div><span>${label}</span></div>`;
  }).join('') + '</div>';
}

/* ==================== 活动页（按账号） ==================== */
function myTasks() {
  return STATE.tasks.filter((t) => !t.internal && t.applicable !== false);
}
function batchTasks() {
  return myTasks().filter((t) => t.enabled !== false && t.ready && !BATCH_EXCLUDE.has(t.id));
}
function isGroupOpen(gid) {
  return STATE.openGroups instanceof Set && STATE.openGroups.has(gid);
}
function groupTasks() {
  const q = STATE.taskSearch.trim().toLowerCase();
  return myTasks().filter((t) => {
    if (STATE.taskState === 'on' && t.enabled === false) return false;
    if (STATE.taskState === 'off' && t.enabled !== false) return false;
    if (STATE.taskState === 'done' && t.state !== 'done') return false;
    if (STATE.taskState === 'failed' && t.state !== 'failed') return false;
    if (STATE.taskGroup !== 'all' && t.group !== STATE.taskGroup) return false;
    if (q && !(t.name + ' ' + (t.desc || '') + ' ' + (t.tags || []).join(' ')).toLowerCase().includes(q)) return false;
    return true;
  });
}
function renderTasks() {
  const mine = myTasks();
  const skipped = STATE.tasks.filter((t) => !t.internal).length - mine.length;
  const enabledCount = mine.filter((t) => t.enabled !== false).length;
  const list = groupTasks();
  const byGroup = new Map();
  list.forEach((t) => {
    const g = t.group || 'more';
    if (!byGroup.has(g)) byGroup.set(g, []);
    byGroup.get(g).push(t);
  });
  const plans = new Map();
  ((STATE.auto || {}).plans || []).forEach((p) => plans.set(p.task_id, p));
  const cur = currentAccount();

  $('#view-tasks').innerHTML = accountBar() + `
    <div class="task-summary">
      <span><b>${mine.length}</b> 项活动匹配 ${esc((cur && cur.name) || '当前账号')}</span>
      <span><b>${enabledCount}</b> 项已启用</span>
      ${skipped > 0 ? `<span class="muted">自动跳过 ${skipped} 项（地区、凭证或会话条件不满足）</span>` : ''}
    </div>
    ${STATE.nativePending > 0 ? `<div class="native-tip">
      <span>还有 <b>${STATE.nativePending}</b> 项高收益活动需要原生 App 会话，短信验证码登录后自动加入调度</span>
      <button class="btn sm primary" data-act="activate-native">去激活</button>
    </div>` : ''}
    <div class="task-toolbar">
      <div class="search">${icon('search')}<input id="task-search" placeholder="搜索活动…" value="${esc(STATE.taskSearch)}"></div>
      <select id="task-state" class="input">
        <option value="all" ${STATE.taskState === 'all' ? 'selected' : ''}>全部状态</option>
        <option value="on" ${STATE.taskState === 'on' ? 'selected' : ''}>已启用</option>
        <option value="off" ${STATE.taskState === 'off' ? 'selected' : ''}>已停用</option>
        <option value="done" ${STATE.taskState === 'done' ? 'selected' : ''}>上次成功</option>
        <option value="failed" ${STATE.taskState === 'failed' ? 'selected' : ''}>上次失败</option>
      </select>
      <button class="btn primary" id="run-all-btn">${icon('play')} 运行已启用 (${batchTasks().length})</button>
    </div>
    ${list.length ? '<div class="group-list">' + Array.from(byGroup.entries()).map(([gid, items]) => {
      const gm = groupMeta(gid);
      const open = isGroupOpen(gid);
      return `<div class="group ${open ? 'open' : ''}" style="--gc:${gm.color}">
        <button class="group-head" data-toggle-group="${esc(gid)}">
          <span class="gdot"></span><b>${esc(gm.name)}</b><em>${items.length}</em>${icon('chevron')}
        </button>
        ${open ? '<div class="group-body">' + items.map((t) => {
          const p = plans.get(t.id);
          const dot = t.state === 'failed' ? 'bad' : t.enabled === false ? '' : t.state === 'done' ? 'ok' : t.ready ? 'brand' : '';
          const next = p && p.enabled ? '下次 ' + fmtTime(p.next_run) : '';
          const off = t.enabled === false;
          return `<div class="task-row ${off ? 'off' : ''}">
            <span class="tstate ${dot}"></span>
            <div class="tinfo"><b>${esc(t.name)}${t.scope_label && t.scope_label !== '全国' ? `<i class="scope-tag">${esc(t.scope_label)}</i>` : ''}</b><small>${esc(off ? '已对该账号停用，不参与自动运行' : (t.last_run && t.last_run.status === 'failed' && t.last_run.summary ? t.last_run.summary.slice(0, 100) : (t.desc || '')))}</small></div>
            ${next && !off ? `<span class="tnext">${esc(next)}</span>` : ''}
            <label class="switch-line" title="对当前账号启用/停用"><input type="checkbox" data-task-toggle="${esc(t.id)}" ${off ? '' : 'checked'}><span></span></label>
            <button class="mini-btn" data-run-task="${esc(t.id)}" ${t.ready && !off ? '' : 'disabled'}>运行</button>
          </div>`;
        }).join('') + '</div>' : ''}
      </div>`;
    }).join('') + '</div>' : emptyBlock('search', mine.length ? '没有匹配的活动，换个关键词或分类' : '当前账号暂无可参与的活动，请先在「我的 → 账号」完成验证码激活')}`;
}

/* ==================== 动态页 ==================== */
function renderFeed() {
  const tabs = `<div class="subtabs">
    <div class="seg" id="feed-tabs">
      <button data-ft="runs" class="${STATE.feedTab === 'runs' ? 'active' : ''}">运行记录</button>
      <button data-ft="prizes" class="${STATE.feedTab === 'prizes' ? 'active' : ''}">收益 ${STATE.prizes.length ? '(' + STATE.prizes.length + ')' : ''}</button>
      <button data-ft="notices" class="${STATE.feedTab === 'notices' ? 'active' : ''}">通知 ${STATE.unread ? '(' + STATE.unread + ')' : ''}</button>
    </div>
    <span class="spacer"></span>
    ${STATE.feedTab === 'notices' ? '<button class="btn sm ghost" data-act="read-all">全部已读</button><button class="btn sm danger" data-act="clear-notes">清空</button>' : ''}
  </div>`;
  let body = '';
  if (STATE.feedTab === 'runs') {
    const list = STATE.runs.filter((r) => {
      if (STATE.runFilter === 'success' && r.status !== 'success') return false;
      if (STATE.runFilter === 'failed' && r.status !== 'failed') return false;
      if (STATE.runFilter === 'active' && !['running', 'queued'].includes(r.status)) return false;
      const q = STATE.runSearch.trim().toLowerCase();
      if (q && !((r.task_name || '') + (r.summary || '')).toLowerCase().includes(q)) return false;
      return true;
    });
    body = `<div class="subtabs">
      <div class="seg" id="run-filters">
        <button data-rf="all" class="${STATE.runFilter === 'all' ? 'active' : ''}">全部</button>
        <button data-rf="success" class="${STATE.runFilter === 'success' ? 'active' : ''}">成功</button>
        <button data-rf="failed" class="${STATE.runFilter === 'failed' ? 'active' : ''}">失败</button>
        <button data-rf="active" class="${STATE.runFilter === 'active' ? 'active' : ''}">进行中</button>
      </div>
      <span class="spacer"></span>
      <div class="search" style="max-width:240px;height:34px">${icon('search')}<input id="run-search" placeholder="搜索运行记录…" value="${esc(STATE.runSearch)}"></div>
    </div>
    <div class="list-card">${list.length ? list.map((r) => `
      <div class="list-row" data-open-run="${r.id}">
        <span class="sdot ${r.status === 'success' ? 'ok' : r.status === 'failed' ? 'bad' : 'info'}"></span>
        <div class="lmain"><b>${esc(r.task_name || r.task_id)}</b><small class="${r.status === 'failed' ? 'err' : ''}">${esc(runSummary(r))} · ${esc(r.account_label || '自动')}</small></div>
        <span class="badge ${r.status === 'success' ? 'ok' : r.status === 'failed' ? 'bad' : 'info'}">${RUN_STATUS[r.status] || r.status}</span>
        <span class="ltime">${fmtShort(r.ended_at || r.started_at || r.queued_at)}</span>
      </div>`).join('') : emptyBlock('activity', '暂无运行记录')}</div>`;
  } else if (STATE.feedTab === 'prizes') {
    body = renderEarnings();
  } else {
    body = `<div class="list-card">${STATE.notifications.length ? STATE.notifications.map((n) => `
      <div class="list-row static">
        <span class="sdot ${n.level === 'alert' || n.level === 'failure' ? 'bad' : n.level === 'prize' ? 'ok' : 'info'}"></span>
        <div class="lmain"><b>${esc(n.title)}</b><small>${esc(n.body || '')}</small></div>
        <span class="ltime">${fmtShort(n.created_at)}</span>
      </div>`).join('') : emptyBlock('bell', '还没有消息通知')}</div>`;
  }
  const curName = (currentAccount() || {}).name || '当前账号';
  const scope = STATE.feedTab === 'notices' ? '' : `<div class="subtabs scope-row">
    <div class="seg" id="feed-scope">
      <button data-scope="account" class="${STATE.feedScope !== 'all' ? 'active' : ''}">${esc(curName)}</button>
      <button data-scope="all" class="${STATE.feedScope === 'all' ? 'active' : ''}">全部账号</button>
    </div>
    <span class="spacer"></span>
    <span class="scope-hint">${STATE.feedScope === 'all' ? '显示全部账号的记录' : '仅显示当前账号的记录'}</span>
  </div>`;
  $('#view-feed').innerHTML = accountBar() + tabs + scope + body;
}
function renderEarnings() {
  const e = STATE.earnings || {};
  const s = e.summary || {};
  const today = e.today || {};
  const months = e.available_months || [e.month].filter(Boolean);
  const kinds = s.by_kind || [];
  const acts = s.by_activity || [];
  const phones = s.by_phone || [];
  const yuan = (cents) => '¥' + (Number(cents || 0) / 100).toFixed(2);
  const curKind = STATE.earnKind;
  const q = STATE.prizeSearch.trim().toLowerCase();
  const details = (e.items || []).filter((p) => !q || ((p.title || '') + (p.task_name || '') + (p.kind || '') + (p.account || '')).toLowerCase().includes(q));
  const maxAct = Math.max(1, ...acts.map((a) => a.count || 0));

  const monthSel = `<select id="earn-month" class="input earn-month">
      ${months.map((m) => `<option value="${esc(m)}" ${(STATE.earnMonth || e.month) === m ? 'selected' : ''}>${esc(m)}</option>`).join('')}
    </select>`;

  const kindChips = `<div class="kind-chips">
      <button data-ekind="" class="${!curKind ? 'active' : ''}">全部 <b>${s.total_count || 0}</b></button>
      ${kinds.map((k) => `<button data-ekind="${esc(k.kind)}" class="${curKind === k.kind ? 'active' : ''}">${esc(k.kind)} <b>${k.count || 0}</b></button>`).join('')}
    </div>`;

  const actRows = acts.slice(0, 6).map((a) => `
      <div class="earn-act">
        <div class="earn-act-top"><span>${esc(a.activity)}</span><b>${a.amount_cents ? yuan(a.amount_cents) : (a.count + ' 件')}</b></div>
        <div class="earn-act-bar"><i style="width:${Math.max(4, Math.round((a.count || 0) / maxAct * 100))}%"></i></div>
      </div>`).join('');

  const phoneRows = phones.length > 1 ? `<div class="earn-sub">按手机号</div>
    <div class="earn-phones">${phones.slice(0, 5).map((p) => `<div class="earn-phone"><span>${esc(p.phone)}</span><small>${p.count} 件</small><b>${yuan(p.amount_cents)}</b></div>`).join('')}</div>` : '';

  const detailRows = details.map((p) => {
    const val = p.kind === '话费' || p.kind === '话费券'
      ? (p.amount_cents ? yuan(p.amount_cents) : '—')
      : (p.traffic_g ? p.traffic_g + 'G' : (p.kind === '第三方券' ? '不计话费' : '—'));
    return `<div class="list-row static">
        <span class="kind-tag k-${esc(p.kind)}">${esc(p.kind || '权益')}</span>
        <div class="lmain"><b>${esc(p.title || p.task_name || '中奖奖励')}</b>
          <small>${esc(p.task_name || '')}${p.code ? ' · 券码 ' + esc(p.code) : ''}${p.created_at ? ' · ' + fmtShort(p.created_at) : ''}</small></div>
        <span class="prize-val">${val}</span>
      </div>`;
  }).join('');

  return `<div class="section-card prize-card earn-card">
      <div class="section-title"><h3>收益中心</h3>${monthSel}</div>
      <div class="earn-kpis">
        <div class="earn-kpi main"><span>当月话费现金</span><b>${yuan(s.total_amount_cents)}</b><small>仅计实际到账话费，第三方券不计入</small></div>
        <div class="earn-kpi"><span>话费券面值</span><b>${yuan(s.total_coupon_cents)}</b><small>需抵扣使用</small></div>
        <div class="earn-kpi"><span>当月件数 / 今日</span><b>${s.total_count || 0} <small>/ ${today.total_count || 0}</small></b><small>${kinds.length} 类奖励</small></div>
      </div>
      ${kindChips}
      ${acts.length ? `<div class="earn-sub">活动来源</div>${actRows}` : ''}
      ${phoneRows}
    </div>
    <div class="subtabs"><div class="search">${icon('search')}<input id="prize-search" placeholder="搜索奖励 / 活动 / 类别…" value="${esc(STATE.prizeSearch)}"></div></div>
    <div class="list-card">${detailRows || emptyBlock('gift', STATE.prizes.length ? '当前筛选下没有收益记录' : '还没有中奖记录，跑一轮活动后这里会自动汇总')}</div>`;
}

/* ==================== 我的页 ==================== */
const CH_META = {
  serverchan: { short: '酱', color: '#0ca678' }, bark: { short: 'B', color: '#3b5bdb' },
  wecom: { short: '企', color: '#228be6' }, dingtalk: { short: '钉', color: '#1c7ed6' },
  feishu: { short: '飞', color: '#4263eb' }, telegram: { short: 'TG', color: '#1098ad' },
  pushplus: { short: 'P', color: '#7048e8' }, wxpusher: { short: '微', color: '#0ca678' },
  smtp: { short: '@', color: '#e8890c' }, webhook: { short: '{}', color: '#9c36b5' },
};
function renderMe() {
  const isAdmin = STATE.role === 'admin';
  const adminTabs = Object.keys(ADMIN_TABS);
  const userTabs = ['account', 'auto', 'notify'];
  if (isAdmin && !adminTabs.includes(STATE.meTab)) STATE.meTab = 'users';
  if (!isAdmin && !userTabs.includes(STATE.meTab)) STATE.meTab = 'account';
  // 管理员通过底部四个入口直接切换，内容区不再重复显示子页签
  const tabs = isAdmin ? '' : `<div class="subtabs"><div class="seg" id="me-tabs">
    <button data-mt="account" class="${STATE.meTab === 'account' ? 'active' : ''}">账号</button>
    <button data-mt="auto" class="${STATE.meTab === 'auto' ? 'active' : ''}">自动化</button>
    <button data-mt="notify" class="${STATE.meTab === 'notify' ? 'active' : ''}">推送</button>
  </div></div>`;
  let body = '';
  if (isAdmin) {
    if (STATE.meTab === 'scripts') body = meScripts();
    else if (STATE.meTab === 'notify') body = meNotify();
    else if (STATE.meTab === 'system') body = meSystem();
    else body = meUsers();
  } else {
    if (STATE.meTab === 'auto') body = meAuto();
    else if (STATE.meTab === 'notify') body = meNotify();
    else body = meAccount();
  }
  $('#view-me').innerHTML = tabs + body;
}
function meUsers() {
  const users = STATE.users || [];
  return `
    <div class="section-card">
      <div class="section-title"><h3>用户与权限</h3><span class="badge brand">管理员端</span></div>
      <p class="section-desc">管理员端仅负责用户管理、上传活动脚本、推送渠道与系统运维，不添加移动账号、不执行活动任务；账号添加、任务运行、收益与自动托管均在用户端完成。</p>
      <div class="form-grid">
        <label>新用户名<input class="input mono" id="nu-user" placeholder="如 zhangsan" autocomplete="off"></label>
        <label>初始密码<input class="input" id="nu-pass" type="password" placeholder="至少 6 位"></label>
        <label>角色<select class="input" id="nu-role"><option value="user">用户端（普通用户）</option><option value="admin">管理员端</option></select></label>
        <div class="form-actions"><button class="btn primary sm" id="nu-add" type="button">添加用户</button></div>
      </div>
      <div class="plan-row" style="margin-top:10px"><b>已创建用户 (${users.length})</b></div>
      ${users.map((u) => `<div class="plan-row">
        <b>${esc(u.user)}</b>
        <select class="input sm" data-urole="${esc(u.user)}" style="width:auto">
          <option value="user" ${u.role !== 'admin' ? 'selected' : ''}>用户端</option>
          <option value="admin" ${u.role === 'admin' ? 'selected' : ''}>管理员端</option>
        </select>
        <button class="mini-btn" data-upwd="${esc(u.user)}">改密</button>
        <button class="mini-btn" data-udel="${esc(u.user)}">删除</button>
      </div>`).join('')}
    </div>`;
}
function renderScriptRows() {
  const files = STATE.scriptFiles || [];
  const st = STATE.scriptStats || {};
  const filter = STATE.scriptFilter || 'all';
  const q = (STATE.scriptSearch || '').trim().toLowerCase();
  const shown = files.filter((f) => {
    if (filter === 'builtin' && f.kind !== 'builtin') return false;
    if (filter === 'uploaded' && !f.uploaded) return false;
    if (filter === 'missing' && f.exists) return false;
    if (q) {
      const text = [f.path, f.filename, f.desc, ...(f.tasks || []).map((t) => t.name + ' ' + t.id + ' ' + (t.group_name || ''))]
        .join(' ').toLowerCase();
      if (!text.includes(q)) return false;
    }
    return true;
  });
  if (!shown.length) return emptyBlock('upload', q ? '没有匹配的脚本' : '该分类下暂无脚本');
  return shown.map((f) => {
    const tag = f.kind === 'uploaded'
      ? '<span class="badge brand">上传脚本</span>'
      : f.kind === 'orphan' ? '<span class="badge warn">未注册文件</span>' : '<span class="badge">系统内置</span>';
    const tasks = f.tasks || [];
    const names = tasks.slice(0, 4).map((t) => esc(t.name)).join('、');
    const more = tasks.length > 4 ? ` 等 ${tasks.length} 项` : '';
    const size = f.size ? (f.size >= 1024 ? (f.size / 1024).toFixed(1) + ' KB' : f.size + ' B') : '—';
    return `<div class="script-row">
      <div class="script-main">
        <div class="script-head"><b>${esc(f.filename)}</b>${tag}<span class="badge ${f.exists ? 'ok' : 'warn'}">${f.exists ? '已就绪' : '文件缺失'}</span></div>
        <small class="muted mono">${esc(f.path)} · ${size}${f.modified_at ? ' · 更新 ' + fmtShort(f.modified_at) : ''}</small>
        ${f.desc ? `<small>${esc(f.desc)}</small>` : ''}
        <small class="script-tasks">关联活动 ${f.task_count} 项${f.internal_count ? `（含 ${f.internal_count} 项运维工具）` : ''}：${tasks.length ? names + more : '未关联活动'}</small>
      </div>
      <div class="script-ops">${f.task_id ? `<button class="mini-btn" data-del-script="${esc(f.task_id)}">删除</button>`
        : (f.kind === 'orphan' ? `<button class="mini-btn" data-del-orphan="${esc(f.filename)}">删除</button>` : '')}</div>
    </div>`;
  }).join('');
}
function meScripts() {
  const st = STATE.scriptStats || {};
  const groups = [{ id: 'uploaded', name: '上传脚本' }].concat((STATE.groups || []).filter((g) => g.id !== 'uploaded'));
  const filters = [
    ['all', `全部 ${st.files || 0}`],
    ['builtin', `系统内置 ${st.builtin || 0}`],
    ['uploaded', `上传脚本 ${(st.uploaded || 0) + (st.orphan || 0)}`],
    ['missing', `缺失 ${st.missing || 0}`],
  ];
  return `
    <div class="section-card">
      <div class="section-title"><h3>系统脚本清单 (${st.files || 0})</h3><span class="badge brand">${st.script_tasks || 0} 个活动脚本</span></div>
      <p class="section-desc">这里展示当前系统全部脚本文件，包括内置活动脚本与管理员上传脚本。同名上传会更新对应脚本并同步到用户端。</p>
      <div class="chips" id="script-filter">${filters.map(([id, label]) =>
        `<button class="chip ${(STATE.scriptFilter || 'all') === id ? 'active' : ''}" data-sfilter="${id}">${label}</button>`).join('')}</div>
      <div class="add-row" style="margin-top:10px"><input class="input" id="script-search" placeholder="搜索脚本名、路径或关联活动…" value="${esc(STATE.scriptSearch || '')}"></div>
      <div id="script-list" class="script-list">${renderScriptRows()}</div>
    </div>
    <div class="section-card">
      <div class="section-title"><h3>上传新活动脚本</h3><span class="badge brand">自动注册活动</span></div>
      <p class="section-desc">上传 .py 脚本后自动写入活动注册表并加入用户端任务列表与智能托管，无需手动改配置。脚本可通过环境变量获取当前账号：<code>ACCOUNT_PHONE</code>、<code>ACCOUNT_APP_TOKEN</code>、<code>ACCOUNT_SESSION_TOKEN</code>、<code>ACCOUNT_COC3_TICKET</code>、<code>PANEL_ACCOUNT_ID</code>、<code>ACCOUNT_EXTRA</code>；打印 <code>[[PRIZE]] {"title":"...","value":...}</code> 可自动计入收益。</p>
      <form class="form-grid" id="script-form">
        <label class="wide">脚本文件（.py，最大 512KB）<input type="file" id="script-file" class="input" accept=".py,text/x-python"></label>
        <label>活动名称<input class="input" id="script-name" placeholder="留空则用文件名"></label>
        <label>活动分组<select class="input" id="script-group">${groups.map((g) => `<option value="${esc(g.id)}">${esc(g.name)}</option>`).join('')}</select></label>
        <label class="wide">活动说明<input class="input" id="script-desc" placeholder="可选，显示在用户端活动列表"></label>
        <label class="wide">启动参数（空格分隔，可选）<input class="input mono" id="script-args" placeholder="如 --fast"></label>
        <div class="form-actions"><button class="btn primary" type="submit">上传并添加到系统</button></div>
        <div class="wide sms-note" id="script-status"></div>
      </form>
    </div>`;
}
function meAccount() {
  const accs = STATE.accounts || [];
  const statuses = STATE.account_status || [];
  const stOf = (id) => statuses.find((x) => x.id === id) || {};
  const needAcc = accs.find((a) => stOf(a.id).need_sms);
  const smsTarget = STATE.smsOpen === null ? '' : (STATE.smsOpen || (needAcc ? needAcc.id : ''));
  const curId = (currentAccount() || {}).id;
  const sc = STATE.selectedAccount || {};

  const cards = accs.map((a) => {
    const st = stOf(a.id);
    const healthy = !!(st.keepalive_ok && !st.need_sms);
    const active = a.id === curId;
    const isSms = smsTarget === a.id;
    const prov = st.province_name || st.province || '';
    return `<div class="acct-card ${active ? 'active' : ''}">
      <div class="acct-top">
        <span class="acct-avatar lg">${esc((a.name || '主').slice(0, 1))}</span>
        <div class="acct-info">
          <b>${esc(a.name || '主号')} <span class="acct-phone">${maskPhone(a.phone)}</span>${active && accs.length > 1 ? '<i class="scope-tag">当前</i>' : ''}</b>
          <small>${prov ? esc(prov) + ' · ' : ''}${st.session_mode === 'synced_app' ? '手机同步会话 · ' : (st.device_isolated ? '独立设备会话 · ' : (st.native_session_ok ? '原生会话 · ' : '网页会话 · '))}${healthy ? '上次续期 ' + fmtTime(st.keepalive_at) : (st.need_sms ? '需要短信验证码恢复' : '等待验证码激活')}</small>
        </div>
        <span class="badge ${healthy ? 'ok' : 'warn'}">${healthy ? '自动运行中' : '待激活'}</span>
      </div>
      ${active && accs.length === 1 ? `<div class="acct-stats">
        <div><b>${sc.task_applicable != null ? sc.task_applicable : '—'}</b><span>适用活动</span></div>
        <div><b>${sc.task_enabled != null ? sc.task_enabled : '—'}</b><span>已启用</span></div>
        <div><b>${(STATE.auto || {}).active_plans || 0}</b><span>托管计划</span></div>
        <div><b>${STATE.prizes.length}</b><span>累计中奖</span></div>
      </div>` : ''}
      <div class="acct-actions">
        ${healthy ? `<button class="btn sm ghost" data-act="keepalive" data-aid="${esc(a.id)}">立即续期</button>` : ''}
        <button class="btn sm ${healthy ? 'ghost' : 'primary'}" data-sms-open="${esc(a.id)}">${isSms ? '收起面板' : (healthy ? '会话同步' : '激活会话')}</button>
        ${active ? '' : `<button class="btn sm ghost" data-use-account="${esc(a.id)}">设为当前工作区</button>`}
        <button class="btn sm danger" data-del-account="${esc(a.id)}">删除</button>
      </div>
      ${isSms ? `<div class="sms-box">
        <input id="sms-account" type="hidden" value="${esc(a.id)}">
        <div class="activate-tabs">
          <button type="button" data-actmode="sms" class="${STATE.activateMode !== 'sync' ? 'active' : ''}">短信验证码登录 <small>手机号 + 验证码 · 登录即可做全部任务</small></button>
          <button type="button" data-actmode="sync" class="${STATE.activateMode === 'sync' ? 'active' : ''}">手机票据同步 <small>免验证码 · 备用</small></button>
        </div>
        ${STATE.activateMode === 'sync' ? `
        <div class="sync-pane">
          <div class="sync-why">
            与代挂平台同源原理：只同步手机 App 当前在线的票据，服务器<strong>不发送短信、不执行登录</strong>，因此不会顶掉手机 App，也不会触发风控，且保留灵犀与专属活动权限。数据只存入你自己的服务器。
          </div>
          <div class="sync-methods">
            <div class="sync-method">
              <b>方式 A：上传 cmcc_log 日志（最推荐）</b>
              <ol>
                <li>手机上打开中国移动 App，正常停留 <b>15 秒</b>后切出（不要退出登录）。</li>
                <li>用手机「文件」管理器或 MT 管理器进入：<code>内部存储/Android/data/com.greenpoint.android.mc10086.activity/files/cmcc_log</code></li>
                <li>把<b>今天日期</b>的最新日志文件（可多选打包成 zip）在下面选择上传。</li>
              </ol>
            </div>
            <div class="sync-method">
              <b>方式 B：ProxyPin 抓包上传</b>
              <ol>
                <li>开启 ProxyPin 抓包后，回到移动 App 前台停留 15 秒并点几下页面。</li>
                <li>在 ProxyPin 导出 HAR（或把 .har 链接对应的文件传到面板），在下面选择文件。</li>
              </ol>
            </div>
          </div>
          <div class="sms-line">
            <input type="file" id="sync-file" accept=".log,.txt,.har,.json,.zip" hidden>
            <button class="btn sm" id="sync-pick-btn" type="button">选择文件</button>
            <span class="sync-filename" id="sync-file-name">${STATE.syncFile ? esc(STATE.syncFile.name) : '未选择文件（.log / .zip / .har）'}</span>
          </div>
          <textarea id="sync-text" class="input" rows="3" placeholder="也可以直接把日志文本或抓包内容粘贴到这里…"></textarea>
          <div class="sms-line">
            <button class="btn primary" id="sync-submit-btn" type="button">解析并同步会话</button>
          </div>
          <div class="sms-note" id="sync-status"></div>
        </div>` : `
        <div class="sms-pane">
          <div class="sms-line">
            <span class="sms-phone">登录方式</span>
            <select id="sms-channel" class="input">
              <option value="isolated" ${STATE.smsChannel === 'isolated' ? 'selected' : ''}>独立设备登录（推荐 · 不顶号 · 全部 60 项任务）</option>
              <option value="native" ${STATE.smsChannel === 'native' ? 'selected' : ''}>原生 App 登录（全部 60 项任务）</option>
              <option value="h5" ${STATE.smsChannel === 'h5' ? 'selected' : ''}>纯网页登录（不顶号 · 仅网页类活动）</option>
            </select>
          </div>
          <div class="sms-line">
            <span class="sms-phone">验证码发至 <b>${maskPhone(a.phone)}</b> · <b class="risk-note">原生 App 登录会顶掉手机 App 端会话</b></span>
            <button class="btn sm" id="sms-send" type="button">发送验证码</button>
          </div>
          <div class="sms-line">
            <input id="sms-code" class="input mono" placeholder="输入 6 位验证码" inputmode="numeric" maxlength="6" autocomplete="one-time-code">
            <button class="btn sm primary" id="sms-login-btn" type="button">激活并开启自动托管</button>
          </div>
          <div class="sms-note" id="sms-status"></div>
        </div>`}
      </div>` : ''}
    </div>`;
  }).join('');

  return `
    <div class="section-card">
      <div class="section-title"><h3>我的账号</h3><button class="btn sm ghost" data-add-account>${STATE.addAccountOpen ? '收起' : '+ 添加账号'}</button></div>
      <p class="section-desc">只需输入手机号、收一次验证码即可添加并自动登录，不需要抓包或填写任何设备参数。每个账号有独立的活动开关、运行日志与中奖记录。</p>
      ${accs.length ? `<div class="acct-list">${cards}</div>` : emptyBlock('shield', '还没有账号，点右上角「+ 添加账号」输入手机号收验证码即可')}
      ${STATE.addAccountOpen ? `<form class="form-grid account-form" id="account-form">
        <label class="wide">手机号<input class="input mono" name="phone" id="qa-phone" required inputmode="numeric" maxlength="11" placeholder="请输入 11 位手机号" autocomplete="tel"></label>
        <div class="wide sms-line">
          <input id="qa-code" class="input mono" name="code" placeholder="输入 6 位验证码" inputmode="numeric" maxlength="6" autocomplete="one-time-code">
          <button class="btn sm" id="qa-send" type="button">获取验证码</button>
          <button class="btn sm primary" type="submit">添加并登录</button>
        </div>
        <div class="wide sms-note" id="qa-status"></div>
      </form>` : ''}
    </div>`;
}
function meAuto() {
  const auto = STATE.auto || {};
  const plans = (auto.plans || []).filter((p) => p.enabled);
  const decisions = auto.decisions || [];
  const cur = currentAccount();
  const taskOpts = myTasks().filter((t) => t.ready && t.enabled !== false).map((t) => `<option value="${esc(t.id)}">${esc(t.name)}</option>`).join('');
  return `
    <div class="section-card">
      <div class="section-title"><h3>AI 自适应托管 · ${esc((cur && cur.name) || '当前账号')}</h3><label class="switch-line"><input type="checkbox" id="auto-enabled-toggle" ${auto.enabled ? 'checked' : ''}><span>${auto.enabled ? '已开启' : '已暂停'}</span></label></div>
      <p class="section-desc">只调度当前账号已启用的活动；每次运行后按日志自动调整周期与时段（限频退避、已领取降频、失效重试、下线低频探活），不需要手动添加定时任务。</p>
      <div class="mini-grid">
        <div class="mini"><b>${auto.active_plans || 0}</b><span>活跃计划</span></div>
        <div class="mini"><b>${auto.ok_rate || 0}%</b><span>历史成功率</span></div>
        <div class="mini"><b>${auto.decisions_today || 0}</b><span>今日调整</span></div>
        <div class="mini"><b>${decisions.length}</b><span>决策留痕</span></div>
      </div>
      <button class="btn sm ghost" data-act="auto-sync">${icon('refresh')} 重新规划全部任务</button>
    </div>
    <div class="section-card">
      <div class="section-title"><h3>最近 AI 决策</h3><span class="badge brand">自动调时</span></div>
      ${decisions.length ? decisions.slice(0, 12).map((d) => `
        <div class="decision-row"><b>${esc(d.task_name || d.task_id)}</b> ${signalBadge(d.signal)} <span class="badge">${fmtInterval(d.before_interval)} → ${fmtInterval(d.after_interval)}</span>
        <small>${esc(d.reason)} · ${fmtShort(d.created_at)}</small></div>`).join('') : emptyBlock('spark', '运行几次后，AI 调整记录会出现在这里')}
    </div>
    <details class="fold" style="background:var(--surface);border:1px solid var(--line);border-radius:var(--r);padding:14px 18px">
      <summary>${icon('clock')} 高级：全部计划 / 手动 cron / 精确对时（默认无需操作）</summary>
      <div class="fold-inner">
        <div class="section-card" style="box-shadow:none">
          <div class="section-title"><h3>已启用托管计划 (${plans.length})</h3></div>
          ${plans.length ? plans.slice().sort((a, b) => (a.task_name || '').localeCompare(b.task_name || '', 'zh-CN')).map((p) => `
            <div class="plan-row"><b>${esc(p.task_name)}</b>${signalBadge(p.last_signal)}<span class="ltime">${fmtInterval(p.interval_min)} · ${fmtShort(p.next_run)}</span>
            <button class="mini-btn" data-plan-toggle="${esc(p.account_id)}|${esc(p.task_id)}" data-enabled="${p.enabled ? '1' : '0'}">${p.enabled ? '暂停' : '恢复'}</button></div>`).join('') : emptyBlock('clock', '暂无计划')}
        </div>
        <div class="section-card" style="box-shadow:none">
          <div class="section-title"><h3>自定义 cron</h3></div>
          <div class="add-row">
            <select id="cron-task" class="input">${taskOpts}</select>
            <input id="cron-expr" class="input mono" value="0 8 * * *" placeholder="0 8 * * *">
            <button class="btn primary" id="cron-add">添加</button>
          </div>
          <div class="preset-row"><span>快捷：</span>
            <button class="preset" data-cron="0 8 * * *">每天 08:00</button>
            <button class="preset" data-cron="0 12 * * *">每天 12:00</button>
            <button class="preset" data-cron="0 20 * * *">每天 20:00</button>
            <button class="preset" data-cron="0 */4 * * *">每 4 小时</button>
          </div>
          <div style="margin-top:12px">${STATE.schedules.length ? STATE.schedules.map((s) => `
            <div class="plan-row"><b>${esc(s.task_name || s.task_id)}</b><span class="ltime">${esc(s.cron)}</span>
            <button class="mini-btn" data-del-cron="${esc(s.id)}">删除</button></div>`).join('') : '<p class="section-desc" style="margin:0">暂无自定义定时</p>'}</div>
        </div>
        <div class="section-card" style="box-shadow:none">
          <div class="section-title"><h3>精确对时</h3><span class="ltime">服务端 ${fmtTime(new Date(Date.now() + STATE.offsetMs).toISOString())}</span></div>
          <div class="add-row">
            <select id="sk-task" class="input">${taskOpts}</select>
            <input id="sk-at" class="input mono" type="datetime-local" step="1">
            <button class="btn primary" id="sk-add">加入</button>
          </div>
          <div style="margin-top:12px">${STATE.timers.length ? STATE.timers.map((t) => `
            <div class="plan-row"><b>${esc(t.task_name || t.task_id)}</b><span class="ltime">${fmtTime(t.fire_at)}</span>
            <button class="mini-btn" data-del-timer="${t.id}">删除</button></div>`).join('') : '<p class="section-desc" style="margin:0">暂无对时队列</p>'}</div>
        </div>
      </div>
    </details>`;
}
function meNotify() {
  const isAdmin = STATE.role === 'admin';
  const channels = STATE.channels || [];
  const configured = channels.filter((c) => c.configured);
  const s = STATE.notifyValues || {};
  const ev = STATE.notifyEvents || {};
  const ch = channels.find((c) => c.id === STATE.notifyAddId);
  const selOpts = '<option value="">选择推送渠道…</option>' + channels.map((c) =>
    `<option value="${esc(c.id)}" ${STATE.notifyAddId === c.id ? 'selected' : ''}>${esc(c.name)}</option>`).join('');
  const fieldHtml = ch ? ch.fields.map((f) => {
    const val = s[f.key] || '';
    const secret = /密钥|Token|授权码|密码|地址或 Key/i.test(f.label) ? ' type="password"' : '';
    return `<label>${esc(f.label)}<input class="input mono" data-channel-key="${esc(f.key)}" value="${esc(val)}" placeholder="${esc(f.placeholder)}"${secret} autocomplete="off"></label>`;
  }).join('') : '';
  const on = (k) => k === 'notify_enabled' ? STATE.notifyEnabled !== false : ev[k] !== false;
  const notifyUsers = STATE.notifyUsers || [];
  const target = STATE.notifyTargetUser || STATE.userName || '';
  const userCard = isAdmin ? `
    <div class="section-card">
      <div class="section-title"><h3>按用户配置推送</h3><span class="badge brand">${notifyUsers.length} 个用户</span></div>
      <p class="section-desc">每个用户独立保存渠道密钥与事件开关，不同用户可启用不同推送；站内通知对所有用户开放</p>
      <div class="add-row">
        <select id="notify-user-select" class="input">${notifyUsers.map((u) =>
          `<option value="${esc(u.user)}" ${u.user === target ? 'selected' : ''}>${esc(u.user)} · 已启用 ${(u.channels || []).length} 个渠道</option>`).join('')}</select>
      </div>
      <div class="ready-chips" style="margin-top:10px">${notifyUsers.map((u) => {
        const names = (u.channels || []).map((cid) => {
          const c = channels.find((x) => x.id === cid);
          return c ? c.name : cid;
        });
        return `<span class="ready-chip"><span class="av" style="--ch:var(--brand)">${esc(u.user.slice(0, 1).toUpperCase())}</span>${esc(u.user)} <small>${names.length ? esc(names.join('、')) : '未启用外部渠道'}</small></span>`;
      }).join('')}</div>
    </div>` : '';
  return userCard + `
    <div class="section-card">
      <div class="section-title"><h3>${isAdmin ? esc(target) + ' 的推送渠道' : '我的推送渠道'}</h3><span class="badge brand">${configured.length} / ${channels.length} 已启用</span></div>
      <p class="section-desc">下拉选择渠道、填写密钥即可启用；站内通知始终自动记录</p>
      <div class="add-row">
        <select id="channel-select" class="input">${selOpts}</select>
        <button class="btn ghost" id="browser-notify-btn">桌面通知</button>
      </div>
      <div id="channel-add-fields" class="add-fields" ${ch ? '' : 'hidden'}>${fieldHtml}</div>
      <div id="channel-add-actions" class="add-actions" ${ch ? '' : 'hidden'}>
        <button class="btn primary" id="channel-add-btn">添加并启用</button>
        <button class="btn ghost" id="channel-add-test">测试推送</button>
      </div>
      ${configured.length ? `<div class="ready-chips">${configured.map((c) => {
        const m = CH_META[c.id] || { short: c.name.slice(0, 1), color: 'var(--brand)' };
        return `<span class="ready-chip"><span class="av" style="--ch:${m.color}">${esc(m.short)}</span>${esc(c.name)}
          <button data-channel-test="${esc(c.id)}" title="测试">${icon('play')}</button>
          <button data-channel-remove="${esc(c.id)}" title="移除">${icon('x')}</button></span>`;
      }).join('')}</div>` : '<p class="section-desc" style="margin:12px 0 0">暂无外部渠道，站内通知已自动开启</p>'}
    </div>
    <div class="section-card">
      <div class="section-title"><h3>推送事件</h3><button class="btn sm ghost" id="notify-test-all">测试全部</button></div>
      <p class="section-desc">多渠道并发发送，单渠道失败互不影响</p>
      <form id="notify-event-form">
        <div class="event-grid">
          <label class="switch-line"><input type="checkbox" name="notify_enabled" ${on('notify_enabled') ? 'checked' : ''}><span>启用外部推送</span></label>
          <label class="switch-line"><input type="checkbox" name="notify_on_failure" ${on('notify_on_failure') ? 'checked' : ''}><span>任务失败</span></label>
          <label class="switch-line"><input type="checkbox" name="notify_on_success" ${on('notify_on_success') ? 'checked' : ''}><span>任务成功</span></label>
          <label class="switch-line"><input type="checkbox" name="notify_on_prize" ${on('notify_on_prize') ? 'checked' : ''}><span>中奖提醒</span></label>
          <label class="switch-line"><input type="checkbox" name="notify_on_alert" ${on('notify_on_alert') ? 'checked' : ''}><span>账号异常</span></label>
          <label class="switch-line"><input type="checkbox" name="notify_on_ai" ${on('notify_on_ai') ? 'checked' : ''}><span>AI 调度调整</span></label>
        </div>
        <div class="form-actions"><button class="btn primary" type="submit">保存设置</button></div>
      </form>
    </div>`;
}
function meSystem() {
  const s = STATE.settings;
  return `
    <div class="section-card">
      <div class="section-title"><h3>执行参数</h3></div>
      <p class="section-desc">并发数调整后重启服务生效</p>
      <form class="form-grid" id="exec-form">
        <label>并发数<input class="input" name="max_workers" type="number" min="1" max="8" value="${esc(s.max_workers != null ? s.max_workers : 2)}"></label>
        <label>任务超时（秒）<input class="input" name="task_timeout" type="number" min="10" max="7200" value="${esc(s.task_timeout != null ? s.task_timeout : 600)}"></label>
        <label>Python 命令<input class="input mono" name="python" value="${esc(s.python || 'python3')}"></label>
        <label>AI 首轮批次<input class="input" name="auto_batch_size" type="number" min="1" max="8" value="${esc(s.auto_batch_size != null ? s.auto_batch_size : 2)}"></label>
        <label class="wide">允许的网页来源<input class="input" name="allowed_origins" value="${esc(s.allowed_origins || '')}" placeholder="留空即可（同源自动放行）"></label>
        <label class="wide">接口令牌（可选）<input class="input mono" name="api_token" placeholder="留空=仅浏览器登录访问"></label>
        <div class="form-actions"><button class="btn primary" type="submit">保存参数</button></div>
      </form>
    </div>
    <div class="section-card">
      <div class="section-title"><h3>界面偏好</h3></div>
      <div class="settings-row"><div><b>组队签到横幅</b><small>总览页显示组队相关提示</small></div>
        <div class="ctl"><label class="switch-line"><input type="checkbox" id="team-toggle" ${String(s.team_enabled) === '1' ? 'checked' : ''}><span></span></label></div></div>
    </div>
    ${(() => {
      const tools = STATE.internalTools || [];
      const recent = (STATE.runs || []).slice(0, 6);
      return tools.length ? `<div class="section-card">
        <div class="section-title"><h3>运维与诊断</h3><span class="badge">不属于活动</span></div>
        <p class="section-desc">自检、连通性探测、刷新凭证等后台工具，不占活动列表，也不参与自动排程</p>
        ${tools.map((t) => `<div class="plan-row"><b>${esc(t.name)}</b><small class="muted">${esc(t.desc || '')}</small><button class="mini-btn" data-run-task="${esc(t.id)}" ${t.ready ? '' : 'disabled'}>运行</button></div>`).join('')}
        ${recent.length ? `<div class="section-title" style="margin-top:12px"><h3>最近诊断运行</h3></div>
          ${recent.map((r) => `<div class="plan-row"><b>${esc(r.task_name || r.task_id)}</b><small class="muted">${fmtShort(r.finished_at || r.queued_at)} · ${esc(RUN_STATUS[r.status] || r.status)}</small><button class="mini-btn" data-open-run="${esc(r.id)}">日志</button></div>`).join('')}` : ''}
      </div>` : '';
    })()}
    <div class="section-card">
      <div class="section-title"><h3>运行信息</h3></div>
      <div class="kv">
        <div><span>面板版本</span><b>${esc(STATE.version)}</b></div>
        <div><span>活动注册表</span><b>${esc(STATE.configVersion)}</b></div>
        <div><span>活动总数</span><b>${STATE.taskTotal || STATE.tasks.filter((t) => !t.internal).length}</b></div>
        <div><span>托管计划</span><b>${STATE.planTotal || (STATE.auto || {}).active_plans || 0}</b></div>
      </div>
    </div>`;
}

/* ==================== 日志抽屉 ==================== */
function openDrawer(runId) {
  STATE.activeRunId = Number(runId);
  STATE.activeRun = null;
  STATE.runLogLines = [];
  $('#log-drawer').hidden = false;
  $('#drawer-scrim').hidden = false;
  $('#log-title').textContent = '加载中…';
  $('#log-sub').textContent = '';
  $('#log-body').textContent = '';
  $('#log-cancel').hidden = true;
  selectRun(STATE.activeRunId);
}
function closeDrawer() {
  $('#log-drawer').hidden = true;
  $('#drawer-scrim').hidden = true;
  STATE.activeRunId = 0;
}
async function selectRun(runId) {
  runId = Number(runId);
  try {
    const data = await api('/api/runs/' + runId);
    if (STATE.activeRunId !== runId) return;
    STATE.activeRun = data.run;
    STATE.runLogLines = String(data.run.log || '').split('\n');
    while (STATE.runLogLines.length && STATE.runLogLines[STATE.runLogLines.length - 1] === '') STATE.runLogLines.pop();
    renderLogHeader();
    renderLogLines(true);
  } catch (err) { toast(err.message, 'err'); }
}
function activeRunView() {
  const id = Number(STATE.activeRunId);
  return STATE.runs.find((r) => r.id === id) || (STATE.activeRun && STATE.activeRun.id === id ? STATE.activeRun : null);
}
function renderLogHeader() {
  const run = activeRunView();
  if (!run) { $('#log-title').textContent = '运行日志'; $('#log-sub').textContent = ''; $('#log-cancel').hidden = true; return; }
  $('#log-title').textContent = run.task_name || run.task_id || '运行日志';
  $('#log-sub').textContent = `#${run.id} · ${RUN_STATUS[run.status] || run.status} · ${run.account_label || '自动'} · 耗时 ${duration(run)}`;
  $('#log-cancel').hidden = !(run.status === 'queued' || run.status === 'running');
}
function lineClass(line) {
  if (/\[失败\]|\[ERROR\]|ERROR|Traceback|Exception|error:|失败|异常|❌/.test(line)) return 'err';
  if (/\[success\]|成功|✅|已完成|\[OK\]/i.test(line)) return 'ok';
  if (/\[未接入\]|警告|⚠|超时|跳过|WARN/i.test(line)) return 'warn';
  if (/^\[(开始|系统|步骤|确认|凭据|external)\]|^\$ |^# /.test(line)) return 'dim';
  return '';
}
function renderLogLines(forceScroll) {
  const box = $('#log-body');
  const f = STATE.logFilter.trim().toLowerCase();
  const lines = STATE.runLogLines.filter((l) => !f || l.toLowerCase().includes(f));
  box.innerHTML = lines.length ? lines.map((l) => `<div class="log-line ${lineClass(l)}">${esc(l)}</div>`).join('') : (STATE.runLogLines.length ? '<div class="log-line dim">没有匹配的日志行</div>' : '');
  if (forceScroll || STATE.logFollow) box.scrollTop = box.scrollHeight;
}
function appendLiveLog(runId, line) {
  if (!STATE.activeRunId || Number(runId) !== Number(STATE.activeRunId)) return;
  STATE.runLogLines.push(line);
  if (STATE.runLogLines.length > 4000) STATE.runLogLines.splice(0, 1000);
  renderLogLines();
}
function syncActiveRun() {
  if (!STATE.activeRunId || $('#log-drawer').hidden) return;
  const latest = STATE.runs.find((r) => r.id === Number(STATE.activeRunId));
  if (!latest) return;
  if (STATE.activeRun && latest.status !== STATE.activeRun.status) {
    const was = STATE.activeRun.status;
    STATE.activeRun = latest;
    renderLogHeader();
    if (['success', 'failed', 'canceled'].includes(latest.status) && !['success', 'failed', 'canceled'].includes(was)) {
      selectRun(latest.id);
    }
  } else if (!STATE.activeRun) renderLogHeader();
}

/* ==================== SSE ==================== */
function connectEvents() {
  if (STATE.es) { STATE.es.close(); STATE.es = null; }
  if (STATE.needLogin) return;
  const es = new EventSource('/api/events' + (STATE.token ? '?token=' + encodeURIComponent(STATE.token) : ''));
  STATE.es = es;
  es.onopen = () => setConnected(true);
  es.onerror = () => {
    if (!STATE.needLogin) setConnected(false);
    es.close(); STATE.es = null;
    setTimeout(() => { if (!STATE.es && !STATE.needLogin) connectEvents(); }, 4000);
  };
  es.onmessage = (ev) => {
    let data; try { data = JSON.parse(ev.data); } catch (e) { return; }
    switch (data.type) {
      case 'hello': setConnected(true); if (data.version) STATE.version = data.version; break;
      case 'log': appendLiveLog(data.run_id, data.line); break;
      case 'run': case 'prize': case 'ai': scheduleRefresh(500); break;
      case 'queue': STATE.queue = data.pending || 0; break;
      case 'notification':
        if (data.notification) {
          STATE.unread = Math.max(0, (STATE.unread || 0) + (data.notification.read ? 0 : 1));
          STATE.notifications = [data.notification].concat(STATE.notifications || []).slice(0, 60);
          renderChrome();
          if (STATE.view === 'feed' && STATE.feedTab === 'notices') renderFeed();
          if (['alert', 'prize'].includes(data.notification.level)) browserNotify(data.notification.title, data.notification.body || '');
        }
        break;
    }
  };
}
function browserNotify(title, body) {
  if (!('Notification' in window) || Notification.permission !== 'granted') return;
  try { new Notification(title, { body }); } catch (e) {}
}
function requestBrowserNotify() {
  if (!('Notification' in window)) { toast('当前浏览器不支持桌面通知', 'err'); return; }
  Notification.requestPermission().then((p) => toast(p === 'granted' ? '桌面通知已开启' : '未授予通知权限', p === 'granted' ? 'ok' : 'err'));
}

/* ==================== 路由 ==================== */
function setView(view, opts) {
  if (!VIEW_META[view]) view = 'home';
  if (isAdmin()) view = ADMIN_VIEW;
  STATE.view = view;
  if (opts && opts.mt) STATE.meTab = opts.mt;
  $$('.user-only').forEach((el) => el.classList.toggle('active', el.dataset.view === view));
  $$('.admin-only[data-admin-tab]').forEach((el) => el.classList.toggle('active', el.dataset.adminTab === STATE.meTab));
  $$('.view').forEach((el) => { el.hidden = el.dataset.view !== view; });
  if (isAdmin()) {
    const meta = ADMIN_TABS[STATE.meTab] || ADMIN_TABS.users;
    $('#page-title').textContent = meta.title;
    $('#page-sub').textContent = meta.sub;
    document.title = '管理后台 · ' + meta.title + ' · 移动活动助手';
  } else {
    $('#page-title').textContent = VIEW_META[view].title;
    $('#page-sub').textContent = VIEW_META[view].sub;
    document.title = VIEW_META[view].title + ' · 移动活动助手';
  }
  if (STATE.loaded) renderCurrent();
  window.scrollTo({ top: 0 });
}
function routeFromHash() {
  const m = (location.hash || '').match(/^#\/([a-z]+)/);
  const view = m && VIEW_META[m[1]] ? m[1] : 'home';
  if (isAdmin()) {
    if (location.hash !== '#/' + ADMIN_VIEW) history.replaceState(null, '', '#/' + ADMIN_VIEW);
    setView(ADMIN_VIEW);
    return;
  }
  if (!m || !VIEW_META[m[1]]) history.replaceState(null, '', '#/home');
  setView(view);
}
function go(view, opts) {
  if (!VIEW_META[view]) view = 'home';
  if (isAdmin()) view = ADMIN_VIEW;
  if (opts && opts.mt) STATE.meTab = opts.mt;
  if (location.hash !== '#/' + view) location.hash = '#/' + view;
  setView(view);
}

/* ==================== 操作 ==================== */
async function runTask(taskId) {
  const task = STATE.tasks.find((t) => t.id === taskId)
    || (isAdmin() ? (STATE.internalTools || []).find((t) => t.id === taskId) : null);
  if (!task) return;
  if (!isAdmin() && !task.ready) { toast(task.state_text || '这个任务当前不可执行', 'err'); return; }
  try {
    const body = (task.internal || !STATE.accountId) ? {} : { accounts: [STATE.accountId] };
    const data = await api('/api/tasks/' + encodeURIComponent(taskId) + '/run', { method: 'POST', body });
    toast('已加入队列：' + task.name, 'ok');
    if (isAdmin()) { scheduleRefresh(250); return; }
    STATE.activeRunId = data.run_ids[0] || 0;
    STATE.runLogLines = [];
    go('feed');
    STATE.feedTab = 'runs';
    renderFeed();
    scheduleRefresh(200);
    if (STATE.activeRunId) setTimeout(() => openDrawer(STATE.activeRunId), 300);
  } catch (err) { toast(err.message, 'err'); }
}
async function runAllBatch(btn) {
  const list = batchTasks();
  if (!list.length) { toast('当前没有可执行的任务', 'err'); return; }
  const ok = await confirmDialog('一键运行全部任务', `将把 ${list.length} 个可执行任务加入队列（自动排除秒杀对时与超长任务）。`, '开始运行');
  if (!ok) return;
  if (btn) btn.disabled = true;
  let queued = 0;
  for (const t of list) {
    try {
      await api('/api/tasks/' + encodeURIComponent(t.id) + '/run', {
        method: 'POST', body: STATE.accountId ? { accounts: [STATE.accountId] } : {},
      });
      queued++;
    } catch (e) {}
  }
  if (btn) btn.disabled = false;
  toast('已加入队列 ' + queued + ' 个任务', 'ok');
  STATE.feedTab = 'runs';
  go('feed');
  scheduleRefresh(200);
}
async function keepaliveNow(aid) {
  try {
    const res = await api('/api/account/keepalive', { method: 'POST', body: { account_id: aid || STATE.accountId || '' } });
    if (res.ok) toast('保活成功：长效凭证已刷新', 'ok');
    else toast('保活失败：' + (res.error || '需要短信验证码'), 'err');
    scheduleRefresh(300);
  } catch (err) { toast(err.message, 'err'); }
}
async function cancelRun(runId) {
  try { await api('/api/runs/' + runId + '/cancel', { method: 'POST', body: {} }); toast('已发送终止指令', 'ok'); scheduleRefresh(250); }
  catch (err) { toast(err.message, 'err'); }
}
function fillSmsSelect() {
  updateQaStatus();
  if (!$('#sms-status')) return;
  updateSmsStatus();
}
function updateQaStatus() {
  const box = $('#qa-status'), btn = $('#qa-send');
  if (box) {
    const err = STATE.qaError ? '<span class="risk-note">' + esc(STATE.qaError) + '</span> ' : '';
    if (STATE.qaCountdown > 0) {
      box.innerHTML = err + `<span class="badge warn">${STATE.qaCountdown}s 后可重发</span> <span class="sms-hint">验证码已发至 ${maskPhone(STATE.qaSentPhone || '')}，请输入最新一条短信里的 6 位数字</span>`;
    } else {
      box.innerHTML = err + '<span class="badge">只需手机号 + 验证码 · 设备参数自动补全，无需抓包</span>';
    }
  }
  if (btn) {
    btn.textContent = STATE.qaCountdown > 0 ? (STATE.qaCountdown + 's 后重发') : '获取验证码';
    btn.disabled = STATE.qaCountdown > 0;
  }
}
function startQaCountdown(sec) {
  clearInterval(STATE.qaTimer);
  STATE.qaCountdown = sec;
  updateQaStatus();
  STATE.qaTimer = setInterval(() => {
    STATE.qaCountdown--;
    if (STATE.qaCountdown <= 0) {
      clearInterval(STATE.qaTimer); STATE.qaTimer = null; STATE.qaCountdown = 0;
    }
    updateQaStatus();
  }, 1000);
}
function currentSmsAccount() {
  const el = $('#sms-account');
  return STATE.accounts.find((a) => String(a.id) === (el ? el.value : '')) || STATE.accounts[0] || null;
}
async function setAccount(id) {
  if (!id || id === STATE.accountId) return;
  STATE.accountId = id;
  localStorage.setItem(LS.account, id);
  try { await refreshAll(); toast('已切换账号工作区', 'ok'); }
  catch (err) { toast(err.message, 'err'); }
}
async function toggleAccountTask(taskId, enabled) {
  const acc = currentAccount();
  if (!acc) { toast('请先添加账号', 'err'); return; }
  try {
    await api('/api/accounts/' + encodeURIComponent(acc.id) + '/tasks', {
      method: 'POST', body: { task_id: taskId, enabled },
    });
    const t = STATE.tasks.find((x) => x.id === taskId);
    toast((enabled ? '已启用：' : '已停用：') + ((t && t.name) || taskId), 'ok');
    scheduleRefresh(150);
  } catch (err) { toast(err.message, 'err'); }
}
function updateSmsStatus(overrideHtml, overrideClass) {
  const box = $('#sms-status'), phone = $('#sms-phone');
  if (!box) return;
  const acc = currentSmsAccount();
  if (phone) phone.value = acc ? (acc.phone || '') : '';
  if (overrideHtml !== undefined) { box.innerHTML = overrideHtml; return; }
  const err = STATE.smsError ? '<span class="risk-note">' + esc(STATE.smsError) + '</span> ' : '';
  if (!acc) box.innerHTML = '<span class="badge warn">请点右上角「+ 添加账号」，输手机号收验证码即可</span>';
  else if (STATE.smsCountdown > 0) box.innerHTML = err + `<span class="badge warn">${STATE.smsCountdown}s 后可重发</span> <span class="sms-hint">验证码已发至 ${maskPhone(STATE.smsSentPhone || (acc.phone || ''))}，请输入最新一条短信里的 6 位数字</span>`;
  else box.innerHTML = err + '<span class="badge">验证码直接发送至本机号码，无需抓包</span>';
}
function startSmsCountdown(sec) {
  clearInterval(STATE.smsTimer);
  STATE.smsCountdown = sec;
  updateSmsStatus();
  STATE.smsTimer = setInterval(() => {
    STATE.smsCountdown--;
    if (STATE.smsCountdown <= 0) { clearInterval(STATE.smsTimer); STATE.smsCountdown = 0; }
    updateSmsStatus();
  }, 1000);
}
function fillTaskSelects() {
  ['cron-task', 'sk-task'].forEach((id) => {
    const sel = document.getElementById(id);
    if (!sel) return;
    const prev = sel.value;
    sel.innerHTML = STATE.tasks.filter((t) => t.ready).map((t) => `<option value="${esc(t.id)}">${esc(t.name)}</option>`).join('');
    if (prev) sel.value = prev;
  });
}
function channelFormBody(cid) {
  const ch = (STATE.channels || []).find((c) => c.id === cid);
  if (!ch) return { ch: null, body: {} };
  const body = {};
  ch.fields.forEach((f) => {
    const inp = document.querySelector(`[data-channel-key="${CSS.escape(f.key)}"]`);
    if (inp) body[f.key] = inp.value.trim();
  });
  return { ch, body };
}
function notifyPayload(extra) {
  return isAdmin() ? { user: STATE.notifyTargetUser, ...extra } : extra;
}
async function addSelectedChannel(testOnly) {
  const { ch, body } = channelFormBody(STATE.notifyAddId);
  if (!ch) { toast('请先选择推送渠道', 'err'); return; }
  const missing = ch.fields.filter((f) => !/可选/.test(f.label) && !(body[f.key] || STATE.notifyValues[f.key]));
  if (missing.length) { toast('请填写：' + missing.map((f) => f.label).join('、'), 'err'); return; }
  try {
    await api('/api/notify/settings', { method: 'POST', body: notifyPayload({ ...body, notify_enabled: 1 }) });
    if (testOnly) {
      await api('/api/notify/test', { method: 'POST', body: notifyPayload({ channel: ch.id }) });
      toast('已添加并送达：' + ch.name, 'ok');
    } else toast('已添加并启用：' + ch.name, 'ok');
    STATE.notifyAddId = '';
    await refreshAll();
  } catch (err) { toast(err.message, 'err'); }
}
async function testChannel(cid) {
  try { const d = await api('/api/notify/test', { method: 'POST', body: notifyPayload(cid ? { channel: cid } : {}) }); toast('测试送达：' + (d.channels || []).join('、'), 'ok'); }
  catch (err) { toast(err.message, 'err'); }
}
async function removeChannel(cid) {
  const ch = (STATE.channels || []).find((c) => c.id === cid);
  if (!ch) return;
  const ok = await confirmDialog('移除渠道', `确定移除「${ch.name}」的配置？`, '移除', true);
  if (!ok) return;
  const body = {}; ch.fields.forEach((f) => { body[f.key] = ''; });
  try { await api('/api/notify/settings', { method: 'POST', body: notifyPayload(body) }); toast('已移除：' + ch.name, 'ok'); await refreshAll(); }
  catch (err) { toast(err.message, 'err'); }
}

/* ==================== 事件绑定 ==================== */
function bindEvents() {
  window.addEventListener('hashchange', routeFromHash);
  $('#login-form').addEventListener('submit', submitLogin);
  $('#logout-btn').addEventListener('click', doLogout);
  $('#theme-btn').addEventListener('click', () => {
    const next = document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark';
    applyTheme(next); localStorage.setItem(LS.theme, next);
  });
  $('#refresh-btn').addEventListener('click', async () => {
    try { await refreshAll(); toast('已刷新', 'ok'); } catch (err) { if (err.message !== '请先登录') toast(err.message, 'err'); }
  });
  $('#bell-btn').addEventListener('click', () => {
    go('feed'); STATE.feedTab = 'notices'; renderFeed();
    api('/api/notifications/read', { method: 'POST', body: {} }).then(() => scheduleRefresh(150)).catch(() => {});
  });
  $('#modal-cancel').addEventListener('click', () => closeModal(false));
  $('#modal-ok').addEventListener('click', () => closeModal(true));
  $('#avatar-btn').addEventListener('click', (e) => {
    e.stopPropagation();
    STATE.userMenuOpen = !STATE.userMenuOpen;
    $('#user-dropdown').hidden = !STATE.userMenuOpen;
  });
  document.addEventListener('click', (e) => {
    if (STATE.userMenuOpen && !e.target.closest('#user-menu')) {
      STATE.userMenuOpen = false;
      $('#user-dropdown').hidden = true;
    }
  });
  $('#pwd-cancel').addEventListener('click', closePwdModal);
  $('#pwd-mask').addEventListener('click', (e) => { if (e.target.id === 'pwd-mask') closePwdModal(); });
  $('#pwd-form').addEventListener('submit', submitPassword);
  $('#upwd-cancel').addEventListener('click', closeUserPwdModal);
  $('#upwd-mask').addEventListener('click', (e) => { if (e.target.id === 'upwd-mask') closeUserPwdModal(); });
  $('#upwd-form').addEventListener('submit', submitUserPassword);
  $('#drawer-close').addEventListener('click', closeDrawer);
  $('#drawer-scrim').addEventListener('click', closeDrawer);
  $('#log-filter').addEventListener('input', (e) => { STATE.logFilter = e.target.value; renderLogLines(true); });
  $('#log-follow').addEventListener('change', (e) => { STATE.logFollow = e.target.checked; });
  $('#log-copy').addEventListener('click', async () => {
    const text = STATE.runLogLines.join('\n');
    try { await navigator.clipboard.writeText(text); toast('日志已复制', 'ok'); }
    catch (e) { toast('复制失败，请使用下载', 'err'); }
  });
  $('#log-download').addEventListener('click', () => {
    const blob = new Blob([STATE.runLogLines.join('\n')], { type: 'text/plain;charset=utf-8' });
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = `cmcc-run-${STATE.activeRunId}.log`;
    a.click(); URL.revokeObjectURL(a.href);
  });
  $('#log-cancel').addEventListener('click', () => { if (STATE.activeRunId) cancelRun(STATE.activeRunId); });
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') {
      if (!$('#upwd-mask').hidden) closeUserPwdModal();
      else if (!$('#pwd-mask').hidden) closePwdModal();
      else if (!$('#modal').hidden) closeModal(false);
      else if (!$('#log-drawer').hidden) closeDrawer();
    }
  });

  /* --- 输入类（事件委托，避免重渲染后失焦） --- */
  document.addEventListener('input', async (e) => {
    const t = e.target;
    if (t.id === 'script-search') { STATE.scriptSearch = t.value; const box = $('#script-list'); if (box) box.innerHTML = renderScriptRows(); return; }
    if (t.id === 'task-search') { STATE.taskSearch = t.value; renderTasks(); const el = $('#task-search'); if (el) { el.focus(); el.setSelectionRange(t.value.length, t.value.length); } }
    else if (t.id === 'run-search') { STATE.runSearch = t.value; renderFeed(); const el = $('#run-search'); if (el) { el.focus(); el.setSelectionRange(t.value.length, t.value.length); } }
    else if (t.id === 'prize-search') { STATE.prizeSearch = t.value; renderFeed(); const el = $('#prize-search'); if (el) { el.focus(); el.setSelectionRange(t.value.length, t.value.length); } }
    else if (t.closest('#notify-event-form, #exec-form, #account-form')) { const f = t.closest('form'); if (f) f.dataset.dirty = '1'; }
  });
  document.addEventListener('change', async (e) => {
    const t = e.target;
    if (t.id === 'account-switch') { setAccount(t.value); }
    else if (t.dataset && t.dataset.urole) {
      try { await api('/api/users/' + encodeURIComponent(t.dataset.urole), { method: 'PUT', body: { role: t.value } }); toast('角色已更新', 'ok'); await refreshAll(); renderMe(); }
      catch (err) { toast(err.message, 'err'); renderMe(); }
    }
    else if (t.dataset && t.dataset.taskToggle) { toggleAccountTask(t.dataset.taskToggle, t.checked); }
    else if (t.id === 'task-state') { STATE.taskState = t.value; renderTasks(); }
    else if (t.id === 'earn-month') {
      STATE.earnMonth = t.value;
      try { await pullActivity(); renderFeed(); } catch (err) { toast(err.message, 'err'); }
    }
    else if (t.id === 'sms-account') { updateSmsStatus(); }
    else if (t.id === 'sms-channel') { STATE.smsChannel = t.value || 'native'; STATE.smsError = ''; renderMe(); }
    else if (t.id === 'sync-file') {
      STATE.syncFile = (t.files && t.files[0]) || null;
      const lbl = $('#sync-file-name');
      if (lbl) lbl.textContent = STATE.syncFile ? STATE.syncFile.name + '（' + Math.round(STATE.syncFile.size / 1024) + ' KB）' : '未选择文件';
    }
    else if (t.id === 'channel-select') { STATE.notifyAddId = t.value; renderMe(); }
    else if (t.id === 'notify-user-select') {
      STATE.notifyTargetUser = t.value; STATE.notifyAddId = '';
      await refreshAll(); renderMe();
    }
    else if (t.id === 'auto-enabled-toggle') {
      try { await api('/api/settings', { method: 'POST', body: { auto_enabled: t.checked } }); toast(t.checked ? 'AI 自适应托管已开启' : 'AI 托管已暂停', 'ok'); scheduleRefresh(200); }
      catch (err) { toast(err.message, 'err'); }
    } else if (t.id === 'team-toggle') {
      try { await api('/api/settings', { method: 'POST', body: { team_enabled: t.checked } }); toast('已保存', 'ok'); }
      catch (err) { toast(err.message, 'err'); }
    } else if (t.closest('#notify-event-form, #exec-form, #account-form')) { const f = t.closest('form'); if (f) f.dataset.dirty = '1'; }
  });
  document.addEventListener('submit', async (e) => {
    const f = e.target;
    if (f.id === 'nu-add-form') {
      e.preventDefault();
      const u = $('#nu-user').value.trim(), p = $('#nu-pass').value, r = $('#nu-role').value;
      try {
        await api('/api/users', { method: 'POST', body: { user: u, password: p, role: r } });
        toast('已添加用户 ' + u, 'ok');
        $('#nu-user').value = ''; $('#nu-pass').value = '';
        await refreshAll(); renderMe();
      } catch (err) { toast(err.message, 'err'); }
      return;
    }
    if (f.id === 'script-form') {
      e.preventDefault();
      const file = $('#script-file') ? ($('#script-file').files || [])[0] : null;
      const status = $('#script-status');
      if (!file) { toast('请先选择一个 .py 脚本文件', 'err'); return; }
      if (!/\.py$/i.test(file.name)) { toast('仅支持 .py 脚本文件', 'err'); return; }
      if (file.size > 512 * 1024) { toast('脚本不能超过 512KB', 'err'); return; }
      const btn = f.querySelector('button[type=submit]');
      if (btn) btn.disabled = true;
      if (status) status.textContent = '正在校验并注册活动…';
      try {
        const bytes = new Uint8Array(await file.arrayBuffer());
        let bin = '';
        const chunk = 0x8000;
        for (let i = 0; i < bytes.length; i += chunk) bin += String.fromCharCode.apply(null, bytes.subarray(i, i + chunk));
        const body = {
          filename: file.name, content_b64: btoa(bin),
          name: ($('#script-name').value || '').trim(),
          group: ($('#script-group').value || 'uploaded').trim(),
          desc: ($('#script-desc').value || '').trim(),
          args: ($('#script-args').value || '').trim(),
        };
        const res = await api('/api/scripts', { method: 'POST', body });
        if (status) status.textContent = '';
        toast('已上传并注册活动：' + res.name + '（用户端立即可用）', 'ok');
        f.reset();
        await refreshAll(); renderMe();
      } catch (err) {
        if (status) status.innerHTML = '<span class="risk-note">' + esc(err.message) + '</span>';
        toast(err.message, 'err');
      } finally { if (btn) btn.disabled = false; }
      return;
    }
    if (f.id === 'notify-event-form') {
      e.preventDefault();
      const body = {};
      ['notify_enabled', 'notify_on_success', 'notify_on_failure', 'notify_on_prize', 'notify_on_alert', 'notify_on_ai'].forEach((k) => { body[k] = f[k].checked; });
      try { await api('/api/notify/settings', { method: 'POST', body: notifyPayload(body) }); toast('推送设置已保存', 'ok'); scheduleRefresh(200); } catch (err) { toast(err.message, 'err'); }
    } else if (f.id === 'exec-form') {
      e.preventDefault();
      try {
        const body = { max_workers: Number(f.max_workers.value), task_timeout: Number(f.task_timeout.value), python: f.python.value.trim() || 'python3', auto_batch_size: Number(f.auto_batch_size.value), allowed_origins: f.allowed_origins.value.trim() };
        if (f.api_token.value.trim()) body.api_token = f.api_token.value.trim();
        await api('/api/settings', { method: 'POST', body }); toast('已保存', 'ok'); scheduleRefresh(200);
      } catch (err) { toast(err.message, 'err'); }
    } else if (f.id === 'account-form') {
      e.preventDefault();
      const phone = (f.phone.value || '').trim();
      const code = (f.code.value || '').trim();
      if (!/^1[3-9]\d{9}$/.test(phone)) { STATE.qaError = '请输入正确的 11 位手机号'; updateQaStatus(); toast(STATE.qaError, 'err'); return; }
      if (!/^\d{6}$/.test(code)) { STATE.qaError = '请输入 6 位短信验证码'; updateQaStatus(); toast(STATE.qaError, 'err'); return; }
      const btn = f.querySelector('button[type=submit]');
      if (btn) btn.disabled = true;
      try {
        const res = await api('/api/account/quick-add', { method: 'POST', body: { phone, code } });
        if (res.id) { STATE.accountId = res.id; localStorage.setItem(LS.account, res.id); }
        STATE.addAccountOpen = false;
        STATE.smsOpen = undefined;
        STATE.qaError = ''; STATE.qaSentPhone = ''; STATE.qaCountdown = 0;
        f.reset();
        toast(res.reused ? '该手机号已存在，已重新登录并激活全部任务' : '添加成功！已登录并开启自动托管', 'ok');
        scheduleRefresh(150);
      } catch (err) { STATE.qaError = err.message; updateQaStatus(); toast(err.message, 'err'); }
      finally { if (btn) btn.disabled = false; }
    }
  });

  /* --- 点击类 --- */
  document.addEventListener('click', async (e) => {
    const t = e.target;
    const ud = t.closest('[data-ud]');
    if (ud) {
      STATE.userMenuOpen = false;
      $('#user-dropdown').hidden = true;
      const a = ud.dataset.ud;
      if (a === 'logout') { doLogout(); return; }
      if (a === 'password') { openPwdModal(); return; }
      if (a === 'theme') {
        const next = document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark';
        applyTheme(next); localStorage.setItem(LS.theme, next);
        return;
      }
      return;
    }
    const sf = t.closest('[data-sfilter]');
    if (sf) { STATE.scriptFilter = sf.dataset.sfilter; renderMe(); return; }
    const delOrphan = t.closest('[data-del-orphan]');
    if (delOrphan) {
      const ok = await confirmDialog('删除未注册脚本', `确定删除文件「${delOrphan.dataset.delOrphan}」？`, '删除', true);
      if (ok) {
        try { await api('/api/scripts/orphan/' + encodeURIComponent(delOrphan.dataset.delOrphan), { method: 'DELETE' }); toast('文件已删除', 'ok'); await refreshAll(); renderMe(); }
        catch (err) { toast(err.message, 'err'); }
      }
      return;
    }
    const delScript = t.closest('[data-del-script]');
    if (delScript) {
      const id = delScript.dataset.delScript;
      const ok = await confirmDialog('删除上传脚本', '将同时移除该活动注册与脚本文件，确定继续？', '删除', true);
      if (ok) {
        try { await api('/api/scripts/' + encodeURIComponent(id), { method: 'DELETE' }); toast('已删除脚本与活动', 'ok'); await refreshAll(); renderMe(); }
        catch (err) { toast(err.message, 'err'); }
      }
      return;
    }
    if (t.id === 'nu-add') {
      const u = $('#nu-user').value.trim(), p = $('#nu-pass').value, r = $('#nu-role').value;
      try {
        await api('/api/users', { method: 'POST', body: { user: u, password: p, role: r } });
        toast('已添加用户 ' + u, 'ok');
        $('#nu-user').value = ''; $('#nu-pass').value = '';
        await refreshAll(); renderMe();
      } catch (err) { toast(err.message, 'err'); }
      return;
    }
    const uDel = t.closest('[data-udel]');
    if (uDel) {
      const u = uDel.dataset.udel;
      const ok = await confirmDialog('删除用户', `确认删除用户「${u}」？该用户的登录会话与推送配置将一并失效。`, '删除', true);
      if (!ok) return;
      try { await api('/api/users/' + encodeURIComponent(u), { method: 'DELETE' }); toast('已删除 ' + u, 'ok'); await refreshAll(); renderMe(); }
      catch (err) { toast(err.message, 'err'); }
      return;
    }
    const uPwd = t.closest('[data-upwd]');
    if (uPwd) { openUserPwdModal(uPwd.dataset.upwd); return; }
    const adminTab = t.closest('[data-admin-tab]');
    if (adminTab) {
      STATE.meTab = adminTab.dataset.adminTab;
      localStorage.setItem(LS.adminTab, STATE.meTab);
      STATE.notifyAddId = '';
      setView(ADMIN_VIEW);
      applyRoleChrome();
      return;
    }
    const nav = t.closest('.rail-item[data-view], .tab-item[data-view]');
    if (nav) { go(nav.dataset.view); return; }
    const goBtn = t.closest('[data-go]');
    if (goBtn) { go(goBtn.dataset.go, { mt: goBtn.dataset.mt }); return; }
    if (t.closest('[data-act="activate-native"]')) {
      const acc = currentAccount() || (STATE.accounts || [])[0];
      STATE.smsOpen = acc ? acc.id : '';
      STATE.smsChannel = 'isolated';
      go('me', { mt: 'account' });
      return;
    }
    const ft = t.closest('[data-ft]');
    if (ft) { STATE.feedTab = ft.dataset.ft; renderFeed(); return; }
    const ek = t.closest('[data-ekind]');
    if (ek) {
      STATE.earnKind = ek.dataset.ekind || '';
      try { await pullActivity(); renderFeed(); } catch (err) { toast(err.message, 'err'); }
      return;
    }
    const sc = t.closest('[data-scope]');
    if (sc) {
      const next = sc.dataset.scope;
      if (STATE.feedScope !== next) {
        STATE.feedScope = next;
        try { await pullActivity(); } catch (err) { toast(err.message, 'err'); }
        renderAll();
      }
      return;
    }
    const smsOpen = t.closest('[data-sms-open]');
    if (smsOpen) {
      const aid = smsOpen.dataset.smsOpen;
      const curOpen = STATE.smsOpen || '';
      STATE.smsOpen = curOpen === aid ? null : aid;
      renderMe();
      if (STATE.smsOpen) {
        const acc = STATE.accounts.find((a) => a.id === aid);
        const status = (STATE.account_status || []).find((s) => s.id === aid) || {};
        if (acc && status.keepalive_ok && !status.need_sms) {
          toast(status.device_isolated ? '独立设备会话运行中，无需重复激活' : '短信验证码登录后即可执行全部活动任务', 'ok');
        }
        const code = $('#sms-code'); if (code) setTimeout(() => code.focus(), 50);
      }
      return;
    }
    const addAcc = t.closest('[data-add-account]');
    if (addAcc) { STATE.addAccountOpen = !STATE.addAccountOpen; renderMe();
      updateQaStatus(); if (STATE.addAccountOpen) { const p = $('#qa-phone'); if (p) setTimeout(() => p.focus(), 30); }
      return; }
    const useAcc = t.closest('[data-use-account]');
    if (useAcc) { setAccount(useAcc.dataset.useAccount); return; }
    const mt = t.closest('[data-mt]');
    if (mt) { STATE.meTab = mt.dataset.mt; renderMe(); return; }
    const rf = t.closest('[data-rf]');
    if (rf) { STATE.runFilter = rf.dataset.rf; renderFeed(); return; }
    const tg = t.closest('[data-toggle-group]');
    if (tg) {
      const g = tg.dataset.toggleGroup;
      if (!(STATE.openGroups instanceof Set)) STATE.openGroups = new Set();
      if (STATE.openGroups.has(g)) STATE.openGroups.delete(g); else STATE.openGroups.add(g);
      renderTasks(); return;
    }
    const rt = t.closest('[data-run-task]');
    if (rt) { runTask(rt.dataset.runTask); return; }
    const orun = t.closest('[data-open-run]');
    if (orun) { openDrawer(orun.dataset.openRun); return; }
    const preset = t.closest('[data-cron]');
    if (preset) { const el = $('#cron-expr'); if (el) { el.value = preset.dataset.cron; el.focus(); } return; }
    const act = t.closest('[data-act]');
    if (act) {
      const a = act.dataset.act;
      if (a === 'run-all') runAllBatch(act);
      else if (a === 'keepalive') keepaliveNow(act.dataset.aid || '');
      else if (a === 'auto-sync') { try { await api('/api/auto/sync', { method: 'POST', body: {} }); toast('已重新规划', 'ok'); scheduleRefresh(200); } catch (err) { toast(err.message, 'err'); } }
      else if (a === 'read-all') { api('/api/notifications/read', { method: 'POST', body: {} }).then(() => scheduleRefresh(150)).catch(() => {}); }
      else if (a === 'clear-notes') {
        const ok = await confirmDialog('清空消息记录', '将删除站内通知与推送历史，确定继续？', '清空', true);
        if (ok) { try { await api('/api/notifications', { method: 'DELETE' }); toast('已清空', 'ok'); scheduleRefresh(150); } catch (err) { toast(err.message, 'err'); } }
      }
      return;
    }
    const chTest = t.closest('[data-channel-test]');
    if (chTest) { testChannel(chTest.dataset.channelTest); return; }
    const chRm = t.closest('[data-channel-remove]');
    if (chRm) { removeChannel(chRm.dataset.channelRemove); return; }
    const planTg = t.closest('[data-plan-toggle]');
    if (planTg) {
      const [aid, tid] = planTg.dataset.planToggle.split('|');
      try { await api('/api/auto/plan', { method: 'POST', body: { account_id: aid, task_id: tid, enabled: planTg.dataset.enabled !== '1' } }); scheduleRefresh(150); }
      catch (err) { toast(err.message, 'err'); }
      return;
    }
    const delCron = t.closest('[data-del-cron]');
    if (delCron) { try { await api('/api/schedules/' + encodeURIComponent(delCron.dataset.delCron), { method: 'DELETE' }); toast('已删除', 'ok'); scheduleRefresh(150); } catch (err) { toast(err.message, 'err'); } return; }
    const delTimer = t.closest('[data-del-timer]');
    if (delTimer) { try { await api('/api/timers/' + delTimer.dataset.delTimer, { method: 'DELETE' }); toast('已删除', 'ok'); scheduleRefresh(150); } catch (err) { toast(err.message, 'err'); } return; }
    const delAcc = t.closest('[data-del-account]');
    if (delAcc) {
      const ok = await confirmDialog('删除账号', '删除后需重新添加并验证码激活，确定继续？', '删除', true);
      if (ok) { try { await api('/api/accounts/' + encodeURIComponent(delAcc.dataset.delAccount), { method: 'DELETE' }); toast('已删除', 'ok'); scheduleRefresh(150); } catch (err) { toast(err.message, 'err'); } }
      return;
    }

    if (t.id === 'run-all-btn') { runAllBatch(t); return; }
    const am = t.closest('[data-actmode]');
    if (am) { STATE.activateMode = am.dataset.actmode; renderMe(); return; }
    if (t.id === 'sync-pick-btn') { const f = $('#sync-file'); if (f) f.click(); return; }
    if (t.id === 'sync-submit-btn') {
      const accId = $('#sms-account') ? $('#sms-account').value : '';
      const txt = $('#sync-text') ? $('#sync-text').value.trim() : '';
      const file = STATE.syncFile;
      if (!file && !txt) { toast('请先选择日志/抓包文件，或粘贴内容', 'err'); return; }
      if (file && file.size > 45 * 1024 * 1024) { toast('文件超过 45MB，请只导出包含移动 App 的抓包或今天的日志文件', 'err'); return; }
      t.disabled = true;
      const stEl = $('#sync-status');
      if (stEl) stEl.innerHTML = '正在保存设备档案并解析票据（纯换票，不会触发登录，约需 10-40 秒）…';
      try {
        const body = { account_id: accId };
        if (file) {
          const buf = await file.arrayBuffer();
          let bin = '';
          const bytes = new Uint8Array(buf);
          const chunk = 0x8000;
          for (let i = 0; i < bytes.length; i += chunk) bin += String.fromCharCode.apply(null, bytes.subarray(i, i + chunk));
          body.content_b64 = btoa(bin);
          body.filename = file.name;
        }
        if (txt) body.content = txt;
        const res = await api('/api/account/session/import', { method: 'POST', body });
        STATE.syncFile = null;
        STATE.smsOpen = null;
        toast(res.device_only
          ? '设备档案已保存！以后只需手机号 + 验证码登录即可解锁全部活动'
          : '同步成功！设备档案已保存，后续验证码登录即可复用，无需再抓包', 'ok');
        scheduleRefresh(200);
      } catch (err) {
        if (stEl) stEl.innerHTML = '<span class="risk-note">' + esc(err.message) + '</span>';
        toast(err.message, 'err');
        t.disabled = false;
      }
      return;
    }
    if (t.id === 'qa-send') {
      const phone = ($('#qa-phone') ? $('#qa-phone').value : '').trim();
      if (!/^1[3-9]\d{9}$/.test(phone)) { STATE.qaError = '请先输入正确的 11 位手机号'; updateQaStatus(); toast(STATE.qaError, 'err'); return; }
      t.disabled = true;
      try {
        const res = await api('/api/account/quick-add/sms', { method: 'POST', body: { phone } });
        STATE.qaError = ''; STATE.qaSentPhone = res.phone || phone;
        startQaCountdown(res.cooldown || 60);
        const code = $('#qa-code'); if (code) code.focus();
      } catch (err) { STATE.qaError = err.message; updateQaStatus(); toast(err.message, 'err'); }
      return;
    }
    if (t.id === 'sms-send') {
      const acc = currentSmsAccount(); if (!acc) { toast('请点右上角「+ 添加账号」，输手机号收验证码即可', 'err'); return; }
      t.disabled = true;
      try {
        const res = await api('/api/account/sms/send', { method: 'POST', body: { account_id: acc.id, channel: STATE.smsChannel || 'isolated' } });
        STATE.smsError = ''; STATE.smsSentPhone = res.phone || acc.phone; STATE.smsLastSend = Date.now();
        startSmsCountdown(60);
        const code = $('#sms-code'); if (code) code.focus();
      } catch (err) { STATE.smsError = err.message; updateSmsStatus(); toast(err.message, 'err'); t.disabled = false; }
      return;
    }
    if (t.id === 'sms-login-btn') {
      const acc = currentSmsAccount(); if (!acc) { toast('请先添加账号', 'err'); return; }
      const code = $('#sms-code').value.trim();
      if (!/^\d{6}$/.test(code)) { toast('请输入 6 位短信验证码', 'err'); return; }
      t.disabled = true;
      try {
        const res = await api('/api/account/sms/login', { method: 'POST', body: { account_id: acc.id, code, channel: STATE.smsChannel || 'isolated' } });
        $('#sms-code').value = '';
        STATE.smsOpen = null;
        STATE.smsError = '';
        toast(res.need_sms ? '登录成功，请稍后点「立即续期」' : '登录成功！全部活动任务已解锁，自动续期与智能调度已启动', 'ok');
        scheduleRefresh(150);
      } catch (err) { STATE.smsError = err.message; updateSmsStatus(); toast(err.message, 'err'); } finally { t.disabled = false; }
      return;
    }
    if (t.id === 'channel-add-btn') { addSelectedChannel(false); return; }
    if (t.id === 'channel-add-test') { addSelectedChannel(true); return; }
    if (t.id === 'browser-notify-btn') { requestBrowserNotify(); return; }
    if (t.id === 'notify-test-all') { await testChannel(''); return; }
    if (t.id === 'cron-add') {
      const taskId = $('#cron-task').value, expr = $('#cron-expr').value.trim();
      if (!taskId) { toast('请选择任务', 'err'); return; }
      if (expr.split(/\s+/).length !== 5) { toast('cron 需要 5 段：分 时 日 月 周', 'err'); return; }
      try { await api('/api/schedules', { method: 'POST', body: { task_id: taskId, cron: expr, enabled: true } }); toast('定时已添加', 'ok'); scheduleRefresh(200); }
      catch (err) { toast(err.message, 'err'); }
      return;
    }
    if (t.id === 'sk-add') {
      const taskId = $('#sk-task').value, at = $('#sk-at').value;
      if (!taskId) { toast('没有可用任务', 'err'); return; }
      if (!at) { toast('请选择触发时刻', 'err'); return; }
      try { await api('/api/timers', { method: 'POST', body: { task_id: taskId, fire_at: at.length === 16 ? at + ':00' : at, accounts: [] } }); toast('已加入对时队列', 'ok'); scheduleRefresh(200); }
      catch (err) { toast(err.message, 'err'); }
      return;
    }
  });
}

/* ==================== 登录 / 主题 / 启动 ==================== */
function applyTheme(theme) {
  document.documentElement.dataset.theme = theme;
  const btn = $('#theme-btn');
  if (btn) btn.querySelector('[data-ic]').innerHTML = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">' + (theme === 'dark' ? ICON_SVGS.sun : ICON_SVGS.moon) + '</svg>';
}
function showLogin(hint) {
  STATE.needLogin = true;
  const screen = $('#login-screen');
  if (screen.hidden) {
    screen.hidden = false;
    $('#app').hidden = true;
    $('#login-error').hidden = true;
    const u = $('#login-user');
    if (!u.value) u.value = localStorage.getItem(LS.user) || '';
    $('#login-remember').checked = localStorage.getItem(LS.remember) !== '0';
    if (!u.value) u.focus(); else $('#login-password').focus();
  }
  if (hint) { $('#login-error').textContent = hint; $('#login-error').hidden = false; }
}
function hideLogin() { STATE.needLogin = false; $('#login-screen').hidden = true; $('#login-password').value = ''; $('#login-error').hidden = true; }
function enterApp() { $('#app').hidden = false; }
async function submitLogin(event) {
  event.preventDefault();
  const errBox = $('#login-error'), btn = $('#login-submit');
  errBox.hidden = true; btn.disabled = true;
  STATE.loggingIn = true;
  try {
    const res = await fetch('/api/login', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ user: $('#login-user').value.trim(), password: $('#login-password').value, remember: $('#login-remember').checked }),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.error || '登录失败 HTTP ' + res.status);
    const uname = data.user || $('#login-user').value.trim();
    localStorage.setItem(LS.user, uname);
    localStorage.setItem(LS.remember, $('#login-remember').checked ? '1' : '0');
    STATE.userName = uname;
    hideLogin(); enterApp();
    STATE.meTab = data.role === 'admin' ? (localStorage.getItem(LS.adminTab) || 'users') : 'account';
    await refreshAll();
    routeFromHash();
    connectEvents();
    if (data.user) toast('欢迎回来，' + data.user, 'ok');
  } catch (err) { errBox.textContent = err.message; errBox.hidden = false; }
  finally { STATE.loggingIn = false; btn.disabled = false; }
}
function openPwdModal() {
  $('#pwd-form').reset();
  $('#pwd-error').hidden = true;
  $('#pwd-old').focus();
  $('#pwd-mask').hidden = false;
}
function closePwdModal() { $('#pwd-mask').hidden = true; }
async function submitPassword(event) {
  event.preventDefault();
  const f = event.target;
  const oldPwd = f.old_password.value, newPwd = f.new_password.value, confirmPwd = f.confirm_password.value;
  const errBox = $('#pwd-error');
  errBox.hidden = true;
  if (newPwd.length < 6) { errBox.textContent = '新密码不能少于 6 位'; errBox.hidden = false; return; }
  if (newPwd !== confirmPwd) { errBox.textContent = '两次输入的新密码不一致'; errBox.hidden = false; return; }
  if (oldPwd === newPwd) { errBox.textContent = '新密码不能与旧密码相同'; errBox.hidden = false; return; }
  const btn = f.querySelector('button[type=submit]');
  if (btn) btn.disabled = true;
  try {
    await api('/api/password', { method: 'POST', body: { old_password: oldPwd, new_password: newPwd } });
    closePwdModal();
    toast('密码已修改，其他设备的登录已失效', 'ok');
  } catch (err) { errBox.textContent = err.message; errBox.hidden = false; }
  finally { if (btn) btn.disabled = false; }
}
function openUserPwdModal(user) {
  STATE.upwdTarget = user;
  $('#upwd-title').textContent = '重置「' + user + '」的密码';
  $('#upwd-form').reset();
  $('#upwd-error').hidden = true;
  $('#upwd-new').focus();
  $('#upwd-mask').hidden = false;
}
function closeUserPwdModal() { $('#upwd-mask').hidden = true; STATE.upwdTarget = ''; }
async function submitUserPassword(event) {
  event.preventDefault();
  const f = event.target;
  const p1 = f['upwd-new'].value, p2 = f['upwd-confirm'].value;
  const errBox = $('#upwd-error');
  errBox.hidden = true;
  if (p1.length < 6) { errBox.textContent = '新密码不能少于 6 位'; errBox.hidden = false; return; }
  if (p1 !== p2) { errBox.textContent = '两次输入的新密码不一致'; errBox.hidden = false; return; }
  const btn = f.querySelector('button[type=submit]');
  if (btn) btn.disabled = true;
  try {
    await api('/api/users/' + encodeURIComponent(STATE.upwdTarget), { method: 'PUT', body: { password: p1 } });
    closeUserPwdModal();
    toast('密码已更新，该用户旧会话已失效', 'ok');
  } catch (err) { errBox.textContent = err.message; errBox.hidden = false; }
  finally { if (btn) btn.disabled = false; }
}
async function doLogout() {
  try { await fetch('/api/logout', { method: 'POST' }); } catch (e) {}
  localStorage.removeItem(LS.user);
  STATE.userName = ''; STATE.userMenuOpen = false;
  $('#user-dropdown').hidden = true;
  closePwdModal(); closeUserPwdModal();
  if (STATE.es) { STATE.es.close(); STATE.es = null; }
  STATE.loaded = false; STATE.activeRunId = 0; STATE.view = 'home';
  history.replaceState(null, '', '#/home');
  closeDrawer();
  showLogin();
}

async function boot() {
  hydrateIcons();
  STATE.token = localStorage.getItem(LS.token) || '';
  applyTheme(localStorage.getItem(LS.theme) || (window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light'));
  STATE.booting = true;
  bindEvents();
  applyRoleChrome();
  routeFromHash();
  try {
    await refreshAll();
    hideLogin(); enterApp(); connectEvents();
  } catch (err) {
    showLogin();
    if (err.message !== '请先登录') toast(err.message, 'err');
  } finally {
    STATE.booting = false;
  }
  // 防冻结心跳：手机上 SSE 可能静默断线（注释 ping 浏览器收不到事件），
  // 页面可见时每 20s 强制拉一次状态，保证界面永远会更新。
  setInterval(() => {
    if (!STATE.needLogin && STATE.loaded && !document.hidden) refreshAll().catch(() => {});
  }, 20000);
  // 回到前台：SSE 链路多半已死，强制重连并立即刷新。
  document.addEventListener('visibilitychange', () => {
    if (document.hidden || STATE.needLogin || !STATE.loaded) return;
    if (STATE.es) { STATE.es.close(); STATE.es = null; }
    connectEvents();
    refreshAll().catch(() => {});
  });
}
boot();
