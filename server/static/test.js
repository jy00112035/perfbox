/* PerfBox test platform UI -- vanilla JS, no third-party code.
   Links that still carry ?token= keep working during the compatibility window;
   everyone else signs in on /login.html and the server holds the session in an
   HttpOnly cookie (no token ever reaches JavaScript). */
(() => {
  'use strict';

  const SESSION_KEY = 'perfbox_session';
  const LEGACY_TOKEN = new URLSearchParams(location.search).get('token') || '';
  const TOKEN = LEGACY_TOKEN;
  let SESSION = null;
  try { SESSION = JSON.parse(sessionStorage.getItem(SESSION_KEY) || 'null'); }
  catch (err) { SESSION = null; }

  function cookieValue(name) {
    const m = document.cookie.match(new RegExp('(?:^|;\\s*)' + name + '=([^;]+)'));
    return m ? decodeURIComponent(m[1]) : '';
  }

  if (!LEGACY_TOKEN && !cookieValue('perfbox_csrf')) {
    location.replace('/login.html?next=' +
      encodeURIComponent(location.pathname + location.search + location.hash));
    return;
  }
  const $ = (id) => document.getElementById(id);
  const TYPE_TEXT = { func: '功能', perf: '性能', other: '其他', all: '全部' };
  const SEP = '\u0001';
  const state = {
    persons: [], stations: [], devices: [], cases: [], results: [],
    projects: [], versions: [], projectId: 0, versionId: 0, editingId: null,
    projectsAll: [], scopeProjectId: 0,
    versionDiff: null, importDigest: "",
    conn: null, connOpen: "",
    home: null, homeFilter: "", homeStation: null, wsFilter: "",
    wsAction: null, wsSid: 0,
    onlineDevices: [], rebind: null, rename: null,
    historyResults: [], logCaseId: 0,
    resultPage: 1, resultPageSize: 50, resultTotal: 0,
    resultFilters: { station: '', video: '', log: '' },
    packaging: new Set(), packages: {},
    bugPackaging: new Set(),
    me: null, role: (SESSION && SESSION.role) || 'tester',
    permissions: (SESSION && SESSION.permissions) || null,
    bugs: [], bugPage: 1, bugTotal: 0, bugFilters: {}, bugFocus: null,
    bugNewRunId: '', bugRegression: {},
    bugStage: '', bugView: 'list', bugSelected: new Set(),
    bugStages: {}, bugCustomers: [], bugBatches: [],
    batchPage: 1, batchTotal: 0, batchId: 0, batchSelected: [],
    reviewQueue: [], reviewIndex: 0, reviewBug: null,
    reasonAction: null, regView: 'list', regBoardSelected: new Set(),
    regressions: [], regPage: 1, regTotal: 0,
    accounts: [], accountRoles: [],
    stats: null,
    statsTab: 'summary',
    errBoard: null, errRows: [], errTotal: 0, errPage: 1, errPageSize: 50,
    errView: 'fingerprint', errOpen: '', errDetail: null, errDetailFor: '',
    errSig: '', errLoaded: false, errPendingPkg: '', errPendingStation: '',
    errDevice: '',
    dataWindow: null,
    reportOptions: null, reportItems: [], reportLoading: false,
    reportProjects: [], reportVersions: [],
    assign: {
      projectId: 0, versionId: 0, nodes: new Set(), type: '', scope: 'unassigned',
      page: 1, pageSize: 50, total: 0, rows: [], ids: [],
      picked: new Set(), tree: [], types: [], loading: false,
      records: [], total: 0,
    },
  };

  const esc = (value) => String(value == null ? '' : value)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;').replace(/'/g, '&#39;');

  let toastTimer = 0;
  function toast(message, isError) {
    const box = $('toast');
    box.textContent = message;
    box.className = 'toast show' + (isError ? ' error' : '');
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { box.className = 'toast'; }, 2600);
  }

  function authHeaders(extra) {
    const headers = Object.assign({ 'Content-Type': 'application/json' }, extra || {});
    const csrf = cookieValue('perfbox_csrf');
    if (csrf) headers['X-CSRF-Token'] = csrf;
    return headers;
  }

  async function logout() {
    sessionStorage.removeItem(SESSION_KEY);
    try {
      await fetch('/api/auth/logout', { method: 'POST', headers: authHeaders(),
                                        credentials: 'same-origin' });
    } catch (err) { /* already signed out locally */ }
    location.replace('/login.html?next=' + encodeURIComponent(location.pathname));
  }

  async function api(path, options) {
    let url = path;
    if (LEGACY_TOKEN) {
      url += (path.includes('?') ? '&' : '?') +
        'token=' + encodeURIComponent(LEGACY_TOKEN);
    }
    const opts = Object.assign({}, options || {});
    opts.headers = authHeaders(opts.headers);
    opts.credentials = 'same-origin';
    const resp = await fetch(url, opts);
    let data = {};
    try { data = await resp.json(); } catch (err) { data = {}; }
    if (resp.status === 401 && !LEGACY_TOKEN) {
      sessionStorage.removeItem(SESSION_KEY);
      location.replace('/login.html?next=' +
        encodeURIComponent(location.pathname + location.search));
      throw new Error('登录已过期，请重新登录');
    }
    if (resp.status === 403 && data.error === 'password_change_required') {
      location.replace('/login.html?next=' +
        encodeURIComponent(location.pathname + location.search));
      throw new Error('请先修改初始密码');
    }
    if (!resp.ok) {
      const err = new Error(data.message || data.error || ('HTTP ' + resp.status));
      err.code = data.error;
      throw err;
    }
    return data;
  }

  const fmtTime = (ts) => {
    if (!ts) return '—';
    const d = new Date(ts * 1000);
    const p = (n) => String(n).padStart(2, '0');
    return (d.getMonth() + 1) + '-' + p(d.getDate()) + ' ' + p(d.getHours()) + ':' + p(d.getMinutes());
  };
  const fmtDay = (ts) => {
    if (!ts) return '—';
    const d = new Date(ts * 1000);
    return d.getFullYear() + '-' + String(d.getMonth() + 1).padStart(2, '0') + '-' +
      String(d.getDate()).padStart(2, '0');
  };
  const fmtSize = (bytes) => {
    if (!bytes) return '0 MB';
    return (bytes / 1048576).toFixed(1) + ' MB';
  };
  const STATUS_TEXT = {
    pass: '通过', fail: '失败', skip: '跳过', blocked: '阻塞', duplicate: '重复',
    running: '执行中', error: '异常',
  };
  const BLOCK_TEXT = {
    env_not_ready: '环境未就绪', device_issue: '设备问题',
    prerequisite_failed: '前置用例未通过', data_missing: '测试数据缺失',
    version_issue: '版本问题', requirement_unclear: '需求不明确', other: '其他',
  };
  const BUG_STATE_TEXT = {
    pending: '待确认', confirmed: '已确认', fixing: '修复中',
    verifying: '待验证', closed: '已关闭', rejected: '已拒绝',
  };
  const BUG_STAGE_TEXT = {
    pending_review: '待审核', review_rejected: '审核驳回', to_send: '待送客户',
    sent: '客户修复中', customer_rejected: '客户拒绝/不修', to_regress: '待回归',
    regressing: '回归中', regress_failed: '回归不通过', closed: '已关闭',
    cancelled: '已作废',
  };
  const BUG_STAGE_ORDER = ['pending_review', 'review_rejected', 'to_send', 'sent',
    'customer_rejected', 'to_regress', 'regressing', 'regress_failed', 'closed',
    'cancelled'];
  const STAGE_OVERDUE_SECONDS = {
    pending_review: 24 * 3600, to_send: 24 * 3600, sent: 7 * 86400,
    to_regress: 48 * 3600,
  };
  const REVIEW_REASON_TEXT = {
    duplicate: '重复缺陷', not_reproducible: '无法复现', info_missing: '信息不足',
    not_a_bug: '非缺陷', out_of_scope: '不属于本版本', other: '其他',
  };
  const LINK_STATE_TEXT = {
    pending: '待送出', sent: '修复中', fixed: '已修复', rejected: '拒绝/不修',
    superseded: '已替代',
  };
  const BATCH_STATE_TEXT = {
    draft: '草稿', sent: '已送出', partial: '部分回填', done: '已完成',
    cancelled: '已作废',
  };
  const SEVERITY_TEXT = {
    blocker: '致命', critical: '严重', major: '一般', minor: '轻微', trivial: '提示',
  };
  const PROBABILITY_TEXT = {
    always: '必现', high: '高概率', occasional: '偶现', rare: '极低',
    once: '仅遇到一次', '': '未标注',
  };
  // 手工新建缺陷时预填的问题描述模板（可自由编辑）。
  const BUG_TEMPLATE = [
    '【预置条件】', '', '【问题描述】', '', '【测试步骤】', '1、', '2、', '3、',
    '', '【预期结果】', '', '【测试结果】', '',
  ].join('\n');
  const ASSIGN_TEXT = ['待执行', '已执行', '已取消'];
  const DIFF_TEXT = { add: '新增', modify: '已改', drop: '剔除' };
  const IMPORT_TEXT = { create: '新增', update: '修改', skip: '跳过',
    unchanged: '无变化', error: '错误' };

  const moduleText = (c) => [c.module_l1, c.module_l2, c.module_l3]
    .filter((v) => v && v !== '未分类').join(' / ') || '未分类';
  const typeText = (c) => TYPE_TEXT[c.case_type] || '其他';

  // ---- bootstrap ----------------------------------------------------------
  async function loadBootstrap() {
    const data = await api('/api/test/bootstrap');
    state.persons = data.persons || [];
    state.stations = data.stations || [];
    state.devices = data.devices || [];
    state.onlineDevices = data.online_devices || [];
    state.projects = data.projects || [];
    state.versions = data.versions || [];
    if (data.data_window) applyDataWindow(data.data_window);
    fillScopeSelects();
    const online = state.stations.filter((s) => s.agent_online).length;
    $('pill-text').textContent = online + ' / ' + state.stations.length + ' 工位在线';
    $('pill-live').className = 'pill ' + (online ? 'ok' : 'neutral');
    renderPersons();
    renderStations();
    fillPersonSelects();
    fillDeviceSelect();
    fillAssignScope();
  }

  // ---- storage warning ----------------------------------------------------
  // 清理口径由服务端按启动参数返回（--artifact-days / --artifact-gb 等），
  // 越过预警线仍然只是提示导出，不会因为这条提示删文件。
  const fmtCap = (bytes) => {
    const b = bytes || 0;
    return b < 1073741824 ? (b / 1048576).toFixed(1) + ' MB'
      : (b / 1073741824).toFixed(1) + ' GB';
  };

  async function loadStorage() {
    try {
      renderStorage(await api('/api/test/storage'));
    } catch (err) {
      // 预警只是提示，拉取失败不能打断主流程
    }
  }

  function renderStorage(data) {
    const box = $('storage-alert');
    const items = data.items || [];
    const hit = items.filter((i) => i.warn);
    if (!data.warn || !hit.length) { box.hidden = true; return; }
    const disk = items.find((i) => i.key === 'disk_free') || {};
    $('storage-title').textContent = disk.warn
      ? '磁盘剩余空间不足，请导出后手动清理' : '存储占用接近预警线';
    const lines = hit.map((i) => i.key === 'disk_free'
      ? i.label + '：剩 ' + fmtCap(i.bytes) + '（预警线 ' + fmtCap(i.warn_bytes) + '）'
      : i.label + '：已占用 ' + fmtCap(i.bytes) + '（预警线 ' + fmtCap(i.warn_bytes) + '）· ' + i.action);
    lines.push(data.hint || '存储占用接近预警线，请先下载/导出，再在本机手动删除旧文件。');
    $('storage-body').innerHTML = lines
      .map((t) => '<div class="sa-line">' + esc(t) + '</div>').join('');
    box.hidden = false;
  }

  // ---- 存储与保留（二期：策略可编辑 / 清理回收站 / 导出 / 审计） -----------
  const STORAGE_LEVEL_TEXT = { notice: '70% 提醒', warn: '85% 预警', danger: '95% 严重' };
  const STORAGE_ACTION_TEXT = { policy: '修改策略', manual_purge: '手动清理',
    recycle_restore: '回收站恢复', export: '导出', evidence: '证据标记' };
  let storageData = null;
  let storagePurgeToken = '';

  async function loadStoragePage() {
    try {
      const data = await api('/api/test/storage');
      storageData = data;
      renderStorage(data);
      renderStoragePage(data);
      fillStorageScopes();
      loadStorageCleanup().catch(() => {});
    } catch (err) {
      toast('加载存储信息失败：' + err.message, true);
    }
  }

  function policyValue(row) {
    if (typeof row.value === 'string') return row.value;
    const value = Number(row.value) || 0;
    if (row.unit === '天') return value + ' 天';
    if (row.unit === 'GB') return value + ' GB';
    if (row.unit === '条') return value + ' 条';
    if (row.unit === '次') return value + ' 次';
    return String(value);
  }

  function policyWarnHtml(warnings) {
    return (warnings || []).map((w) => '<div>⚠ ' + esc(w.text) + '</div>').join('');
  }

  function renderStoragePage(data) {
    const policy = data.policy || {};
    const items = policy.items || [];
    $('storage-policy-rows').innerHTML = items.map((row) => {
      const fixed = row.editable === false;
      return '<tr><td>' + esc(row.label) + (fixed ? ' <span class="dim">固定</span>' : '') +
        '</td><td><b>' + esc(policyValue(row)) + '</b></td>' +
        '<td>' + esc(row.source || '默认值') + '</td>' +
        '<td class="mono">' + (fixed ? '—' : fmtTime(row.updated_at)) + '</td></tr>';
    }).join('') || '<tr><td colspan="4" class="dim">暂无策略</td></tr>';
    $('storage-policy-warn').innerHTML = policyWarnHtml(policy.warnings);
    $('storage-fixed-rules').innerHTML = items.filter((r) => r.editable === false)
      .map((r) => '<span>' + esc(r.label) + '：<b>' + esc(policyValue(r)) + '</b></span>')
      .join('');
    const edit = $('storage-policy-edit');
    if (edit) edit.hidden = state.role !== 'admin';
    const admin = state.role === 'admin';
    ['storage-purge-preview', 'storage-purge-run',
     'storage-export-create'].forEach((id) => {
      const el = $(id);
      if (el) el.disabled = !admin;
    });

    const cards = data.cards || [];
    $('storage-cards').innerHTML = cards.map((c) => {
      const cap = c.cap_bytes
        ? '上限 ' + fmtCap(c.cap_bytes) + ' · 已用 ' +
          ((c.bytes || 0) * 100 / c.cap_bytes).toFixed(1) + '%'
        : '无容量上限';
      return '<div class="kpi storage-card ' + esc(c.level || '') + '">' +
        '<div class="kpi-head"><span class="k-label">' + esc(c.label) + '</span>' +
        (c.level ? '<span class="kpi-badge">' +
          esc(STORAGE_LEVEL_TEXT[c.level] || '') + '</span>' : '') + '</div>' +
        '<strong>' + (c.estimated ? '约 ' : '') + fmtCap(c.bytes) + '</strong>' +
        '<small>' + esc(cap) + '</small>' +
        '<span class="kpi-detail">' + esc(c.detail || '') + '</span>' +
        '<span class="kpi-path" title="' + esc(c.path || '') + '">' +
          esc(c.path || '') + '</span>' +
        '</div>';
    }).join('') || '<p class="hint">暂无数据</p>';

    const th = data.thresholds || {};
    const levels = (th.levels || [70, 85, 95]).join('% / ') + '%';
    $('storage-thresholds').innerHTML =
      '<span>容量占用：<b>' + esc(levels) + '</b>（提醒 / 预警 / 严重，' +
        '只对设了容量上限的日志与录像生效）</span>' +
      '<span>磁盘剩余：<b>' + esc(String(th.disk_free_notice_gb || 20)) +
        ' GB</b> 提醒，<b>' + esc(String(th.disk_free_danger_gb || 10)) +
        ' GB</b> 预警</span>' +
      '<span>当前磁盘剩余：<b>' + fmtCap(data.disk_free) + '</b></span>';
    const emergency = data.emergency || {};
    const reasons = { disk_used_95: '容量已到 95%', disk_free_10gb: '磁盘剩余不足 10GB' };
    $('storage-emergency-text').innerHTML = emergency.active
      ? '<span style="color:#b91c1c">已触发（' +
        esc((emergency.reasons || []).map((r) => reasons[r] || r).join('、')) +
        '）：已暂停新录像，日志和打点继续，不会删除未过期证据</span>'
      : '正常：容量未到 95% 且磁盘剩余充足';
    const last = data.last_cleanup || {};
    $('storage-last-cleanup').textContent = last.at
      ? '上次清理 ' + fmtTime(last.at) + '：打点 ' + (last.points_removed || 0) +
        ' 行、录像 ' + (last.videos_removed || 0) + ' 组、日志 ' +
        (last.logs_removed || 0) + ' 组、回收站 ' + (last.recycle_removed || 0) +
        ' 个，释放 ' + fmtCap(last.freed_bytes || 0) +
        (last.budget_hit ? '（达到单轮 5GB 上限，下一轮继续）' : '')
      : '还没有执行过清理。';

    $('storage-hint').textContent = data.hint || '';
    $('storage-meta').textContent = '数据刷新于 ' +
      new Date().toLocaleTimeString('zh-CN', { hour12: false });
    $('storage-policy-source').textContent =
      '当前生效值来源：界面配置 / 启动参数；修改后 5 分钟内热生效';
  }

  function fillStorageScopes() {
    if (!storageData) return;
    const projects = state.projects || [];
    for (const [pid, vid] of [['storage-purge-project', 'storage-purge-version'],
                              ['storage-export-project', 'storage-export-version']]) {
      const projectSel = $(pid);
      const versionSel = $(vid);
      if (!projectSel || !versionSel) continue;
      const keepP = projectSel.value;
      projectSel.innerHTML = '<option value="">全部项目</option>' + projects.map((p) =>
        '<option value="' + p.id + '">' + esc(p.name) + '</option>').join('');
      if (keepP && projects.some((p) => String(p.id) === keepP)) projectSel.value = keepP;
      refillStorageVersions(projectSel, versionSel);
    }
  }

  function refillStorageVersions(projectSel, versionSel) {
    const pid = Number(projectSel.value) || 0;
    const keep = versionSel.value;
    const list = (state.versions || []).filter((v) => !pid || v.project_id === pid);
    versionSel.innerHTML = '<option value="">全部版本</option>' + list.map((v) =>
      '<option value="' + v.id + '">' + esc(v.name) +
      (v.kind === 'baseline' ? '（基线）' : '') + '</option>').join('');
    if (keep && list.some((v) => String(v.id) === keep)) versionSel.value = keep;
  }

  function storageCriteria(projectSel, versionSel) {
    return {
      project_id: $(projectSel).value || '',
      version_id: $(versionSel).value || '',
      before: $('storage-purge-before').value || '',
      kind: $('storage-purge-kind').value || 'all',
    };
  }

  function criteriaQuery(criteria) {
    const q = new URLSearchParams();
    Object.keys(criteria).forEach((k) => {
      if (criteria[k] !== '') q.set(k, criteria[k]);
    });
    return q.toString();
  }

  function switchStorageTab(name) {
    document.querySelectorAll('[data-storage-tab]').forEach((tab) => {
      tab.classList.toggle('active', tab.dataset.storageTab === name);
    });
    document.querySelectorAll('[data-storage-panel]').forEach((panel) => {
      panel.hidden = panel.dataset.storagePanel !== name;
    });
    if (name === 'cleanup') loadStorageCleanup().catch(() => {});
  }

  function loadStorageCleanup() {
    return Promise.all([loadStorageRecycle(), loadStorageExports(), loadStorageAudit()]);
  }

  async function loadStorageRecycle() {
    const data = await api('/api/test/storage/recycle');
    const rows = data.batches || [];
    const isAdmin = state.role === 'admin';
    $('storage-recycle-rows').innerHTML = rows.length ? rows.map((b) =>
      '<tr><td class="mono">' + esc(b.batch) + '</td>' +
      '<td>' + (b.files || 0) + ' 个 / ' + (b.run_ids || []).length + ' 组</td>' +
      '<td>' + fmtCap(b.bytes) + '</td>' +
      '<td class="mono">' + fmtTime(b.deleted_at) + '</td>' +
      '<td class="mono">' + fmtTime(b.expires_at) + '</td>' +
      '<td>' + esc(b.actor_name || '—') + '</td>' +
      '<td><button class="op-link" data-restore="' + esc(b.batch) + '"' +
      (isAdmin ? '' : ' disabled') + '>恢复整组</button></td></tr>').join('')
      : '<tr><td colspan="7" class="dim">回收站是空的</td></tr>';
  }

  async function loadStorageExports() {
    const data = await api('/api/test/storage/exports');
    const jobs = data.jobs || [];
    const statusText = { building: '打包中', ready: '可下载', failed: '失败' };
    $('storage-export-rows').innerHTML = jobs.length ? jobs.map((j) =>
      '<tr><td class="mono">' + esc(j.id) + '</td>' +
      '<td>' + esc(statusText[j.status] || j.status) + '</td>' +
      '<td class="mono">项目 ' + (j.project_id || '全部') + ' · 版本 ' +
      (j.version_id || '全部') + '</td>' +
      '<td>' + fmtCap(j.bytes) + '</td><td>' + (j.files || 0) + '</td>' +
      '<td class="mono">' + fmtTime(j.created_at) + '</td>' +
      '<td class="mono">' + fmtTime(j.expires_at) + '</td>' +
      '<td>' + (j.status === 'ready'
        ? '<a class="op-link" href="/api/test/storage/exports/' + encodeURIComponent(j.id) +
          '/download">下载</a>'
        : (j.error ? '<span class="dim" title="' + esc(j.error) + '">' +
          esc(j.error.slice(0, 24)) + '</span>' : '—')) + '</td></tr>').join('')
      : '<tr><td colspan="8" class="dim">还没有导出任务</td></tr>';
  }

  async function loadStorageAudit() {
    const data = await api('/api/test/storage/audit?limit=100');
    const rows = data.items || [];
    $('storage-audit-rows').innerHTML = rows.length ? rows.map((a) =>
      '<tr><td class="mono">' + fmtTime(a.at) + '</td>' +
      '<td>' + esc(a.actor_name || '—') + '</td>' +
      '<td>' + esc(STORAGE_ACTION_TEXT[a.action] || a.action) + '</td>' +
      '<td class="mono">' + esc(a.target || '—') + '</td>' +
      '<td>' + esc(a.detail || '') + '</td></tr>').join('')
      : '<tr><td colspan="5" class="dim">还没有操作记录</td></tr>';
  }

  function openPolicyModal() {
    if (!storageData) return;
    const items = ((storageData.policy || {}).items || [])
      .filter((r) => r.editable !== false);
    $('storage-policy-form').innerHTML = items.map((r) =>
      '<label>' + esc(r.label) + '（' + esc(r.unit) + '）' +
      '<input type="number" min="0" step="' + (r.unit === 'GB' ? '0.5' : '1') +
      '" id="storage-policy-input-' + esc(r.key) + '" value="' + Number(r.value) + '"></label>'
    ).join('');
    $('storage-policy-modal-warn').innerHTML = policyWarnHtml((storageData.policy || {}).warnings);
    $('storage-policy-preview').textContent = '改完点「预览影响」，确认会删多少再保存。';
    $('storage-policy-modal').hidden = false;
  }

  function policyFormValues() {
    const values = {};
    ((storageData.policy || {}).items || []).filter((r) => r.editable !== false)
      .forEach((r) => {
        const input = $('storage-policy-input-' + r.key);
        if (input && input.value !== '') values[r.key] = Number(input.value);
      });
    return values;
  }

  async function previewPolicy() {
    const values = policyFormValues();
    const q = new URLSearchParams();
    Object.keys(values).forEach((k) => q.set(k, String(values[k])));
    const data = await api('/api/test/storage/policy/preview?' + q.toString());
    $('storage-policy-preview').innerHTML =
      '按这组值：性能打点将清 <b>' + (data.points_rows || 0) + '</b> 行；' +
      '录像 <b>' + (data.video_groups || 0) + '</b> 组 / ' + fmtCap(data.video_bytes) + '；' +
      '日志 <b>' + (data.log_groups || 0) + '</b> 组 / ' + fmtCap(data.log_bytes) + '。' +
      '（只统计已结单、未打证据标记的数据）';
    $('storage-policy-modal-warn').innerHTML = policyWarnHtml(data.warnings);
  }

  async function savePolicy() {
    const values = policyFormValues();
    const data = await api('/api/test/storage/policy', {
      method: 'PUT', body: JSON.stringify(values),
    });
    $('storage-policy-modal-warn').innerHTML = policyWarnHtml(data.warnings);
    toast((data.warnings || []).length ? '已保存，但有低于 7 天的红字警告' : '策略已保存，5 分钟内热生效');
    $('storage-policy-modal').hidden = true;
    await loadStoragePage();
  }

  async function previewManualPurge() {
    const criteria = storageCriteria('storage-purge-project', 'storage-purge-version');
    const data = await api('/api/test/storage/purge/preview?' + criteriaQuery(criteria));
    storagePurgeToken = data.token || '';
    const list = (data.items || []).map((item) =>
      '<tr><td class="mono">' + esc(item.run_id) + '</td><td>' +
      esc(item.case_title || '—') + '</td><td>' + fmtCap(item.bytes) + '</td><td>' +
      (item.files || []).length + ' 个文件</td></tr>').join('');
    $('storage-purge-result').innerHTML =
      '将把 <b>' + (data.groups || 0) + '</b> 组 / <b>' + (data.files || 0) +
      '</b> 个文件（<b>' + fmtCap(data.bytes) + '</b>）移入回收站，7 天内可恢复。' +
      (list ? '<div class="storage-purge-list"><table>' + list + '</table></div>' : '');
    $('storage-purge-confirm').hidden = !(data.groups > 0);
    $('storage-purge-word').value = '';
  }

  async function runManualPurge() {
    const word = ($('storage-purge-word').value || '').trim();
    if (word !== '清理') { toast('请输入「清理」两个字再确认', true); return; }
    const criteria = storageCriteria('storage-purge-project', 'storage-purge-version');
    criteria.token = storagePurgeToken;
    criteria.confirm = '清理';
    const data = await api('/api/test/storage/purge', {
      method: 'POST', body: JSON.stringify(criteria),
    });
    toast('已清理 ' + data.groups + ' 组（' + data.files + ' 个文件），可在回收站恢复');
    $('storage-purge-confirm').hidden = true;
    await loadStoragePage();
  }

  async function restoreRecycle(batch) {
    if (!confirm('恢复批次 ' + batch + ' 的全部文件？')) return;
    const data = await api('/api/test/storage/recycle/' + encodeURIComponent(batch) +
      '/restore', { method: 'POST', body: JSON.stringify({}) });
    toast('已恢复 ' + data.restored + ' 个文件' + (data.failed ? '，失败 ' + data.failed : ''));
    await loadStoragePage();
  }

  async function createExport() {
    const body = {
      project_id: $('storage-export-project').value || 0,
      version_id: $('storage-export-version').value || 0,
      date_from: $('storage-export-from').value || '',
      date_to: $('storage-export-to').value || '',
    };
    const data = await api('/api/test/storage/exports', {
      method: 'POST', body: JSON.stringify(body),
    });
    toast('导出任务已创建：' + data.job.id + '，打包完成后可下载');
    await loadStorageExports();
  }

  // ---- project / version scope --------------------------------------------
  function currentVersion() {
    return state.versions.find((v) => v.id === state.versionId) || null;
  }

  function isBaselineView() {
    const version = currentVersion();
    return !version || version.kind === 'baseline';
  }

  function fillScopeSelects() {
    const projectSelect = $('case-project');
    projectSelect.innerHTML = state.projects.map((p) =>
      '<option value="' + p.id + '">' + esc(p.name) + '</option>').join('') ||
      '<option value="">无项目</option>';
    if (!state.projects.some((p) => p.id === state.projectId)) {
      state.projectId = state.projects.length ? state.projects[0].id : 0;
    }
    projectSelect.value = String(state.projectId || '');

    const list = state.versions.filter((v) =>
      !state.projectId || v.project_id === state.projectId);
    if (!list.some((v) => v.id === state.versionId)) {
      const baseline = list.find((v) => v.kind === 'baseline') || list[0];
      state.versionId = baseline ? baseline.id : 0;
    }
    $('case-version').innerHTML = list.map((v) =>
      '<option value="' + v.id + '">' + esc(v.name) +
      (v.kind === 'baseline' ? '（基线）' : '') + '</option>').join('') ||
      '<option value="">无版本</option>';
    $('case-version').value = String(state.versionId || '');
    $('case-include-dropped').value = '';
    $('case-dropped-wrap').hidden = isBaselineView();
    const project = state.projects.find((p) => p.id === state.projectId);
    const version = currentVersion();
    const versionText = version
      ? (version.kind === 'baseline' ? '基线（标准用例）' : version.name) : '无版本';
    $('scope-now').innerHTML = '你现在在：<strong>' + esc(project ? project.name : '无项目') +
      ' · ' + esc(versionText) + '</strong>';
    if (state.projectId) tree.openProjects.add(state.projectId);
    renderScopeTree();
  }

  // ---- 项目 / 版本树 -------------------------------------------------------
  const UNGROUPED = '\u0000ungrouped';
  const tree = {
    openProjects: new Set(),
    openVersions: new Set(),
    openModules: new Set(), // "vid\u0001模块路径"
    cases: new Map(),   // 版本ID -> 用例数组（不存在表示加载中）
    sel: new Map(),     // 版本ID -> 已勾选的用例ID
    pull: null,         // { vid, items, sel }
  };

  function selSet(vid) {
    if (!tree.sel.has(vid)) tree.sel.set(vid, new Set());
    return tree.sel.get(vid);
  }

  function renderScopeTree() {
    const host = $('scope-tree');
    if (!host) return;
    if (!state.projects.length) {
      host.innerHTML = '<div class="tree-hint">还没有项目，点「管理项目与版本」新建</div>';
      $('tree-foot').textContent = '';
      return;
    }
    host.innerHTML = state.projects.map((p) => {
      const open = tree.openProjects.has(p.id);
      const versions = state.versions.filter((v) => v.project_id === p.id);
      const head = '<div class="tree-row-wrap">' +
        '<button class="tree-row tree-project-row" data-tree-project="' + p.id + '">' +
          '<span class="tree-caret' + (open ? ' open' : '') + '">▶</span>' +
          '<span class="tree-name">' + esc(p.name) + '</span>' +
          '<span class="tree-count">' + versions.length + '</span>' +
        '</button></div>';
      const body = open ? versions.map(renderVersionNode).join('') : '';
      return '<div class="tree-project">' + head + body + '</div>';
    }).join('');
    const version = currentVersion();
    $('tree-foot').textContent = version
      ? (version.kind === 'baseline'
        ? '当前：基线，改动会影响所有继承它的版本'
        : '当前：' + version.name + '，删除只影响本版')
      : '先在树上选一个版本';
    host.querySelectorAll('input[data-indeterminate]').forEach((el) => {
      el.indeterminate = true;
    });
  }

  function renderVersionNode(v) {
    const open = tree.openVersions.has(v.id);
    const isBase = v.kind === 'baseline';
    const active = v.id === state.versionId;
    const count = v.case_count != null ? v.case_count : (v.pulled_count || 0);
    const row = '<div class="tree-row-wrap">' +
      '<button class="tree-row tree-version-row" data-tree-version="' + v.id + '">' +
        '<span class="tree-caret' + (open ? ' open' : '') + '">▶</span>' +
        '<span class="tree-name">' + esc(v.name) + '</span>' +
        (isBase ? '<span class="tree-badge">基线</span>' : '') +
        '<span class="tree-count">' + count + '</span>' +
      '</button>' +
      (isBase ? '' : '<button class="tree-mini" data-tree-pull="' + v.id +
        '" title="从基线引入用例">＋</button>') +
      '</div>';
    let body = '';
    if (open) {
      if (tree.pull && tree.pull.vid === v.id) body += renderPullPanel();
      const list = tree.cases.get(v.id);
      if (!list) {
        body += '<div class="tree-hint">加载中…</div>';
      } else if (!list.length) {
        body += '<div class="tree-hint">本版暂无用例</div>';
      } else {
        const sel = selSet(v.id);
        body += renderModuleNodes(buildModuleTree(list), v.id, sel, 0);
        body += '<div class="tree-actions">' +
            '<button class="op-link" data-tree-all="' + v.id + '">全选</button>' +
            '<button class="op-link danger" data-tree-bulk="' + v.id + '">删除选中</button>' +
            '<span>' + sel.size + ' 条已选</span>' +
          '</div>';
      }
    }
    return '<div class="tree-version' + (active ? ' current' : '') + '">' + row + body + '</div>';
  }

  // 用例的模块路径：一级/二级/三级，遇到空级即止
  function moduleParts(c) {
    const parts = [];
    for (const s of [c.module_l1, c.module_l2, c.module_l3]) {
      if (!s) break;
      parts.push(String(s));
    }
    return parts;
  }

  function buildModuleTree(list) {
    const root = { name: '', key: '', children: new Map(), cases: [] };
    for (const c of list) {
      const parts = moduleParts(c);
      if (!parts.length) { root.cases.push(c); continue; }
      let node = root;
      for (const part of parts) {
        const key = (node.key ? node.key + '\u0001' : '') + part;
        let kid = node.children.get(key);
        if (!kid) { kid = { name: part, key, children: new Map(), cases: [] };
          node.children.set(key, kid); }
        node = kid;
      }
      node.cases.push(c);
    }
    if (root.cases.length) {
      root.children.set(UNGROUPED,
        { name: '未分组', key: UNGROUPED, children: new Map(), cases: root.cases });
      root.cases = [];
    }
    return root;
  }

  function moduleCaseIds(vid, key) {
    const list = tree.cases.get(vid) || [];
    const ids = [];
    for (const c of list) {
      if (key === UNGROUPED) {
        if (!moduleParts(c).length) ids.push(c.id);
        continue;
      }
      const full = moduleParts(c).join('\u0001');
      if (full === key || full.startsWith(key + '\u0001')) ids.push(c.id);
    }
    return ids;
  }

  function moduleDescendantCases(node) {
    const out = [...node.cases];
    for (const kid of node.children.values()) out.push(...moduleDescendantCases(kid));
    return out;
  }

  function renderModuleNodes(node, vid, sel, depth) {
    const kids = Array.from(node.children.values())
      .sort((a, b) => (a.key === UNGROUPED ? 1 : b.key === UNGROUPED ? -1
        : a.name.localeCompare(b.name, 'zh')));
    return kids.map((kid) => {
      const mKey = vid + '\u0001' + kid.key;
      const open = tree.openModules.has(mKey);
      const all = moduleDescendantCases(kid);
      const selN = all.filter((c) => sel.has(c.id)).length;
      const checked = selN === all.length;
      const half = selN > 0 && !checked;
      let html = '<div class="tree-module">' +
        '<div class="tree-row-wrap">' +
          '<input type="checkbox" class="tree-modcheck" data-tree-module="' + vid +
            '" value="' + esc(kid.key) + '"' + (checked ? ' checked' : '') +
            (half ? ' data-indeterminate="1"' : '') +
            ' title="选中本模块全部用例">' +
          '<button class="tree-row tree-module-row" data-tree-mod-toggle="' +
            esc(vid + '|' + kid.key) + '" style="padding-left:' + (20 + depth * 13) + 'px">' +
            '<span class="tree-caret' + (open ? ' open' : '') + '">▶</span>' +
            '<span class="tree-name">' + esc(kid.name) + '</span>' +
            '<span class="tree-count">' + all.length + '</span>' +
          '</button></div>';
      if (open) {
        html += renderModuleNodes(kid, vid, sel, depth + 1);
        html += kid.cases.map((c) => renderCaseRow(c, vid, sel, depth + 1)).join('');
      }
      return html + '</div>';
    }).join('');
  }

  function renderCaseRow(c, vid, sel, depth) {
    return '<div class="tree-case' + (c.change_kind === 'drop' ? ' is-dropped' : '') +
      '" style="padding-left:' + (38 + depth * 13) + 'px">' +
        '<input type="checkbox" data-tree-case="' + vid + '" value="' + c.id + '"' +
          (sel.has(c.id) ? ' checked' : '') + '>' +
        '<span class="tree-case-title" title="' + esc(c.title) + '">' +
          esc(c.title) + '</span>' +
        '<button class="tree-del" data-tree-del="' + c.id + '" data-vid="' + vid +
          '" title="删除">×</button>' +
      '</div>';
  }

  function renderPullPanel() {
    const p = tree.pull;
    if (!p.items.length) {
      return '<div class="tree-pull"><div class="tree-hint" style="padding:0">' +
        '基线的用例都已纳入本版</div></div>';
    }
    return '<div class="tree-pull">' +
      p.items.map((c) =>
        '<label><input type="checkbox" data-pull-item="' + c.id + '"' +
          (p.sel.has(c.id) ? ' checked' : '') + '>' +
          '<span class="tree-pull-title" title="' + esc(c.title) + '">' +
            esc(c.title) + '</span></label>').join('') +
      '<div class="tree-pull-bar">' +
        '<button class="op-link" data-pull-all="1">全选</button>' +
        '<button class="btn primary" data-pull-apply="' + p.vid + '">引入 ' + p.sel.size + ' 条</button>' +
        '<button class="op-link" data-pull-cancel="1">取消</button>' +
      '</div></div>';
  }

  async function treeLoadCases(vid) {
    tree.cases.delete(vid);
    renderScopeTree();
    // 树上「全选」按整版用例算，不能只加载接口默认的前 200 条。
    const data = await api('/api/test/cases?version_id=' + vid + '&enabled=1&all=1');
    tree.cases.set(vid, data.cases || []);
    renderScopeTree();
  }

  function applyTreeScope(vid) {
    const version = state.versions.find((v) => v.id === vid);
    if (!version) return;
    state.versionId = version.id;
    state.projectId = version.project_id;
    tree.openProjects.add(version.project_id);
    $('case-include-dropped').value = '';
    fillScopeSelects();
    fillAssignScope();
    loadCases().catch((e) => toast(e.message, true));
    reloadActiveScope();
  }

  async function treeOpenVersion(vid) {
    if (tree.openVersions.has(vid)) {
      tree.openVersions.delete(vid);
      renderScopeTree();
      return;
    }
    tree.openVersions.add(vid);
    applyTreeScope(vid);
    if (!tree.cases.has(vid)) await treeLoadCases(vid);
    else renderScopeTree();
  }

  async function treeOpenPull(vid) {
    tree.openVersions.add(vid);
    renderScopeTree();
    try {
      const data = await api('/api/test/versions/' + vid + '/unpulled');
      const items = data.items || [];
      tree.pull = { vid: vid, items: items, sel: new Set(items.map((c) => c.id)) };
      if (!tree.cases.has(vid)) await treeLoadCases(vid);
      else renderScopeTree();
    } catch (err) { toast(err.message, true); }
  }

  async function treeApplyPull(vid) {
    const p = tree.pull;
    if (!p) return;
    if (!p.sel.size) return toast('先勾选要引入的用例', true);
    try {
      const data = await api('/api/test/versions/' + vid + '/append', {
        method: 'POST', body: JSON.stringify({ case_ids: Array.from(p.sel) }),
      });
      tree.pull = null;
      toast('已引入 ' + data.pulled + ' 条');
      await refreshAfterTreeChange(vid);
    } catch (err) { toast(err.message, true); }
  }

  function treeIsBaseline(vid) {
    const version = state.versions.find((v) => v.id === vid);
    return !version || version.kind === 'baseline';
  }

  async function refreshAfterTreeChange(vid) {
    tree.cases.delete(vid);
    await loadBootstrap();
    await treeLoadCases(vid);
    if (state.versionId === vid) await loadCases();
  }

  async function treeDeleteCase(vid, cid) {
    const isBase = treeIsBaseline(vid);
    const ask = isBase
      ? '这是基线用例，删除后所有继承它的版本都不再显示（可在表格切到「全部」后恢复）。确定删除？'
      : '从本版剔除这条用例？基线和其他版本不受影响。';
    if (!confirm(ask)) return;
    try {
      await api('/api/test/cases/' + cid + '?version_id=' + vid, { method: 'DELETE' });
      selSet(vid).delete(cid);
      toast(isBase ? '用例已删除' : '已从本版剔除');
      await refreshAfterTreeChange(vid);
    } catch (err) { toast(err.message, true); }
  }

  async function treeBulkDelete(vid) {
    const ids = Array.from(selSet(vid));
    if (!ids.length) return toast('先勾选要删除的用例', true);
    const isBase = treeIsBaseline(vid);
    const ask = '删除选中的 ' + ids.length + ' 条' + (isBase
      ? '基线用例？所有继承它的版本都会同步消失（可切到「全部」后恢复）。'
      : '用例？只影响本版，基线不受影响。');
    if (!confirm(ask)) return;
    try {
      for (const cid of ids) {
        await api('/api/test/cases/' + cid + '?version_id=' + vid, { method: 'DELETE' });
      }
      selSet(vid).clear();
      toast('已删除 ' + ids.length + ' 条');
      await refreshAfterTreeChange(vid);
    } catch (err) { toast(err.message, true); }
  }

  function bindScopeTree() {
    const host = $('scope-tree');
    if (!host) return;
    host.addEventListener('click', (e) => {
      const node = e.target.closest('button');
      if (!node) return;
      const d = node.dataset;
      const fail = (err) => toast(err.message, true);
      if (d.treeProject) {
        const pid = Number(d.treeProject);
        if (tree.openProjects.has(pid)) tree.openProjects.delete(pid);
        else tree.openProjects.add(pid);
        renderScopeTree();
        return;
      }
      if (d.treeVersion) { treeOpenVersion(Number(d.treeVersion)).catch(fail); return; }
      if (d.treePull) { treeOpenPull(Number(d.treePull)).catch(fail); return; }
      if (d.treeDel) { treeDeleteCase(Number(d.vid), Number(d.treeDel)).catch(fail); return; }
      if (d.treeBulk) { treeBulkDelete(Number(d.treeBulk)).catch(fail); return; }
      if (d.treeModToggle) {
        const sep = d.treeModToggle.indexOf('|');
        const vid = Number(d.treeModToggle.slice(0, sep));
        const mKey = vid + '\u0001' + d.treeModToggle.slice(sep + 1);
        if (tree.openModules.has(mKey)) tree.openModules.delete(mKey);
        else tree.openModules.add(mKey);
        renderScopeTree();
        return;
      }
      if (d.treeAll) {
        const vid = Number(d.treeAll);
        const list = tree.cases.get(vid) || [];
        const sel = selSet(vid);
        if (sel.size === list.length) list.forEach((c) => sel.delete(c.id));
        else list.forEach((c) => sel.add(c.id));
        renderScopeTree();
        return;
      }
      if (d.pullAll) {
        const p = tree.pull;
        if (!p) return;
        if (p.sel.size === p.items.length) p.sel.clear();
        else p.items.forEach((c) => p.sel.add(c.id));
        renderScopeTree();
        return;
      }
      if (d.pullApply) { treeApplyPull(Number(d.pullApply)).catch(fail); return; }
      if (d.pullCancel) { tree.pull = null; renderScopeTree(); }
    });
    host.addEventListener('change', (e) => {
      const box = e.target;
      if (box.dataset.treeCase) {
        const vid = Number(box.dataset.treeCase);
        const sel = selSet(vid);
        const cid = Number(box.value);
        if (box.checked) sel.add(cid); else sel.delete(cid);
        renderScopeTree();
        return;
      }
      if (box.dataset.treeModule) {
        const vid = Number(box.dataset.treeModule);
        const sel = selSet(vid);
        moduleCaseIds(vid, box.value).forEach((cid) => {
          if (box.checked) sel.add(cid); else sel.delete(cid);
        });
        renderScopeTree();
        return;
      }
      if (box.dataset.pullItem) {
        const p = tree.pull;
        if (!p) return;
        const cid = Number(box.dataset.pullItem);
        if (box.checked) p.sel.add(cid); else p.sel.delete(cid);
        renderScopeTree();
      }
    });
  }

  function fillPersonSelects() {
    const options = ['<option value="">全部</option>']
      .concat(state.persons.map((p) => '<option value="' + p.id + '">' + esc(p.name) + '</option>'));
    const keep = $('result-person').value;
    $('result-person').innerHTML = options.join('');
    $('result-person').value = keep;
    $('assign-person').innerHTML = ['<option value="">选择执行人</option>']
      .concat(state.persons.map((p) => '<option value="' + p.id + '">' + esc(p.name) + '</option>'))
      .join('');
    const stationKeep = $('assign-station').value;
    $('assign-station').innerHTML = ['<option value="0">不指定</option>']
      .concat(state.stations.map((s) =>
        '<option value="' + s.id + '">' + esc(s.name) + '</option>')).join('');
    $('assign-station').value = stationKeep || '0';
  }

  // 只有此刻在线的采集端才能绑：离线选项保留在下拉里但不可选，让人看得见
  // “这台设备服务端认识，只是现在没连”，而不是干脆消失。
  function deviceOptions(keepDevice) {
    const list = state.devices.slice();
    // 工位现在绑的可能是历史设备（已不在下拉里），也要占一个位置，
    // 否则改绑时下拉会显示空白、保存时报“先选一台设备”。
    if (keepDevice && !list.some((d) => d.device === keepDevice)) {
      list.unshift({ device: keepDevice, agent_online: false });
    }
    return list.map((d) => {
      const online = !!d.agent_online;
      const locked = !online && d.device !== keepDevice;
      return '<option value="' + esc(d.device) + '"' + (locked ? ' disabled' : '') + '>' +
        esc(d.device) + (online ? '（在线）' : (locked ? '（离线 · 不能绑）' : '（当前离线）')) +
        '</option>';
    }).join('');
  }

  function fillDeviceSelect() {
    const select = $('station-device');
    const keep = select.value;
    select.innerHTML = ['<option value="">选择设备</option>'].concat(deviceOptions('')).join('');
    select.value = keep;
  }

  // ---- cases --------------------------------------------------------------
  async function loadCases() {
    const q = new URLSearchParams();
    const suite = $('case-suite-filter').value.trim();
    const keyword = $('case-q').value.trim();
    const enabled = $('case-enabled').value;
    if (suite) q.set('suite', suite);
    if (keyword) q.set('q', keyword);
    if (enabled !== '') q.set('enabled', enabled);
    if (state.projectId) q.set('project_id', state.projectId);
    if (state.versionId) q.set('version_id', state.versionId);
    if (!isBaselineView() && $('case-include-dropped').value) q.set('include_dropped', '1');
    const data = await api('/api/test/cases?' + q.toString());
    state.cases = data.cases || [];
    renderCases(data.total || 0);
  }

  function renderCases(total) {
    const baseline = isBaselineView();
    $('case-new').disabled = !state.versionId;
    $('case-dropped-wrap').hidden = baseline;
    $('case-version-note').textContent = baseline
      ? '基线：改动会立即影响继承它的版本，保存前会提示影响面'
      : '版本视图：新增/修改只影响本版；「本版不要」只作用于已纳入条目';
    const rows = state.cases.map((c) => {
      const badge = c.enabled
        ? '<span class="status-tag pass">启用</span>'
        : '<span class="status-tag expired">已停用</span>';
      const diff = c.change_kind
        ? '<span class="diff-tag ' + c.change_kind + '">' + DIFF_TEXT[c.change_kind] + '</span>'
        : '<span class="mono">—</span>';
      let actions;
      if (baseline) {
        actions = '<div class="row-actions">' +
          '<button class="op-link" data-edit-case="' + c.id + '">编辑</button>' +
          '<button class="op-link danger" data-toggle-case="' + c.id + '" data-enabled="' +
          (c.enabled ? 1 : 0) + '">' + (c.enabled ? '停用' : '恢复') + '</button></div>';
      } else if (c.change_kind === 'drop') {
        actions = '<div class="row-actions">' +
          '<button class="op-link" data-restore-case="' + c.id + '">撤销剔除</button></div>';
      } else if (c.change_kind === 'add') {
        actions = '<div class="row-actions">' +
          '<button class="op-link" data-edit-case="' + c.id + '">编辑</button></div>';
      } else {
        actions = '<div class="row-actions">' +
          '<button class="op-link" data-edit-case="' + c.id + '">编辑</button>' +
          '<button class="op-link danger" data-drop-case="' + c.id + '">本版不要</button></div>';
      }
      return '<tr' + (c.change_kind === 'drop' ? ' class="muted-row"' : '') + '>' +
        '<td class="num">' + c.id + '</td>' +
        '<td class="mono">' + esc(c.case_no || '—') + '</td>' +
        '<td class="err-tag">' + esc(moduleText(c)) + '</td>' +
        '<td>' + esc(c.test_item || '—') + '</td>' +
        '<td>' + esc(c.title) + '</td>' +
        '<td>' + typeText(c) + '</td>' +
        '<td class="num">P' + c.priority + '</td>' +
        '<td class="num">' + (c.steps || []).length + '</td>' +
        '<td>' + diff + '</td>' +
        '<td>' + badge + '</td>' +
        '<td>' + actions + '</td></tr>';
    });
    $('case-rows').innerHTML = rows.length ? rows.join('')
      : '<tr class="empty-row"><td colspan="11">' + (isBaselineView()
        ? '暂无用例，点右上角「新增用例」'
        : '本版暂无用例；打开「版本管理」从基线拉取') + '</td></tr>';
    $('case-meta').textContent = '共 ' + total + ' 条';
  }

  function openCaseModal(caseRow) {
    state.editingId = caseRow ? caseRow.id : null;
    $('case-modal-title').textContent = caseRow
      ? '编辑用例 #' + caseRow.id + (isBaselineView() ? '（基线）' : '（本版）') : '新增用例';
    $('f-case-no').value = caseRow ? (caseRow.case_no || '') : '';
    $('f-case-type').value = caseRow ? (caseRow.case_type || 'other') : 'other';
    $('f-module-l1').value = caseRow ? (caseRow.module_l1 || caseRow.suite || '') : '';
    $('f-module-l2').value = caseRow ? (caseRow.module_l2 || '') : '';
    $('f-module-l3').value = caseRow ? (caseRow.module_l3 || '') : '';
    $('f-title').value = caseRow ? caseRow.title : '';
    $('f-priority').value = String(caseRow ? caseRow.priority : 2);
    $('f-precondition').value = caseRow ? (caseRow.precondition || '') : '';
    $('f-steps').value = caseRow ? (caseRow.steps || []).join('\n') : '';
    $('f-expected').value = caseRow ? (caseRow.expected || '') : '';
    $('case-modal').hidden = false;
    $('f-title').focus();
  }

  async function saveCase() {
    const steps = $('f-steps').value.split('\n').map((s) => s.trim()).filter(Boolean);
    const moduleL1 = $('f-module-l1').value.trim();
    const body = {
      case_no: $('f-case-no').value.trim(),
      case_type: $('f-case-type').value,
      module_l1: moduleL1,
      module_l2: $('f-module-l2').value.trim(),
      module_l3: $('f-module-l3').value.trim(),
      suite: moduleL1,
      title: $('f-title').value.trim(),
      precondition: $('f-precondition').value.trim(),
      steps: steps,
      expected: $('f-expected').value.trim(),
      priority: Number($('f-priority').value),
      version_id: state.versionId,
    };
    if (!body.title) return toast('标题不能为空', true);
    if (!steps.length) return toast('至少填写一步', true);
    try {
      if (state.editingId) {
        if (isBaselineView()) {
          const impact = await api('/api/test/cases/' + state.editingId + '/impact');
          const versions = impact.versions || [];
          if (versions.length && !confirm('该改动会立即影响 ' + versions.length +
            ' 个已纳入此用例的版本（' + versions.map((v) => v.name).join('、') +
            '）。确认保存？')) return;
        }
        await api('/api/test/cases/' + state.editingId, {
          method: 'PUT', body: JSON.stringify(body),
        });
        toast('用例已保存');
      } else {
        body.project_id = state.projectId;
        await api('/api/test/cases', { method: 'POST', body: JSON.stringify(body) });
        toast('用例已创建');
      }
      $('case-modal').hidden = true;
      await loadCases();
      if (!$('version-modal').hidden) await loadVersionModal();
    } catch (err) { toast(err.message, true); }
  }

  // ---- Excel / CSV import (P3) -------------------------------------------
  function resetImport() {
    state.importDigest = '';
    $('import-mode').value = 'skip';
    $('import-file').value = '';
    $('import-summary').hidden = true;
    $('import-preview-wrap').hidden = true;
    $('import-rows').innerHTML = '';
    $('import-errors').innerHTML = '';
    $('import-commit').disabled = true;
    $('import-msg').textContent = isBaselineView()
      ? '导入写入项目「' + (state.projects.find((p) => p.id === state.projectId) || {}).name +
        '」的基线。'
      : '当前正在查看版本，导入仍只写入基线；版本需从「版本管理」拉取。';
  }

  function openImportModal() {
    resetImport();
    $('import-modal').hidden = false;
  }

  async function importRequest(file, dryRun, digest) {
    const q = new URLSearchParams({ token: TOKEN, mode: $('import-mode').value });
    if (dryRun) q.set('dry_run', '1');
    if (digest) q.set('digest', digest);
    if (state.projectId) q.set('project_id', state.projectId);
    const form = new FormData();
    form.append('file', file, file.name);
    const headers = {};
    const csrf = cookieValue('perfbox_csrf');
    if (csrf) headers['X-CSRF-Token'] = csrf;
    const resp = await fetch('/api/test/cases/import?' + q.toString(),
      { method: 'POST', headers: headers, body: form, credentials: 'same-origin' });
    let data = {};
    try { data = await resp.json(); } catch (err) { data = {}; }
    return { ok: resp.ok, status: resp.status, data };
  }

  function renderImportPreview(data) {
    $('import-summary').hidden = false;
    $('imp-create').textContent = data.to_create || 0;
    $('imp-update').textContent = data.to_update || 0;
    $('imp-skip').textContent = data.to_skip || 0;
    $('imp-unchanged').textContent = data.unchanged || 0;
    const errors = data.errors || [];
    const warnings = data.warnings || [];
    const parts = ['共 ' + (data.total || 0) + ' 条'];
    if (data.missing_test_item) parts.push('缺测试项 ' + data.missing_test_item + ' 条');
    if (data.dangling_count) parts.push('悬空引用 ' + data.dangling_count + ' 条');
    if ((data.ignored_columns || []).length) {
      parts.push('已忽略列：' + data.ignored_columns.join('、'));
    }
    if (errors.length) parts.push('错误 ' + errors.length + ' 处，整批不会导入');
    $('import-msg').textContent = parts.join('；');

    const errRows = errors.slice(0, 30).map((e) =>
      '<div class="hint" style="color:#b91c1c">第 ' + e.row + ' 行' +
      (e.case_no ? '（' + esc(e.case_no) + '）' : '') + '：' + esc(e.message) + '</div>');
    const warnRows = warnings.slice(0, 10).map((w) =>
      '<div class="hint">' + (w.row ? '第 ' + w.row + ' 行：' : '') +
      esc(w.message) + '</div>');
    $('import-errors').innerHTML = errRows.concat(warnRows).join('');

    const rows = (data.rows || []).map((r) =>
      '<tr' + (r.kind === 'error' ? ' class="muted-row"' : '') + '>' +
      '<td class="num">' + r.row + '</td>' +
      '<td class="mono">' + esc(r.case_no || '—') + '</td>' +
      '<td>' + (IMPORT_TEXT[r.kind] || r.kind) + '</td>' +
      '<td>' + esc((r.changed_labels || []).join('、') || '—') + '</td></tr>');
    $('import-rows').innerHTML = rows.join('') ||
      '<tr class="empty-row"><td colspan="4">没有可预览的行</td></tr>';
    $('import-preview-wrap').hidden = false;
    state.importDigest = data.digest || '';
    $('import-commit').disabled = !!data.blocked ||
      !((data.to_create || 0) + (data.to_update || 0));
  }

  async function previewImport() {
    const file = ($('import-file').files || [])[0];
    if (!file) return toast('先选择要导入的文件', true);
    const lower = file.name.toLowerCase();
    if (lower.endsWith('.xls') && !lower.endsWith('.xlsx')) {
      return toast('不支持 .xls，请用 Excel 另存为 .xlsx', true);
    }
    if (!lower.endsWith('.xlsx') && !lower.endsWith('.csv')) {
      return toast('只支持 .xlsx / .csv', true);
    }
    $('import-commit').disabled = true;
    $('import-msg').textContent = '正在解析…';
    try {
      const out = await importRequest(file, true, '');
      if (!out.ok) {
        $('import-summary').hidden = true;
        $('import-preview-wrap').hidden = true;
        $('import-errors').innerHTML = '<div class="hint" style="color:#b91c1c">' +
          esc(out.data.message || out.data.error || ('HTTP ' + out.status)) + '</div>';
        $('import-msg').textContent = '';
        return;
      }
      renderImportPreview(out.data);
    } catch (err) {
      toast(err.message, true);
      $('import-msg').textContent = '';
    }
  }

  async function commitImport() {
    const file = ($('import-file').files || [])[0];
    if (!file || !state.importDigest) return toast('请先预览', true);
    $('import-commit').disabled = true;
    try {
      const out = await importRequest(file, false, state.importDigest);
      if (out.status === 409) {
        state.importDigest = '';
        toast('文件或库内容已变化，请重新预览', true);
        return;
      }
      if (!out.ok) {
        renderImportPreview(out.data);
        $('import-msg').textContent = out.data.message ||
          ('导入失败（' + out.status + '）');
        return;
      }
      $('import-msg').textContent = '导入完成：新增 ' + out.data.created +
        ' 条，修改 ' + out.data.updated + ' 条，跳过 ' + out.data.skipped +
        ' 条，无变化 ' + out.data.unchanged + ' 条。';
      $('import-commit').disabled = true;
      toast('导入完成');
      await loadCases();
    } catch (err) { toast(err.message, true); }
  }

  function downloadImportTemplate() {
    const a = document.createElement('a');
    a.href = '/api/test/cases/import/template?token=' + encodeURIComponent(TOKEN);
    a.download = 'perfbox-cases-template.xlsx';
    document.body.appendChild(a);
    a.click();
    a.remove();
  }

  // ---- version management -------------------------------------------------
  async function openVersionModal() {
    if (!state.versionId) return toast('先选择版本', true);
    $('version-name').value = '';
    $('version-modal').hidden = false;
    await loadVersionModal();
  }

  async function loadVersionModal() {
    const version = currentVersion();
    if (!version) return;
    $('version-modal-title').textContent = version.kind === 'baseline'
      ? '版本管理 · 基线' : '版本管理 · ' + version.name;
    let diff = null;
    let unpulled = { items: [], unpulled: 0, new: 0 };
    if (version.kind !== 'baseline') {
      const pair = await Promise.all([
        api('/api/test/versions/' + version.id + '/diff'),
        api('/api/test/versions/' + version.id + '/unpulled'),
      ]);
      diff = pair[0];
      unpulled = pair[1];
    } else {
      const base = await api('/api/test/cases?version_id=' + version.id + '&enabled=1&limit=1');
      diff = { case_count: base.total || 0, diff_total: 0, unpulled: 0,
        baseline_total: base.total || 0 };
    }
    state.versionDiff = diff;
    $('vc-case').textContent = diff.case_count;
    $('vc-diff').textContent = diff.diff_total;
    $('vc-unpulled').textContent = diff.unpulled;
    $('vc-baseline').textContent = diff.baseline_total;
    $('version-pull-hint').textContent = version.kind === 'baseline'
      ? '当前是基线，没有拉取动作；请在下方新建版本并从基线选择条目。'
      : '未纳入的基线用例默认全选，可只勾一部分；追加后立即计入本版。';
    const items = unpulled.items || [];
    $('version-unpulled').innerHTML = items.length ? items.map((c) =>
      '<label><input type="checkbox" data-pull="' + c.id + '" checked>' +
      '<span class="cl-title">' + esc(c.title) + '</span>' +
      '<span class="cl-suite">' + (c.group === 'new' ? '基线新增' : '当初未勾') +
      ' · ' + esc(moduleText(c)) + '</span></label>').join('')
      : '<div class="err-empty">没有未纳入的基线用例</div>';
    const lists = (diff.items || { added: [], modified: [], dropped: [] });
    const renderList = (rows, extra) => rows.length ? rows.map((c) =>
      '<div>#' + c.id + ' ' + esc(c.title) +
      (extra && c[extra] ? '<span class="mono"> · ' + esc(c[extra]) + '</span>' : '') +
      '</div>').join('') : '<div class="hint">无</div>';
    $('version-added').innerHTML = renderList(lists.added);
    $('version-modified').innerHTML = renderList(lists.modified, 'changed_fields');
    $('version-dropped').innerHTML = renderList(lists.dropped);
  }

  async function appendToVersion() {
    const version = currentVersion();
    if (!version || version.kind === 'baseline') return toast('基线不能追加，先切到版本', true);
    const ids = Array.from(document.querySelectorAll('[data-pull]'))
      .filter((box) => box.checked).map((box) => Number(box.dataset.pull));
    if (!ids.length) return toast('先勾选要追加的基线用例', true);
    try {
      const data = await api('/api/test/versions/' + version.id + '/append', {
        method: 'POST', body: JSON.stringify({ case_ids: ids }),
      });
      toast('已追加 ' + data.pulled + ' 条');
      await Promise.all([loadCases(), loadVersionModal()]);
    } catch (err) { toast(err.message, true); }
  }

  async function createVersion() {
    const name = $('version-name').value.trim();
    if (!name) return toast('版本名不能为空', true);
    const baseline = state.versions.find((v) =>
      v.project_id === state.projectId && v.kind === 'baseline');
    if (!baseline) return toast('找不到基线', true);
    try {
      const all = await api('/api/test/cases/ids?version_id=' + baseline.id + '&enabled=1');
      const ids = all.ids || [];
      if (!confirm('新建版本「' + name + '」，从基线拉取 ' + ids.length +
        ' 条用例（默认全选）。确认？')) return;
      const data = await api('/api/test/versions', {
        method: 'POST',
        body: JSON.stringify({ project_id: state.projectId, name: name, case_ids: ids }),
      });
      toast('版本已创建');
      await loadBootstrap();
      state.versionId = data.id;
      fillScopeSelects();
      await loadCases();
      await loadVersionModal();
    } catch (err) { toast(err.message, true); }
  }

  // ---- assignments --------------------------------------------------------
  function fillAssignScope() {
    const projectSelect = $('assign-project');
    projectSelect.innerHTML = state.projects.map((p) =>
      '<option value="' + p.id + '">' + esc(p.name) + '</option>').join('') ||
      '<option value="">无项目</option>';
    // 全局范围是唯一口径：分配页永远跟着用例页的项目/版本走。
    state.assign.projectId = state.projectId;
    if (!state.projects.some((p) => p.id === state.assign.projectId)) {
      state.assign.projectId = state.projects.length ? state.projects[0].id : 0;
    }
    projectSelect.value = String(state.assign.projectId || '');
    const releases = state.versions.filter((v) =>
      (!state.assign.projectId || v.project_id === state.assign.projectId) &&
      v.kind !== 'baseline' && v.state !== 'archived');
    const globalVersion = currentVersion();
    if (globalVersion && globalVersion.kind !== 'baseline'
        && globalVersion.state !== 'archived'
        && globalVersion.project_id === state.assign.projectId) {
      state.assign.versionId = globalVersion.id;
    } else if (!releases.some((v) => v.id === state.assign.versionId)) {
      state.assign.versionId = releases.length ? releases[0].id : 0;
    }
    $('assign-version-select').innerHTML = releases.map((v) =>
      '<option value="' + v.id + '">' + esc(v.name) + '</option>').join('') ||
      '<option value="">无可用版本</option>';
    $('assign-version-select').value = String(state.assign.versionId || '');
    $('assign-version').value = releases.length
      ? (releases.find((v) => v.id === state.assign.versionId) || releases[0]).name : '—';
    $('assign-scope-note').textContent = releases.length
      ? '未分配 = 本版既没有待办/已完成分配，也没有执行记录；取消分配后若没人持有且未执行，会回到这里。基线不能直接分配。'
      : '还没有可分配版本，请先在用例页新建版本。';
    $('assign-submit').disabled = !releases.length;
    $('assign-scope-meta').textContent = releases.length ? '版本已锁定' : '无版本';
  }

  function assignFilterParams() {
    const q = new URLSearchParams();
    q.set('version_id', state.assign.versionId);
    q.set('enabled', '1');
    // 两个视图互斥：未分配 = 无 state=0/1 分配且无执行记录；已分配 = 待办/已完成/跑过。
    q.set(state.assign.scope === 'assigned' ? 'assigned' : 'unassigned', '1');
    const keyword = $('assign-filter').value.trim();
    if (keyword) q.set('q', keyword);
    if (state.assign.type) q.set('case_type', state.assign.type);
    const nodes = Array.from(state.assign.nodes).map((key) => key.split(SEP));
    if (nodes.length) q.set('nodes', JSON.stringify(nodes));
    return q;
  }

  async function loadAssignAll() {
    if (!state.assign.versionId) {
      state.assign.rows = []; state.assign.total = 0; state.assign.tree = [];
      state.assign.types = [];
      renderAssignTree(); renderAssignTypes(); renderAssignCases();
      loadAssignBoard();
      return;
    }
    state.assign.loading = true;
    try {
      const base = assignFilterParams();
      const page = new URLSearchParams(base);
      page.set('page', String(state.assign.page));
      page.set('page_size', String(state.assign.pageSize));
      const keyword = $('assign-filter').value.trim();
      const treeQuery = new URLSearchParams({ version_id: String(state.assign.versionId),
        enabled: '1' });
      treeQuery.set(state.assign.scope === 'assigned' ? 'assigned' : 'unassigned', '1');
      if (state.assign.type) treeQuery.set('case_type', state.assign.type);
      if (keyword) treeQuery.set('q', keyword);
      const typeQuery = assignFilterParams();
      typeQuery.delete('page'); typeQuery.delete('page_size');
      const pair = await Promise.all([
        api('/api/test/cases?' + page.toString()),
        api('/api/test/cases/tree?' + treeQuery.toString()),
        api('/api/test/cases/types?' + typeQuery.toString()),
      ]);
      state.assign.rows = pair[0].cases || [];
      state.assign.total = pair[0].total || 0;
      state.assign.tree = pair[1].tree || [];
      state.assign.types = pair[2].types || [];
      const pages = Math.max(1, Math.ceil(state.assign.total / state.assign.pageSize));
      if (state.assign.page > pages) {
        state.assign.page = pages;
        return loadAssignAll();
      }
      renderAssignTree();
      renderAssignTypes();
      renderAssignCases();
      loadAssignBoard();
    } finally {
      state.assign.loading = false;
    }
  }

  function renderAssignTree() {
    const selected = state.assign.nodes;
    const walk = (nodes, depth) => {
      if (!nodes.length) return depth === 0 ? '<div class="err-empty">没有匹配的模块</div>' : '';
      return '<ul>' + nodes.map((node) => {
        const key = node.path.join(SEP);
        const on = selected.has(key);
        const child = walk(node.children || [], depth + 1);
        return '<li><label class="' + (on ? 'on' : '') + '">' +
          '<input type="checkbox" data-node="' + esc(JSON.stringify(node.path)) + '"' +
          (on ? ' checked' : '') + '>' +
          '<span class="node-label" title="' + esc(node.path.join(' / ')) + '">' +
          esc(node.label) + '</span><span class="n">' + node.count + '</span></label>' +
          child + '</li>';
      }).join('') + '</ul>';
    };
    $('assign-tree').innerHTML = walk(state.assign.tree, 0);
    $('assign-tree-meta').textContent = state.assign.nodes.size
      ? '已选 ' + state.assign.nodes.size + ' 个节点' : '全部模块';
  }

  function renderAssignTypes() {
    const types = state.assign.types.length ? state.assign.types
      : [{ key: 'all', label: '全部', count: 0 }, { key: 'func', label: '功能', count: 0 },
        { key: 'perf', label: '性能', count: 0 }, { key: 'other', label: '其他', count: 0 }];
    $('assign-types').innerHTML = types.map((t) =>
      '<button type="button" class="type-chip' + (state.assign.type === (t.key === 'all' ? '' : t.key)
        ? ' active' : '') + '" data-type="' + t.key + '">' +
      esc(t.label === '功能用例' ? '功能' : (t.label === '性能用例' ? '性能' : t.label)) +
      '<span class="n">' + t.count + '</span></button>').join('');
  }

  function renderAssignCases() {
    const rows = state.assign.rows.map((c) =>
      '<tr><td><input type="checkbox" data-assign-case="' + c.id + '"' +
      (state.assign.picked.has(c.id) ? ' checked' : '') + '></td>' +
      '<td class="num">' + c.id + '</td>' +
      '<td class="mono">' + esc(c.case_no || '—') + '</td>' +
      '<td class="err-tag">' + esc(moduleText(c)) + '</td>' +
      '<td>' + esc(c.title) + '</td>' +
      '<td>' + typeText(c) + '</td>' +
      '<td class="num">P' + c.priority + '</td></tr>');
    $('assign-case-rows').innerHTML = rows.length ? rows.join('')
      : '<tr class="empty-row"><td colspan="7">' + (state.assign.versionId
        ? (state.assign.scope === 'assigned'
          ? '当前筛选下没有已分配用例' : '当前筛选下没有未分配用例') : '先选择版本') + '</td></tr>';
    const pages = Math.max(1, Math.ceil(state.assign.total / state.assign.pageSize));
    $('assign-page-info').textContent = '第 ' + state.assign.page + ' / ' + pages +
      ' 页 · 共 ' + state.assign.total + ' 条';
    $('assign-case-meta').textContent = state.assign.total + ' 条';
    const pageIds = state.assign.rows.map((c) => c.id);
    $('assign-check-page').checked = pageIds.length > 0 && pageIds.every((id) =>
      state.assign.picked.has(id));
    $('assign-hint').textContent = state.assign.picked.size
      ? '跨页保留勾选（' + state.assign.picked.size + ' 条）' : '';
    updatePicked();
  }

  function updatePicked() {
    $('assign-picked').textContent = '已选 ' + state.assign.picked.size + ' 条';
  }

  // ---- 测试进度看板 --------------------------------------------------------
  async function loadAssignBoard() {
    if (!$('assign-board')) return;
    const vid = state.assign.versionId;
    if (!vid) {
      $('board-kpis').innerHTML = '';
      $('board-people').innerHTML = '';
      $('board-meta').textContent = '无可用版本';
      return;
    }
    try {
      // 后端聚合计数：严格按“用例数”统计，且只算本版启用用例，不受分配记录条数上限影响。
      const sum = await api('/api/test/assignments/summary?version_id=' + vid);
      $('assign-list-title').textContent =
        state.assign.scope === 'assigned' ? '已分配用例' : '未分配用例';
      $('assign-scope-unassigned').textContent = sum.unassigned;
      $('assign-scope-assigned').textContent = sum.assigned;
      const kpi = (label, val, sub, cls) =>
        '<div class="kpi' + (cls ? ' ' + cls : '') + '"><div class="k-label">' + label + '</div>' +
        '<strong>' + val + '</strong><small>' + (sub || '') + '</small></div>';
      const rate = Math.round((sum.rate || 0) * 100);
      $('board-kpis').innerHTML =
        kpi('用例总数', sum.total, '本版启用用例') +
        kpi('已分配', sum.assigned, '待办/已完成/跑过（用例数）') +
        kpi('未分配', sum.unassigned, '无有效分配且未执行') +
        kpi('已执行', sum.done, '用例数') +
        kpi('待执行', sum.pending, sum.overdue ? sum.overdue + ' 条已逾期' : '',
          sum.pending && sum.overdue ? 'warn' : '') +
        kpi('执行率', rate + '%', '已执行 / 已分配');
      const rows = sum.people || [];
      $('board-people').innerHTML = rows.length
        ? rows.map((r) => {
            const pct = r.assigned ? Math.round(r.done / r.assigned * 100) : 0;
            return '<div class="bp-row">' +
              '<span class="bp-name">' + esc(r.person_name || ('#' + r.person_id)) + '</span>' +
              '<span class="bp-nums">分配 ' + r.assigned + ' · 已执行 ' + r.done +
                ' · 待执行 ' + r.pending +
                (r.overdue ? ' · <b class="bp-over">逾期 ' + r.overdue + '</b>' : '') + '</span>' +
              '<div class="bp-bar"><i style="width:' + pct + '%"></i></div>' +
              '<span class="bp-pct">' + pct + '%</span></div>';
          }).join('')
        : '<p class="hint" style="padding:2px 4px">当前版本还没有分配记录</p>';
      const ver = state.versions.find((v) => v.id === vid);
      $('board-meta').textContent = ver ? ver.name : '';
    } catch (err) { /* 看板失败不阻塞分配主流程 */ }
  }

  // ---- 分配记录表头筛选（只作用于这张表，不影响模块树/看板/其他页面） ----
  const ASSIGN_FILTER_IDS = ['af-id', 'af-case', 'af-version', 'af-person',
    'af-station', 'af-assigned', 'af-due', 'af-state'];

  function assignFilterValue(id) {
    const el = $(id);
    return el ? String(el.value || '').trim() : '';
  }

  function assignFiltersActive() {
    return ASSIGN_FILTER_IDS.some((id) => assignFilterValue(id) !== '');
  }

  function fillAssignFilterOptions() {
    const rows = state.assign.records || [];
    const collect = (pairs) => {
      const seen = new Set();
      const out = [];
      pairs.forEach(([value, label]) => {
        if (value == null || value === '') return;
        const key = String(value);
        if (seen.has(key)) return;
        seen.add(key);
        out.push([value, label]);
      });
      return out;
    };
    const fill = (id, items) => {
      const sel = $(id);
      if (!sel) return;
      const cur = sel.value;
      sel.innerHTML = '<option value="">全部</option>' + items.map(([value, label]) =>
        '<option value="' + esc(value) + '">' + esc(label) + '</option>').join('');
      sel.value = items.some((i) => String(i[0]) === cur) ? cur : '';
    };
    // 选项来自基础数据，避免上面的“执行人”下拉先缩小数据后表头选项跟着变少。
    fill('af-version', collect([
      ...state.versions.map((v) => [v.id, v.name]),
      ...rows.map((a) => [a.version_id, a.version_name || ('#' + a.version_id)]),
    ]));
    fill('af-person', collect([
      ...state.persons.map((p) => [p.id, p.name]),
      ...rows.map((a) => [a.person_id, a.person_name || ('#' + a.person_id)]),
    ]));
    fill('af-station', collect([
      [0, '未指定工位'],
      ...state.stations.map((s) => [s.id, s.name]),
      ...rows.map((a) => [a.station_id || 0, a.station_name || '未指定工位']),
    ]));
  }

  function assignRecordMatches(a) {
    const id = assignFilterValue('af-id');
    if (id && !String(a.id).includes(id)) return false;
    const kw = assignFilterValue('af-case').toLowerCase();
    if (kw) {
      const hay = [a.case_no, a.case_title, a.case_suite]
        .filter(Boolean).join(' ').toLowerCase();
      if (!hay.includes(kw)) return false;
    }
    const version = assignFilterValue('af-version');
    if (version && String(a.version_id) !== version) return false;
    const person = assignFilterValue('af-person');
    if (person && String(a.person_id) !== person) return false;
    const station = assignFilterValue('af-station');
    if (station !== '' && String(a.station_id || 0) !== station) return false;
    const assignedDay = assignFilterValue('af-assigned');
    if (assignedDay && fmtDay(a.assigned_at) !== assignedDay) return false;
    const dueDay = assignFilterValue('af-due');
    if (dueDay && (!a.due_at || fmtDay(a.due_at) !== dueDay)) return false;
    const stateVal = assignFilterValue('af-state');
    if (stateVal !== '' && String(a.state) !== stateVal) return false;
    return true;
  }

  function renderAssignRows() {
    const all = state.assign.records || [];
    const rows = all.filter(assignRecordMatches);
    const html = rows.map((a) =>
      '<tr><td class="num">' + a.id + '</td>' +
      '<td><button class="op-link" type="button" data-case-detail="' + a.case_id + '">' +
      esc(a.case_title || ('#' + a.case_id)) + '</button>' +
      (a.case_no ? ' <button class="op-link mono" type="button" data-case-detail="' +
        a.case_id + '">' + esc(a.case_no) + '</button>' : '') + '</td>' +
      '<td>' + esc(a.version_name || '—') + '</td>' +
      '<td>' + esc(a.person_name || '—') + '</td>' +
      '<td>' + esc(a.station_name || '—') + '</td>' +
      '<td class="mono">' + fmtDay(a.assigned_at) + '</td>' +
      '<td class="mono">' + (a.due_at ? fmtDay(a.due_at) : '—') + '</td>' +
      '<td><span class="status-tag ' + (a.state === 1 ? 'pass' : (a.state === 2 ? 'skip' : '')) +
      '">' + ASSIGN_TEXT[a.state] + '</span></td>' +
      '<td>' + (a.state === 0
        ? '<button class="op-link danger" data-cancel-assign="' + a.id + '">取消</button>'
        : '<span class="mono">—</span>') + '</td></tr>');
    $('assign-rows').innerHTML = html.length ? html.join('')
      : '<tr class="empty-row"><td colspan="9">' +
        (all.length ? '没有符合筛选条件的记录' : '该版本暂无分配记录') + '</td></tr>';
    const total = state.assign.total || all.length;
    let meta;
    if (total > all.length) {
      // 接口有条数上限：必须明确告知只加载了最新的一部分，不能静默截断。
      meta = '仅显示最新 ' + all.length + ' / 共 ' + total + ' 条';
      if (assignFiltersActive()) meta += '（筛选后 ' + rows.length + ' 条）';
    } else {
      meta = assignFiltersActive()
        ? '筛选后 ' + rows.length + ' / 共 ' + all.length + ' 条'
        : all.length + ' 条';
    }
    $('assign-meta').textContent = meta;
  }

  async function loadAssignments() {
    loadAssignBoard();
    const personId = $('assign-person').value;
    const q = new URLSearchParams();
    if (personId) q.set('person_id', personId);
    if (state.assign.versionId) q.set('version_id', String(state.assign.versionId));
    const data = await api('/api/test/assignments?' + q.toString());
    state.assign.records = data.assignments || [];
    state.assign.total = data.total != null ? data.total : state.assign.records.length;
    fillAssignFilterOptions();
    renderAssignRows();
  }

  async function submitAssignments() {
    if (!state.assign.versionId) return toast('先选择版本', true);
    const personId = Number($('assign-person').value);
    if (!personId) return toast('先选择执行人', true);
    if (!state.assign.picked.size) return toast('先勾选用例', true);
    const stationId = Number($('assign-station').value) || 0;
    const body = {
      person_id: personId,
      station_id: stationId,
      version_id: state.assign.versionId,
      case_ids: Array.from(state.assign.picked),
    };
    if ($('assign-due').value) body.due_at = $('assign-due').value;
    try {
      const preview = await api('/api/test/assignments/preview', {
        method: 'POST', body: JSON.stringify(body),
      });
      const bits = ['共 ' + preview.total + ' 条'];
      if (preview.already) bits.push(preview.already + ' 条本人已分配');
      if (preview.taken) {
        const who = (preview.taken_by || [])
          .map((x) => (x.person_name || ('#' + x.person_id)) +
            (x.station_name ? '（' + x.station_name + '）' : '') + ' ' + x.count + ' 条')
          .join('、');
        bits.push(preview.taken + ' 条已被其他人/工位待办' + (who ? '（' + who + '）' : ''));
      }
      if (preview.missing) bits.push(preview.missing + ' 条不在本版，已忽略');
      const text = bits.join('；') + '。本次将新增 ' + preview.will_assign + ' 条。确认分配？';
      if (!confirm(text)) return;
      const data = await api('/api/test/assignments', {
        method: 'POST', body: JSON.stringify(body),
      });
      const done = ['已分配 ' + (data.ids || []).length + ' 条'];
      if ((data.moved || []).length) done.push('原工位旧待办已取消 ' + data.moved.length + ' 条');
      if ((data.skipped || []).length) done.push('跳过本人重复 ' + data.skipped.length + ' 条');
      if ((data.conflicts || []).length) {
        const names = (data.conflicts || []).slice(0, 3).map((c) =>
          (c.person_name || ('#' + c.person_id)) +
          (c.station_name ? '（' + c.station_name + '）' : '')).join('、');
        done.push('跳过 ' + data.conflicts.length + ' 条已被占用' +
          (names ? '（' + names + (data.conflicts.length > 3 ? ' 等' : '') + '）' : ''));
      }
      toast(done.join('，'), (data.conflicts || []).length > 0);
      state.assign.picked.clear();
      await Promise.all([loadAssignAll(), loadAssignments()]);
    } catch (err) { toast(err.message, true); }
  }

  // ---- results ------------------------------------------------------------
  // 表头筛选：每列标题旁的小箭头打开一个悬浮筛选菜单。能复用顶栏的列
  // （日期/用例/执行人/结果）直接写顶栏控件，工位/视频/日志走独立参数，
  // 全部由服务端过滤，翻页后依然成立。
  const COL_FILTERS = {
    date: { label: '开始时间', kind: 'date' },
    q: { label: '用例', kind: 'text', placeholder: '标题 / 编号 / 备注' },
    person: { label: '执行人', kind: 'select',
              options: () => state.persons.map((p) => [String(p.id), p.name]) },
    station: { label: '工位', kind: 'select',
               options: () => state.stations.map((s) => [String(s.id), s.name]) },
    status: { label: '结果', kind: 'select', options: () => [
      ['pass', '通过'], ['fail', '失败'], ['skip', '跳过'], ['blocked', '阻塞'],
      ['duplicate', '重复'], ['running', '执行中'], ['error', '异常']] },
    video: { label: '视频', kind: 'select', options: () => [
      ['none', '无视频'], ['pending', '待上传'], ['uploaded', '已上传'],
      ['expired', '已过期'], ['deleted', '已删除'], ['discarded', '不保留']] },
    log: { label: '日志', kind: 'select', options: () => [
      ['none', '无日志'], ['pending', '待上传'], ['uploaded', '已上传'],
      ['partial', '部分上传'], ['failed', '采集失败'], ['discarded', '不保留'],
      ['expired', '已过期'], ['deleted', '已删除']] },
  };
  let colFilterCol = '';

  function colFilterValue(col) {
    if (col === 'date') return $('result-date').value;
    if (col === 'q') return $('result-q').value.trim();
    if (col === 'person') return $('result-person').value;
    if (col === 'status') return $('result-status').value;
    return state.resultFilters[col] || '';
  }

  function setColFilterValue(col, value) {
    if (col === 'date') $('result-date').value = value;
    else if (col === 'q') $('result-q').value = value;
    else if (col === 'person') $('result-person').value = value;
    else if (col === 'status') $('result-status').value = value;
    else state.resultFilters[col] = value;
  }

  function markResultFilters() {
    document.querySelectorAll('.th-filter').forEach((btn) => {
      btn.classList.toggle('on', !!colFilterValue(btn.dataset.col));
    });
  }

  function closeColFilter() {
    $('col-filter').hidden = true;
    colFilterCol = '';
  }

  function openColFilter(col, anchor) {
    const spec = COL_FILTERS[col];
    if (!spec) return;
    colFilterCol = col;
    $('cf-title').textContent = spec.label + '筛选';
    const body = $('cf-body');
    const current = colFilterValue(col);
    if (spec.kind === 'select') {
      body.innerHTML = ['<select id="cf-value">', '<option value="">全部</option>']
        .concat(spec.options().map(([value, text]) =>
          '<option value="' + esc(value) + '">' + esc(text) + '</option>'))
        .join('') + '</select>';
    } else if (spec.kind === 'date') {
      body.innerHTML = '<input type="date" id="cf-value">';
    } else {
      body.innerHTML = '<input type="text" id="cf-value" placeholder="' +
        esc(spec.placeholder || '') + '" autocomplete="off">';
    }
    const input = $('cf-value');
    input.value = current;
    const menu = $('col-filter');
    menu.hidden = false;
    const rect = anchor.getBoundingClientRect();
    const width = menu.offsetWidth;
    const height = menu.offsetHeight;
    menu.style.left = Math.max(8, Math.min(rect.left,
      window.innerWidth - width - 8)) + 'px';
    let top = rect.bottom + 4;
    if (top + height > window.innerHeight - 8) top = Math.max(8, rect.top - height - 4);
    menu.style.top = top + 'px';
    input.focus();
    if (spec.kind === 'select') {
      input.addEventListener('change', applyColFilter);
    } else {
      input.addEventListener('keydown', (event) => {
        if (event.key === 'Enter') applyColFilter();
        if (event.key === 'Escape') closeColFilter();
      });
    }
  }

  function applyColFilter() {
    if (!colFilterCol) return;
    setColFilterValue(colFilterCol, ($('cf-value').value || '').trim());
    closeColFilter();
    state.resultPage = 1;
    loadResults().catch((e) => toast(e.message, true));
  }

  function clearColFilter() {
    if (!colFilterCol) return;
    setColFilterValue(colFilterCol, '');
    closeColFilter();
    state.resultPage = 1;
    loadResults().catch((e) => toast(e.message, true));
  }

  /** 结果页的项目/版本选择器与全局范围同源（不另存一份），选中即改全局范围。 */
  function fillResultScope() {
    const project = $('result-project');
    if (!project) return;
    project.innerHTML = state.projects.map((p) =>
      '<option value="' + p.id + '">' + esc(p.name) + '</option>').join('') ||
      '<option value="">无项目</option>';
    project.value = String(state.projectId || '');
    const list = state.versions.filter((v) =>
      !state.projectId || v.project_id === state.projectId);
    $('result-version').innerHTML = list.map((v) =>
      '<option value="' + v.id + '">' + esc(v.name) +
      (v.kind === 'baseline' ? '（基线）' : '') + '</option>').join('') ||
      '<option value="">无版本</option>';
    $('result-version').value = String(state.versionId || '');
  }

  async function loadResults() {
    fillResultScope();
    const q = new URLSearchParams();
    if ($('result-date').value) q.set('date', $('result-date').value);
    if ($('result-person').value) q.set('person_id', $('result-person').value);
    if ($('result-status').value) q.set('status', $('result-status').value);
    if (state.resultFilters.station) q.set('station_id', state.resultFilters.station);
    if (state.resultFilters.video) q.set('video_state', state.resultFilters.video);
    if (state.resultFilters.log) q.set('log_state', state.resultFilters.log);
    const kw = ($('result-q').value || '').trim();
    if (kw) q.set('q', kw);
    if ($('result-kind') && $('result-kind').value) q.set('kind', $('result-kind').value);
    // 版本严格按 version_id 过滤：基线也只看基线自己的执行，不把发布版本的结果算进来。
    const version = currentVersion();
    if (version) {
      q.set('version_id', version.id);
    } else if (state.projectId) {
      q.set('project_id', state.projectId);
    }
    const project = state.projects.find((p) => p.id === state.projectId);
    $('result-scope').textContent = '范围：' + (project ? project.name : '—') + ' · ' +
      (version ? version.name : '—');
    q.set('page', String(state.resultPage));
    q.set('page_size', String(state.resultPageSize));
    const data = await api('/api/test/results?' + q.toString());
    state.results = data.results || [];
    state.resultTotal = data.total || 0;
    const pages = Math.max(1, Math.ceil(state.resultTotal / state.resultPageSize));
    if (state.resultPage > pages) {
      state.resultPage = pages;
      return loadResults();
    }
    $('result-page-info').textContent = '第 ' + state.resultPage + ' / ' + pages +
      ' 页 · 共 ' + state.resultTotal + ' 条';
    $('result-prev').disabled = state.resultPage <= 1;
    $('result-next').disabled = state.resultPage >= pages;
    const rows = state.results.map((r) => {
      let perf = '<span class="dim">无采样</span>';
      if (r.perf) {
        perf = 'FPS ' + (r.perf.fps_avg == null ? '—' : r.perf.fps_avg) +
          ' · P95 ' + (r.perf.frame_p95_ms == null ? '—' : r.perf.frame_p95_ms) + 'ms' +
          ' · 1%Low ' + (r.perf.low1_fps == null ? '—' : r.perf.low1_fps) +
          ' · P99 ' + (r.perf.p99_frame_ms == null ? '—' : r.perf.p99_frame_ms) + 'ms<br>' +
          '内存 ' + (r.perf.mem_pss_max == null ? '—' : Math.round(r.perf.mem_pss_max) + 'MB') +
          ' · 错误 ' + r.perf.errors_total;
      } else if (r.session) {
        perf = '<span class="dim">会话 ' + esc(r.session) + '</span>';
      }
      if (r.replay) {
        perf += '<div><a class="op-link" href="' + esc(r.replay) +
          '" target="_blank">看板回放</a></div>';
      }
      let video = '<span class="mono">—</span>';
      if (r.video) {
        video = '<button class="op-link" data-play="' + esc(r.video) + '">播放</button>' +
          '<div class="mono">' + fmtSize(r.uploaded_bytes) + '</div>' +
          '<div><button class="op-link danger" data-video-del="' + r.run_id +
          '">删除</button></div>';
      } else if (r.video_state === 'pending') {
        video = '<span class="status-tag running">待上传</span>';
      } else if (r.video_state === 'expired') {
        video = '<span class="status-tag expired">已过期</span>';
      } else if (r.video_state === 'deleted') {
        video = '<span class="status-tag expired">已删除</span>';
      } else if (r.video_state === 'discarded') {
        video = '<span class="status-tag expired" title="只有 fail 保留录像">不保留</span>';
      }
      if (r.recording) {
        video += '<div class="mono">' + (r.recording.unknown
          ? '归属未知' : '归属 ' + esc(r.recording.user_name || '')) +
          (r.recording.cross_session ? ' · 跨会话' : '') + '</div>';
      }
      return '<tr><td class="mono">' + fmtTime(r.started_at) + '</td>' +
        '<td><button class="op-link case-link" data-case="' + r.case.id + '" ' +
        'title="查看用例完整字段">' + esc(r.case.title || ('#' + r.case.id)) +
        '</button>' +
        (r.kind === 'regression' ? ' <span class="status-tag fail">回归</span>' : '') +
        (r.case.suite ? '<div class="mono">' + esc(r.case.suite) + '</div>' : '') +
        (r.match && r.match.field === 'note'
          ? '<div class="match-hint">备注命中：' + esc(r.match.text) + '</div>' : '') + '</td>' +
        '<td>' + esc(moduleText(r.case)) + '</td>' +
        '<td class="mono">' + esc(r.case.case_no || '—') + '</td>' +
        '<td>' + esc(r.person || '—') + '</td>' +
        '<td>' + esc(r.station || '—') +
        '<div class="mono">录制手机 · ' +
        (r.recorder ? esc(r.recorder.name || '未记录') + (r.recorder.online ? '' : '（离线）')
                    : '未记录') + '</div></td>' +
        '<td><span class="status-tag ' + r.status + '">' +
        (STATUS_TEXT[r.status] || r.status) + '</span>' +
        (r.block_type ? '<div class="mono">阻塞：' +
          esc(BLOCK_TEXT[r.block_type] || r.block_type) + '</div>' : '') +
        (r.skip_reason ? '<div class="mono">暂缓：' + esc(r.skip_reason) + '</div>' : '') +
        noteCell(r) + '</td>' +
        '<td>' + bugCell(r) + '</td>' +
        '<td>' + dupBugCell(r) + '</td>' +
        '<td class="num">' + (r.duration_s == null ? '—' : r.duration_s + 's') + '</td>' +
        '<td class="num">' + attemptCell(r) + '</td>' +
        '<td class="perf-cell">' + perf + '</td>' +
        '<td>' + video + '</td>' +
        '<td>' + logCell(r) + '</td>' +
        '<td><button class="op-link" data-package="' + r.run_id + '">打包</button>' +
        '<div><button class="op-link" data-reveal="' + r.run_id + '">打开文件夹</button></div>' +
        '<div><button class="op-link" data-new-bug-run="' + r.run_id + '">提缺陷</button></div>' +
        (state.role !== 'tester'
          ? '<div><button class="op-link" data-evidence="' + r.run_id + '">' +
            (r.evidence_pin ? '★ 取消证据' : '标证据') + '</button></div>' : '') +
        '</td>' +
        '</tr>';
    });
    $('result-rows').innerHTML = rows.length ? rows.join('')
      : '<tr class="empty-row"><td colspan="15">该条件下没有执行记录</td></tr>';
    $('result-meta').textContent = '共 ' + (data.total || 0) + ' 条' +
      (data.latest ? '（每人每用例只显示最新一次，看历史可查复测）' : '');
    markResultFilters();
  }

  // 证据标记：置上后该次执行的打点/日志/录像永久保留，自动清理跳过。
  async function toggleEvidence(runId) {
    const row = (state.results || []).find((r) => r.run_id === runId) || {};
    const pin = !Number(row.evidence_pin || 0);
    await api('/api/test/runs/' + encodeURIComponent(runId) + '/evidence', {
      method: 'PUT', body: JSON.stringify({ pin: pin }),
    });
    toast(pin ? '已标记为证据，永久保留' : '已取消证据标记');
    await loadResults();
  }

  // 重复 bug 关联的缺陷编号：只有 duplicate 才有，可点开原缺陷详情。
  function dupBugCell(r) {
    if (!r.dup_bug_no) return '<span class="dim">—</span>';
    return '<button class="op-link mono" data-dup-bug="' + (r.dup_bug_id || 0) +
      '">' + esc(r.dup_bug_no) + '</button>';
  }

  // 缺陷列：失败必须有缺陷，历史数据可能为空，这里如实显示。
  function bugCell(r) {
    const n = Number(r.bug_count || 0);
    if (n > 0) {
      return '<button class="op-link" data-run-bugs="' + esc(r.run_id) + '">' +
        n + ' 条缺陷</button>';
    }
    if (r.status === 'fail') {
      return '<span class="status-tag fail" title="该记录早于缺陷强拦规则">未关联</span>';
    }
    return '<span class="dim">—</span>';
  }

  // 执行端结单时填的备注（runs.note）。接口一直有返回，页面以前没渲染。
  function noteCell(r) {
    const note = String(r.note == null ? '' : r.note).trim();
    if (!note) return '';
    return '<div class="note-text" title="' + esc(note) + '">备注：' + esc(note) + '</div>';
  }

  // “第 N/M 次”：同一个人复测多次才有 M>1，可点开看历史。
  function attemptCell(r) {
    const times = '1 次';
    if (!r.attempts || r.attempts <= 1) return times;
    return '第 ' + r.attempt + '/' + r.attempts + ' 次' +
      (r.is_latest ? ' <span class="status-tag pass">最新</span>' : '') +
      '<div><button class="op-link" data-history="' + r.case.id + '">看历史</button></div>';
  }

  // 日志列：默认关闭时后端只回 state=none，这里显示“无日志”，不造链接。
  const LOG_STATE_TEXT = {
    none: '无日志', pending: '待上传', uploaded: '已上传', partial: '部分上传',
    failed: '采集失败', expired: '已过期', deleted: '已删除', discarded: '不保留',
  };
  const VIDEO_TEXT = {
    none: '无录像', pending: '待上传', uploaded: '已上传',
    expired: '已过期', deleted: '已删除', discarded: '不保留',
  };

  function logCell(r) {
    const logs = r.logs || {};
    const state = logs.state || 'none';
    if (state === 'uploaded' || state === 'partial') {
      const segs = logs.segments || 0;
      const text = (state === 'partial' ? '部分 · ' : '') + segs + ' 段 · ' +
        fmtSize(logs.bytes);
      if ((logs.segments_detail || []).length) {
        return '<button class="op-link" data-logs="' + esc(r.run_id) + '">查看日志</button>' +
          '<div class="mono">' + esc(text) + '</div>';
      }
      return '<span class="mono">' + esc(text) + '</span>';
    }
    if (state === 'pending') return '<span class="status-tag running">待上传</span>';
    if (state === 'failed') {
      return '<span class="status-tag fail" title="' +
        esc(logs.error || '采集端没有上报原因') + '">采集失败</span>';
    }
    if (state === 'discarded') {
      return '<span class="status-tag expired" title="按口径：通过的用例不保留日志">不保留</span>';
    }
    if (state === 'expired') return '<span class="status-tag expired">已过期</span>';
    if (state === 'deleted') return '<span class="status-tag expired">已删除</span>';
    return '<span class="dim">无日志</span>';
  }

  async function openHistory(caseId) {
    const data = await api('/api/test/results/history?case_id=' + caseId + '&page_size=100');
    const info = data.case || {};
    state.historyResults = data.results || [];
    state.logCaseId = caseId;
    const head = [info.case_no, info.title].filter(Boolean).join(' ');
    $('history-title').textContent = '执行历史 · ' + (head || ('#' + caseId));
    const rows = (data.results || []).map((r) => {
      const play = r.video
        ? '<button class="op-link" data-play="' + esc(r.video) + '">播放</button>' +
          '<div><button class="op-link danger" data-video-del="' + r.run_id +
          '">删除</button></div>'
        : (r.video_state === 'deleted'
          ? '<span class="status-tag expired">已删除</span>'
          : '<span class="mono">—</span>');
      return '<tr><td class="num">第 ' + (r.attempt || 1) + ' 次' +
        (r.is_latest ? ' <span class="status-tag pass">最新</span>' : '') + '</td>' +
        '<td class="mono">' + fmtTime(r.started_at) + '</td>' +
        '<td>' + esc(r.person || '—') + '</td>' +
        '<td>' + esc(r.station || '—') +
        '<div class="mono">录制手机 · ' +
        (r.recorder ? esc(r.recorder.name || '未记录') + (r.recorder.online ? '' : '（离线）')
                    : '未记录') + '</div></td>' +
        '<td><span class="status-tag ' + r.status + '">' +
        (STATUS_TEXT[r.status] || r.status) + '</span>' + noteCell(r) + '</td>' +
        '<td class="num">' + (r.duration_s == null ? '—' : r.duration_s + 's') + '</td>' +
        '<td>' + play + '</td>' +
        '<td>' + logCell(r) + '</td></tr>';
    });
    $('history-rows').innerHTML = rows.length ? rows.join('')
      : '<tr class="empty-row"><td colspan="8">这条用例还没有执行记录</td></tr>';
    $('history-modal').hidden = false;
  }

  // 结果页点用例名：只读展示用例的全部字段（数据取单条用例接口）。
  const CASE_PRIORITY_TEXT = { 1: 'P1 · 高', 2: 'P2 · 中', 3: 'P3 · 低' };

  async function openCaseDetail(caseId) {
    const data = await api('/api/test/cases/' + caseId);
    const c = data.case || data;
    const steps = Array.isArray(c.steps)
      ? c.steps : String(c.steps || '').split('\n').filter(Boolean);
    $('case-view-title').textContent = c.title || ('用例 #' + caseId);
    const meta = [
      c.case_no ? '编号 ' + c.case_no : '',
      '优先级 ' + (CASE_PRIORITY_TEXT[c.priority] || ('P' + (c.priority || '?'))),
      (c.case_type_raw || c.case_type) ? '类型 ' + (c.case_type_raw || c.case_type) : '',
      [c.module_l1, c.module_l2, c.module_l3].filter(Boolean).length
        ? '模块 ' + [c.module_l1, c.module_l2, c.module_l3].filter(Boolean).join(' / ')
        : '',
      c.enabled === 0 ? '已停用' : '',
    ].filter(Boolean);
    $('case-view-sub').textContent = meta.join(' · ') || '—';
    const blocks = [];
    const block = (label, html) => {
      if (!html) return;
      blocks.push('<div class="case-field"><label>' + esc(label) + '</label><div>' +
        html + '</div></div>');
    };
    block('分组', esc(c.suite));
    block('测试项', esc(c.test_item));
    block('设计方法', esc(c.design_method));
    block('前置条件', esc(c.precondition));
    block('步骤', steps.length
      ? '<ol class="case-steps">' + steps.map((s) => '<li>' + esc(s) + '</li>').join('') + '</ol>'
      : '');
    block('预期结果', esc(c.expected));
    block('覆盖点', esc(c.coverage));
    block('正文动作', esc(c.body_action));
    block('测试数据', esc(c.test_data));
    block('需求引用', esc(c.requirement_ref));
    block('重叠引用', esc(c.overlap_refs));
    $('case-view-body').innerHTML = blocks.length ? blocks.join('')
      : '<p class="hint">这条用例没有更多字段。</p>';
    $('case-view-modal').hidden = false;
  }

  // 手动删除一次执行的整组视频（长时间挂机的大文件，确认无用后清掉）。
  async function deleteRunVideo(runId) {
    const run = findRun(runId);
    const size = run && run.uploaded_bytes ? fmtSize(run.uploaded_bytes) : '';
    if (!confirm('删除该次执行的视频' + (size ? '（' + size + '）' : '') +
        '？该 run 的全部分段会一起删除，不可恢复。')) return;
    try {
      const res = await api('/api/test/runs/' + encodeURIComponent(runId) + '/video',
        { method: 'DELETE' });
      toast('视频已删除' + (res && res.bytes ? '，释放 ' + fmtSize(res.bytes) : ''));
      const historyOpen = !$('history-modal').hidden;
      await loadResults();
      if (historyOpen && state.logCaseId) await openHistory(state.logCaseId);
    } catch (e) {
      toast(e.message, true);
    }
  }

  function findRun(runId) {
    return (state.results || []).find((r) => r.run_id === runId) ||
      (state.historyResults || []).find((r) => r.run_id === runId) || null;
  }

  function withToken(url) {
    if (!TOKEN) return url;
    return url + (url.includes('?') ? '&' : '?') + 'token=' + encodeURIComponent(TOKEN);
  }

  // 结果页「打包」用的回放快照：直接取回放数据在 Canvas 上重绘，
  // 不依赖打开另一个页面，曲线和关键读数都能落在图里。
  // 上下两个面板、每面板两条线，避免四条线挤在同一个坐标系里。
  async function replaySnapshot(run) {
    if (!run || !run.session) return '';
    let data = null;
    try {
      data = await api('/api/test/history/' + encodeURIComponent(run.session));
    } catch (err) {
      return '';
    }
    const samples = ((data && data.samples) || []).filter((s) => Number.isFinite(Number(s.fps)));
    if (!samples.length) return '';
    const W = 1200;
    const H = 880;
    const canvas = document.createElement('canvas');
    canvas.width = W;
    canvas.height = H;
    const g = canvas.getContext('2d');
    g.fillStyle = '#ffffff';
    g.fillRect(0, 0, W, H);

    const c = run.case || {};
    g.fillStyle = '#0f172a';
    g.font = '600 24px "Microsoft YaHei", sans-serif';
    g.fillText((c.case_no ? c.case_no + '  ' : '') + (c.title || ''), 40, 46);
    g.fillStyle = '#475569';
    g.font = '14px "Microsoft YaHei", sans-serif';
    const span = fmtTime(samples[0].ts) + ' — ' + fmtTime(samples[samples.length - 1].ts);
    g.fillText('run ' + run.run_id + ' · ' + (run.person || '—') + ' / ' +
      (run.station || '—') + ' · ' + (run.device || '—') + ' · ' + span, 40, 74);
    g.fillText('回放曲线快照 · ' + samples.length + ' 个采样点 · 状态 ' +
      (STATUS_TEXT[run.status] || run.status), 40, 96);

    const num = (s, key) => {
      const v = Number(s[key]);
      return Number.isFinite(v) ? v : null;
    };
    const col = (key) => samples.map((s) => num(s, key));
    const vals = (arr) => arr.filter((v) => v !== null);
    const avg = (arr) => {
      const list = vals(arr);
      return list.length ? list.reduce((a, b) => a + b, 0) / list.length : null;
    };
    const high = (arr) => {
      const list = vals(arr);
      return list.length ? Math.max.apply(null, list) : null;
    };
    const low = (arr) => {
      const list = vals(arr);
      return list.length ? Math.min.apply(null, list) : null;
    };
    const pct = (v) => (v === null ? '—' : v.toFixed(1) + '%');
    const one = (v) => (v === null ? '—' : v.toFixed(1));

    const fpsSeries = col('fps');
    const pssSeries = col('mem_pss_mb');
    const cpuSeries = col('cpu_app');
    // 内存占用率：有设备总内存就算 PSS/总内存；历史 run 没采到总内存时，
    // 用 PSS/(PSS+MemAvailable) 估算，并在图例与读数里写明。
    const memRate = samples.map((s) => {
      const pss = num(s, 'mem_pss_mb');
      if (pss === null) return null;
      const total = num(s, 'mem_total_mb');
      if (total) return pss / total * 100;
      const avail = num(s, 'mem_avail_mb');
      return avail === null ? null : pss / (pss + avail) * 100;
    });
    const rateEstimated = !samples.some((s) => num(s, 'mem_total_mb'));

    const t0 = Number(samples[0].ts);
    const t1 = Number(samples[samples.length - 1].ts) || (t0 + 1);
    const events = (data && data.events) || [];
    const niceMax = (list, floor, step) =>
      Math.max(floor, Math.ceil(Math.max.apply(null, vals(list).concat([1])) / step) * step);
    const xOf = (box, ts) => box.x + (Number(ts) - t0) / Math.max(1, t1 - t0) * box.w;
    const yOf = (box, value, max) => box.y + box.h - Math.min(1, value / max) * box.h;

    const drawPanel = (box, title, left, right) => {
      g.fillStyle = '#0f172a';
      g.font = '600 15px "Microsoft YaHei", sans-serif';
      g.fillText(title, box.x, box.y - 16);
      g.font = '12px "Microsoft YaHei", sans-serif';
      let lx = box.x + 220;
      [[left, '左轴'], [right, '右轴']].forEach(([axis, side]) => {
        const text = axis.label + '（' + side + '）';
        g.fillStyle = axis.color;
        g.fillRect(lx, box.y - 26, 10, 10);
        g.fillStyle = '#334155';
        g.fillText(text, lx + 15, box.y - 17);
        lx += 15 + g.measureText(text).width + 18;
      });
      for (let i = 0; i <= 5; i += 1) {
        const y = box.y + (box.h / 5) * i;
        g.strokeStyle = '#e2e8f0';
        g.lineWidth = 1;
        g.beginPath();
        g.moveTo(box.x, y);
        g.lineTo(box.x + box.w, y);
        g.stroke();
        g.fillStyle = left.color;
        g.fillText(String(Math.round(left.max - (left.max / 5) * i)) + left.unit,
          box.x - 46, y + 4);
        g.fillStyle = right.color;
        g.fillText(String(Math.round(right.max - (right.max / 5) * i)) + right.unit,
          box.x + box.w + 8, y + 4);
      }
      for (let i = 0; i <= 4; i += 1) {
        const x = box.x + (box.w / 4) * i;
        g.strokeStyle = '#f1f5f9';
        g.beginPath();
        g.moveTo(x, box.y);
        g.lineTo(x, box.y + box.h);
        g.stroke();
        g.fillStyle = '#64748b';
        g.fillText(Math.round((t1 - t0) * (i / 4)) + 's', x - 10, box.y + box.h + 18);
      }
      events.forEach((ev) => {
        const x = xOf(box, ev.ts);
        if (x < box.x || x > box.x + box.w) return;
        g.strokeStyle = '#cbd5e1';
        g.setLineDash([4, 4]);
        g.beginPath();
        g.moveTo(x, box.y);
        g.lineTo(x, box.y + box.h);
        g.stroke();
        g.setLineDash([]);
      });
      const drawLine = (series, axis) => {
        g.beginPath();
        let started = false;
        series.forEach((v, i) => {
          if (v === null) return;
          const x = xOf(box, samples[i].ts);
          const y = yOf(box, v, axis.max);
          if (!started) {
            g.moveTo(x, y);
            started = true;
          } else {
            g.lineTo(x, y);
          }
        });
        g.strokeStyle = axis.color;
        g.lineWidth = 2;
        g.stroke();
        if (!vals(series).length) {
          g.fillStyle = '#94a3b8';
          g.font = '14px "Microsoft YaHei", sans-serif';
          g.fillText('无 ' + axis.label + ' 采样', box.x + box.w / 2 - 54, box.y + box.h / 2);
          g.font = '12px "Microsoft YaHei", sans-serif';
        }
      };
      drawLine(left.series, left);
      drawLine(right.series, right);
    };

    drawPanel({ x: 96, y: 150, w: 1000, h: 300 },
      '帧率与内存（绝对值）',
      { label: 'FPS', unit: '', color: '#2563eb', series: fpsSeries,
        max: niceMax(fpsSeries, 60, 10) },
      { label: '内存 PSS', unit: 'MB', color: '#f59e0b', series: pssSeries,
        max: niceMax(pssSeries, 100, 100) });
    drawPanel({ x: 96, y: 530, w: 1000, h: 250 },
      'CPU 与内存占用率（百分比）',
      { label: 'CPU 应用', unit: '%', color: '#dc2626', series: cpuSeries,
        max: niceMax(cpuSeries, 100, 20) },
      { label: '内存占用率' + (rateEstimated ? '（估算）' : ''), unit: '%',
        color: '#16a34a', series: memRate, max: 100 });

    g.font = '15px "Microsoft YaHei", sans-serif';
    g.fillStyle = '#334155';
    g.fillText('FPS 平均 ' + one(avg(fpsSeries)) + ' · 最低 ' + one(low(fpsSeries)) +
      ' · 帧耗时 P95 ' + one(high(col('frame_p95_ms'))) + 'ms' +
      ' · 内存 PSS 峰值 ' + one(high(pssSeries)) + 'MB', 40, 822);
    g.fillText('CPU 平均 ' + pct(avg(cpuSeries)) + ' · 峰值 ' + pct(high(cpuSeries)) +
      ' · 内存占用率 平均 ' + pct(avg(memRate)) + ' · 峰值 ' + pct(high(memRate)) +
      (rateEstimated ? '（估算：PSS/(PSS+可用内存)）' : '（PSS/设备总内存）'), 40, 848);
    g.fillStyle = '#94a3b8';
    g.font = '12px "Microsoft YaHei", sans-serif';
    g.fillText('由 PerfBox 结果页自动生成 · ' + new Date().toLocaleString(), 40, 870);
    return canvas.toDataURL('image/png').split(',')[1];
  }

  async function packageRun(runId, btn) {
    if (state.packaging.has(runId)) return;
    state.packaging.add(runId);
    const label = btn ? btn.textContent : '';
    if (btn) {
      btn.disabled = true;
      btn.textContent = '打包中…';
    }
    try {
      const run = findRun(runId);
      const screenshot = await replaySnapshot(run);
      const res = await api('/api/test/runs/' + encodeURIComponent(runId) + '/package', {
        method: 'POST',
        body: JSON.stringify({ screenshot }),
      });
      state.packages[runId] = res.path;
      toast('已打包 ' + res.name + '（' + fmtSize(res.bytes) + '）');
    } catch (err) {
      toast(err.message, true);
    } finally {
      state.packaging.delete(runId);
      if (btn) {
        btn.disabled = false;
        btn.textContent = label || '打包';
      }
    }
  }

  function triggerPackageDownload(url, name) {
    if (!url) return;
    const a = document.createElement('a');
    a.href = url;
    if (name) a.download = name;
    document.body.appendChild(a);
    a.click();
    a.remove();
  }

  function renderBugPackageParts(parts) {
    const box = $('bm-package-parts');
    if (!box) return;
    box.hidden = false;
    box.innerHTML = '<div class="hint">共 ' + parts.length +
      ' 个分包，每个不超过 140MB；正在自动下载。浏览器若提示“允许下载多个文件”请点允许；若被拦截，请点下面的“下载”逐个保存。</div>' +
      parts.map((part) =>
        '<div style="display:flex;gap:10px;align-items:center;margin:5px 0">' +
        '<span class="mono">' + esc(part.name) + '</span>' +
        '<span class="dim">' + fmtSize(part.bytes) + '</span>' +
        '<a class="op-link" href="' + esc(part.download_url) +
        '" download="' + esc(part.name) + '">下载</a></div>'
      ).join('');
  }

  async function packageBug(bugId, btn) {
    if (state.bugPackaging.has(bugId)) return;
    state.bugPackaging.add(bugId);
    const label = btn ? btn.textContent : '';
    if (btn) {
      btn.disabled = true;
      btn.textContent = '打包中…';
    }
    const partsBox = $('bm-package-parts');
    if (partsBox) {
      partsBox.hidden = true;
      partsBox.innerHTML = '';
    }
    try {
      const res = await api('/api/test/bugs/' + encodeURIComponent(bugId) + '/package', {
        method: 'POST',
      });
      if (res.split) {
        renderBugPackageParts(res.parts || []);
        toast('已拆成 ' + res.package_count + ' 个包，开始自动下载…');
        (res.parts || []).forEach((part, index) => {
          setTimeout(() => triggerPackageDownload(part.download_url, part.name),
            600 + index * 1500);
        });
        return;
      }
      toast('已打包 ' + res.name + '（' + fmtSize(res.bytes) + '），开始下载…');
      triggerPackageDownload(res.download_url ||
        ('/api/test/bugs/' + encodeURIComponent(bugId) + '/package/download'),
        res.name || '');
    } catch (err) {
      toast(err.message, true);
    } finally {
      state.bugPackaging.delete(bugId);
      if (btn) {
        btn.disabled = false;
        btn.textContent = label || '打包下载';
      }
    }
  }

  async function revealPackage(runId) {
    try {
      const res = await api('/api/test/runs/' + encodeURIComponent(runId) + '/reveal',
        { method: 'POST' });
      toast(res.message || '已打开文件夹');
    } catch (err) {
      toast(err.message, true);
    }
  }


  // 日志弹层：段表 + 在线解压查看 + 下载 + 整组删除。
  function openLogs(runId) {
    const run = findRun(runId);
    if (!run) return;
    const logs = run.logs || {};
    const title = (run.case && run.case.title) || ('#' + (run.case && run.case.id));
    $('log-title').textContent = 'run 日志 · ' + title;
    $('log-meta').textContent = 'run ' + runId + ' · ' +
      (LOG_STATE_TEXT[logs.state] || logs.state) +
      (logs.error ? '（' + logs.error + '）' : '') +
      ' · ' + (logs.segments || 0) + ' 段 · ' + fmtSize(logs.bytes) +
      ' · 工位 ' + (run.station || '—') + ' · 设备 ' + (run.device || '—');
    const detail = logs.segments_detail || [];
    const rows = detail.map((seg) => {
      const actions = '<button class="op-link" data-log-open="' + esc(seg.url) +
        '">查看</button> <button class="op-link" data-log-dl="' + esc(seg.url) +
        '">下载</button>';
      return '<tr><td class="num">第 ' + seg.seg + ' 段</td>' +
        '<td class="mono">' + esc(seg.pkg || '—') + '</td>' +
        '<td class="num">' + fmtSize(seg.bytes) + '</td>' +
        '<td class="num">' + (seg.lines || 0) + '</td>' +
        '<td class="mono">' + esc((seg.started_at || '—') + ' ~ ' + (seg.ended_at || '—')) +
        '</td><td>' + actions + '</td></tr>';
    });
    $('log-rows').innerHTML = rows.length ? rows.join('')
      : '<tr class="empty-row"><td colspan="6">' +
        (logs.state === 'discarded'
          ? '该次执行结果为 pass：按「只保留 fail 日志」口径，日志已在结单时丢弃。'
          : '没有已上传的日志段：' + esc(LOG_STATE_TEXT[logs.state] || logs.state || '无日志')) +
        '</td></tr>';
    $('log-view').hidden = true;
    $('log-view').textContent = '';
    $('log-delete').dataset.run = runId;
    $('log-delete').hidden = !detail.length;
    $('log-modal').hidden = false;
  }

  // ---- persons / stations -------------------------------------------------
  function renderPersons() {
    const rows = state.persons.map((p) =>
      '<tr><td class="num">' + p.id + '</td><td>' + esc(p.name) + '</td>' +
      '<td class="mono">' + esc(p.code || '—') + '</td>' +
      '<td><span class="status-tag ' + (p.active ? 'pass' : 'expired') + '">' +
      (p.active ? '在职' : '停用') + '</span></td>' +
      '<td><button class="op-link" data-toggle-person="' + p.id + '" data-active="' +
      (p.active ? 1 : 0) + '">' + (p.active ? '停用' : '恢复') + '</button></td></tr>');
    $('person-rows').innerHTML = rows.length ? rows.join('')
      : '<tr class="empty-row"><td colspan="5">暂无人员</td></tr>';
    $('person-meta').textContent = state.persons.length + ' 人';
  }

  // ---- connection overview ------------------------------------------------
  const CONN_KIND_TEXT = { agent: '采集端', app: '执行 App', recorder: '录制手机' };
  const CONN_ADVICE = {
    agent: '意味着这台工位不会再上报性能数据和日志。去执行机打开或重启「PerfBox 执行端」，' +
      '核对里面的服务器地址和令牌跟这里一致；连上后 10 秒内自己变绿。',
    app: '意味着这台工位现在接不了单、也回传不了结果。确认手机在执行工位、App 在前台且已解锁；' +
      'App 被系统冻结，或这个版本的 App 没有上报工位身份/心跳，也会长这样——去那台机器重新打开 App 再刷新一次。',
    recorder: '意味着这台工位录不了像。去录制工位那台手机打开「PerfBox 录制端」并保持前台；' +
      '录制端只看 WebSocket 连接在不在，断线就是离线，不靠心跳时间推断。',
  };

  function connWhen(part) {
    if (part.online) return '刚刚还在';
    if (part.never) return '从未连上';
    const s = part.ago_s || 0;
    if (s < 60) return s + ' 秒前还在';
    if (s < 3600) return Math.floor(s / 60) + ' 分钟前还在';
    if (s < 86400) return Math.floor(s / 3600) + ' 小时前还在';
    return Math.floor(s / 86400) + ' 天前还在';
  }

  function appPersonText(part) {
    if (part.person_name) return part.person_name;
    if (part.person_recorded) return '未记录';
    return part.never ? '未记录' : '未选人员';
  }

  // 采集端那一格要能看出是哪台机器：机器名来自执行端上报的 agent_id，
  // 括号里是服务端看到的来源 IP。都没上报就写「未上报」，不编。
  function agentLinks(part) {
    return (part.links || []).filter((l) => l && (l.agent_id || l.remote || l.online));
  }

  function agentWho(part) {
    const list = agentLinks(part);
    if (!list.length) return '未上报';
    const out = [];
    list.forEach((l) => {
      const text = (!l.agent_id && !l.remote) ? '未上报'
        : (l.agent_id || '未上报机器名') + (l.remote ? '（' + l.remote + '）' : '');
      if (out.indexOf(text) < 0) out.push(text);
    });
    return out.join('、');
  }

  function agentTitle(part) {
    const list = agentLinks(part);
    if (!list.length) return '这台设备还没有采集端连上来，机器名和 IP 都不知道';
    const lines = list.map((l) => (l.agent_id || '未上报机器名') + ' · ' +
      (l.remote || 'IP 未上报') + (l.online ? '（已连接）' : '（上一次连入）'));
    if (!part.online) lines.push('现在没有连接，IP 是上一次连入时的来源地址');
    if (list.length > 1) lines.push('这台设备同时有 ' + list.length + ' 个采集端连接');
    return lines.join('\n');
  }

  function agentLastText(part) {
    if (part.online) return '';
    if (!agentLinks(part).some((l) => l.agent_id || l.remote)) {
      return ' 这台设备还没有任何采集端连过，机器名和 IP 都没有记录。';
    }
    return ' 这台设备上次是从 ' + agentWho(part) + ' 连进来的。';
  }

  function connCell(kind, part, sid) {
    const when = kind === 'app' && part.online ? '在线' : connWhen(part);
    let lead = '';
    if (kind === 'agent') {
      lead = '采集端 · ' + agentWho(part) + ' ';
    } else if (kind === 'app') {
      lead = '执行 App · ' + appPersonText(part) + ' ';
    } else if (kind === 'recorder' && (part.name || part.model || part.station_name)) {
      const where = part.station_name ? '（' + part.station_name + '）'
        : (part.station_id ? '' : '（可跨工位）');
      lead = '录制手机 · ' + (part.name || part.model) + where + ' ';
    }
    const tip = kind === 'agent' ? ' title="' + esc(agentTitle(part)) + '"' : '';
    const inner = '<span class="conn-cell"><span class="conn-dot ' +
      (part.online ? 'on' : 'off') + '"></span><span class="conn-when ' +
      (part.online ? 'on' : 'off') + '">' + esc(lead + when) + '</span></span>';
    if (part.online) return '<td' + tip + '>' + inner + '</td>';
    return '<td><button class="conn-hint"' + tip + ' data-conn-detail="' + sid +
      '" data-conn-kind="' + kind + '">' + inner + '</button></td>';
  }

  function renderConnLegend(rules) {
    if (!rules) return;
    const sec = rules.app_online_seconds;
    $('conn-legend').innerHTML =
      '<span class="rule"><b>判定口径：</b>执行 App —— ' + esc(sec) +
      ' 秒内有过一次工位心跳算在线，超过 ' + esc(sec) + ' 秒算离线（心跳单独落库，' +
      '旧版 App 的接口请求记为兼容心跳）；' +
      '采集端、录制端 —— WebSocket 连接在就算在线，不看心跳时间。</span>' +
      '<span class="rule"><b>“多久前还在”：</b>在线显示「刚刚还在」，离线显示最后一次连上的时间差；' +
      '红灯那一格可以点开，会说明这意味着什么、该去那台机器做什么。</span>' +
      '<span class="rule"><b>采集端是哪台机器：</b>先写执行端上报的机器名（agent_id），' +
      '括号里是服务端看到的来源 IP；同一台设备有多条采集端连接时全部列出，' +
      '两者都没上报就写「未上报」，不猜。</span>' +
      '<span class="rule"><b>可能误判：</b>执行 App 被系统冻结，或这个版本的 App 没上报工位身份' +
      '（请求头 ' + esc(rules.app_station_header || 'X-PerfBox-Station') +
      '），也会显示离线。</span>' +
      '<span class="rule"><b>执行 App · 人员：</b>App 用请求头 ' +
      esc(rules.app_person_header || 'X-PerfBox-Person') +
      '（或参数 person_id）上报当前测试员，按人员表取名字；没上报显示「未选人员」，' +
      '从没上报过人员的历史数据显示「未记录」。</span>';
  }

  function renderConnections() {
    const data = state.conn;
    if (!data) {
      $('conn-rows').innerHTML = '<tr class="empty-row"><td colspan="5">连接状态加载中…</td></tr>';
      return;
    }
    const rows = [];
    (data.rows || []).forEach((r) => {
      rows.push('<tr><td>' + esc(r.name) + '</td>' +
        '<td class="mono">' + esc(r.device) + '</td>' +
        connCell('agent', r.agent, r.station_id) +
        connCell('app', r.app, r.station_id) +
        connCell('recorder', r.recorder, r.station_id) + '</tr>');
      const openKey = r.station_id + ':';
      if (state.connOpen.indexOf(openKey) === 0) {
        const kind = state.connOpen.slice(openKey.length);
        rows.push('<tr class="conn-detail"><td colspan="5"><b>' + esc(r.name) + ' · ' +
          esc(CONN_KIND_TEXT[kind] || kind) + ' 为什么是红的：</b>' +
          esc(CONN_ADVICE[kind] || '') +
          esc(kind === 'agent' ? agentLastText(r.agent) : '') + '</td></tr>');
      }
    });
    $('conn-rows').innerHTML = rows.length ? rows.join('')
      : '<tr class="empty-row"><td colspan="5">还没有工位</td></tr>';
    const all = data.rows || [];
    let green = 0;
    all.forEach((r) => [r.agent, r.app, r.recorder].forEach((p) => { if (p.online) green += 1; }));
    const total = all.length * 3;
    $('conn-meta').textContent = green + '/' + total + ' 路在线' +
      (green === total ? ' · 全部正常' : ' · 红灯先点开看原因');
  }

  async function loadConnections() {
    const data = await api('/api/test/connections');
    state.conn = data;
    renderConnLegend(data.rules);
    renderConnections();
  }

  // ---- 首页：车间地图 ------------------------------------------------------
  const HOME_LAMP_TEXT = { agent: '采集盒子', app: '执行 App', recorder: '录制手机' };
  const HOME_ORDER = { running: 0, recording: 0, error: 1, idle: 2, offline: 3 };
  const RESULT_TEXT = { pass: '通过', fail: '失败', skip: '跳过', blocked: '阻塞',
    duplicate: '重复', running: '执行中', error: '异常', cancelled: '已作废' };

  const fmtDur = (sec) => {
    const s = Math.max(0, Math.floor(sec || 0));
    if (s < 60) return s + ' 秒';
    if (s < 3600) return Math.floor(s / 60) + ' 分 ' + String(s % 60).padStart(2, '0') + ' 秒';
    return Math.floor(s / 3600) + ' 小时 ' + Math.floor((s % 3600) / 60) + ' 分';
  };
  const tail4 = (text) => (text ? String(text).slice(-4) : '未记录');
  const todayStr = () => {
    const d = new Date();
    return d.getFullYear() + '-' + String(d.getMonth() + 1).padStart(2, '0') + '-' +
      String(d.getDate()).padStart(2, '0');
  };

  function lampText(kind, part, extra) {
    if (part.online) return extra || '在线';
    if (part.never) return '从没连上';
    return connWhen(part).replace('还在', '');
  }

  // 采集盒子的灯只比对“工位绑定的那台设备”。它没连时，把绑定的序列号和
  // 当前真正在线的序列号一起摆出来，让人一眼看出是绑错了还是设备没开工。
  function agentMissText(row) {
    const bound = row.device || '未记录设备';
    const online = (row.online_devices || []).filter((d) => d && d !== row.device);
    return '工位绑的设备 ' + bound + ' 没连；' +
      (online.length ? '现在在线的是 ' + online.join('、') : '现在没有采集端在线');
  }

  function homeLamp(kind, part, value, titleText) {
    const cls = part.online ? 'on' : 'off';
    const text = value || lampText(kind, part);
    const status = part.online ? '在线' : (part.never ? '从来没有连上过' : connWhen(part));
    const title = HOME_LAMP_TEXT[kind] + '：' + (titleText || status);
    return '<span class="lamp ' + cls + '" title="' + esc(title) + '">' +
      '<i></i><b>' + esc(HOME_LAMP_TEXT[kind]) + '</b><em>' + esc(text) + '</em></span>';
  }

  const fmtWhen = (ts) => {
    if (!ts) return '';
    const d = new Date(ts * 1000);
    const hm = d.toTimeString().slice(0, 5);
    return d.toDateString() === new Date().toDateString()
      ? hm : (d.getMonth() + 1) + '-' + d.getDate() + ' ' + hm;
  };

  // 每块工位都回答"刚才跑完的是哪条、结果如何"，不用点开抽屉
  function lastResultHtml(row) {
    const last = row.latest;
    if (!last) return '<div class="tile-last"><span>还没跑过</span></div>';
    return '<div class="tile-last"><span class="tile-last-k">上次</span>' +
      '<span class="status-tag ' + esc(last.status) + '">' +
      esc(RESULT_TEXT[last.status] || last.status) + '</span>' +
      '<span class="tile-last-title">' + esc(last.case_title || '未记录用例') + '</span>' +
      '<span class="tile-last-when">' + esc(fmtWhen(last.ended_at)) + '</span></div>';
  }

  function clockText(seconds) {
    const s = Math.max(0, Math.floor(seconds || 0));
    const m = Math.floor(s / 60);
    return String(m).padStart(2, '0') + ':' + String(s % 60).padStart(2, '0');
  }

  // 工位会话状态 -> 方块配色。没有会话时沿用原来的运行状态配色。
  const WS_TILE_CLASS = { ACTIVE: 'active', UNVERIFIED: 'active',
    OFFLINE: 'ws-offline', STALE: 'stale', CLOSED: 'idle' };

  function wsTileClass(row) {
    if (!row.session) return row.locked ? 'locked' : 'idle';
    return WS_TILE_CLASS[row.session.state] || 'idle';
  }

  function sessionTileHtml(row) {
    const s = row.session;
    if (!s) {
      return row.locked
        ? '<div class="tile-session"><div class="tile-session-head">' +
          '<span class="ws-tag">维修锁定</span></div>' +
          '<div class="tile-session-flags">' +
          esc(row.lock_note || '仅管理员可操作') + '</div></div>'
        : '';
    }
    const used = fmtDur(Math.max(0, (row.now || 0) - (s.started_at || row.now || 0)));
    let flags = '';
    if (s.state === 'OFFLINE') {
      flags = '心跳中断 · 宽限剩余 ' + clockText(s.grace_left);
    } else if (s.state === 'STALE') {
      flags = '未正常结束 / 待回收';
    } else if (s.agent_bound && !s.agent_online) {
      flags = '采集端掉线，工位仍归 ' + (s.user_name || '使用者');
    }
    return '<div class="tile-session"><div class="tile-session-head">' +
      '<span>' + esc(s.user_name || '未知使用者') + '</span>' +
      '<span class="ws-tag">' + esc(s.state_text || '') + '</span>' +
      '<span class="ws-tag">' + esc(s.code || '') + '</span></div>' +
      '<div class="tile-session-meta"><span>已用 ' + used + '</span>' +
      (s.task_running ? '<span>有任务在跑</span>' : '') +
      (s.agent_bound
        ? '<span>' + (s.agent_online ? '采集端在线' : '采集端掉线') + '</span>'
        : '') +
      '</div>' +
      (flags ? '<div class="tile-session-flags' +
        (s.state === 'ACTIVE' ? ' ok' : '') + '">' + esc(flags) + '</div>' : '') +
      '</div>';
  }

  function tileHtml(row) {
    const st = row.state || 'idle';
    const cls = wsTileClass(row);
    const session = row.session;
    const run = row.run;
    let body = '';
    if (run) {
      const elapsed = Math.max(0, (row.now || 0) - (run.started_at || row.now || 0));
      body = '<div class="tile-run">' +
        '<div class="tile-run-title">' + esc(run.case_title || '（未记录用例名）') + '</div>' +
        '<div class="tile-run-meta"><span>' + esc(run.person_name || '未记录执行人') + '</span>' +
        '<span class="tile-timer-line">已跑 <span class="tile-timer" data-start="' +
        (run.started_at || 0) + '">' + fmtDur(elapsed) + '</span></span></div></div>' +
        lastResultHtml(row);
    } else if (st === 'offline') {
      body = '<div class="tile-idle-text">采集端掉线 · ' + esc(agentMissText(row)) +
        '</div>' + lastResultHtml(row);
    } else if (st === 'error') {
      body = '<div class="tile-idle-text">空闲 · 上次执行出过异常</div>' + lastResultHtml(row);
    } else {
      const ago = Math.max(0, (row.now || 0) - (row.last_activity || 0));
      body = '<div class="tile-idle-text">空闲 · 盒子 ' + (row.last_activity
        ? (ago < 10 ? '刚刚还在' : fmtDur(ago) + '前还在')
        : '暂无活动记录') + '</div>' + lastResultHtml(row);
    }
    // 三路灯：不省略、可折行。盒子给尾号，App 给人名，录制手机给机器名/工位。
    const devText = row.device || '';
    // 设备若是 IP:端口（同网段多台只差中间一段），尾号会都变成端口号，改用在线时长更有辨识度
    const boxText = !devText ? '未记录'
      : (/[:.]/.test(devText) ? '' : (devText.length <= 10 ? devText : '·' + tail4(devText)));
    let appText;
    if (row.app.online) {
      appText = row.app.person_name || '未选人员';
    } else {
      appText = row.app.never ? '从没连上' : connWhen(row.app).replace('还在', '');
    }
    let recText = row.recorder_model || row.recorder_name || '未记录';
    if (row.recorder_model && row.recorder_station_name) {
      recText = row.recorder_model + ' · ' + row.recorder_station_name;
    } else if (row.recorder_model && row.recorder_name &&
               row.recorder_name !== row.recorder_model) {
      recText = row.recorder_model + ' · ' + row.recorder_name;
    }
    if (!row.recorder.online && (row.recorder_model || row.recorder_name)) {
      recText += '（离线）';
    }
    const recTitle = row.recorder_model || row.recorder_name
      ? [row.recorder_model, row.recorder_station_name || (row.recorder.station_id ? '' : '可跨工位'),
         row.recorder_name].filter(Boolean).join(' · ')
      : '这台工位还没有登记录制手机';
    const stateLabel = session
      ? (session.state_text || '')
      : (row.locked ? '维修锁定' : '空闲');
    return '<button class="tile ' + esc(cls) + '" data-station="' + row.station_id + '">' +
      '<div class="tile-head"><span class="tile-name">' + esc(row.name || '未命名工位') + '</span>' +
      '<span class="tile-state">' + esc(stateLabel) + '</span></div>' +
      '<div class="tile-device">' + esc(row.device || '未记录设备') + '</div>' +
      sessionTileHtml(row) + body +
      '<div class="tile-lamps">' +
      homeLamp('agent', row.agent, boxText, row.agent.online
        ? (row.device || '未记录设备') + ' · 在线'
        : agentMissText(row)) +
      homeLamp('app', row.app, appText,
        (row.app.person_name || (row.app.never ? '未记录人员' : '未选人员')) + ' · ' +
        (row.app.online ? '在线' : (row.app.never ? '从来没有连上过' : connWhen(row.app)))) +
      homeLamp('recorder', row.recorder, recText,
        recTitle + ' · ' + (row.recorder.online ? '在线'
          : (row.recorder.never ? '从来没有连上过' : connWhen(row.recorder)))) +
      '</div></button>';
  }

  function renderHome() {
    const data = state.home;
    if (!data) {
      $('home-grid').innerHTML = '<div class="map-empty">车间地图加载中…</div>';
      return;
    }
    const today = data.today || {};
    const cards = [
      { key: 'done', label: '今天跑完', value: today.done, unit: '条', sub: '看今天结果 →' },
      { key: 'pass', label: '其中通过', value: today.pass, unit: '条', sub: '看通过记录 →' },
      { key: 'running', label: '正在跑', value: today.running, unit: '台',
        sub: state.homeFilter === 'running' ? '点一下看全部' : '只看正在跑' },
      { key: 'error', label: '异常', value: today.error, unit: '条', sub: '看异常记录 →' },
    ];
    if (today.deferred) {
      cards.push({ key: 'deferred', label: '暂缓', value: today.deferred,
        unit: '条', sub: '不计执行数 →' });
    }
    if (today.duplicate) {
      cards.push({ key: 'duplicate', label: '重复', value: today.duplicate,
        unit: '条', sub: '单列，不计失败 →' });
    }
    const ws = data.workstation || {};
    const wsPending = (ws.pending_requests || 0) + (ws.stale || 0);
    cards.push({ key: 'ws_pending', label: '工位待处理', value: wsPending,
      unit: '条', sub: (ws.pending_requests || 0) + ' 条申请 · ' +
        (ws.stale || 0) + ' 个异常' });
    $('home-ledger').innerHTML = cards.map((c) =>
      '<button class="ledger-card ' + c.key +
      (c.key === 'ws_pending' ? (state.wsFilter === 'pending' ? ' on' : '')
        : (state.homeFilter === c.key ? ' on' : '')) +
      '" data-ledger="' + c.key + '"><div class="ledger-k">' + c.label + '</div>' +
      '<div class="ledger-v">' + (c.value == null ? '—' : c.value) +
      '<small>' + c.unit + '</small></div>' +
      '<div class="ledger-sub">' + c.sub + '</div></button>').join('');

    // 正在跑 → 异常 → 空闲 → 掉线；同组按工位号，先看到活干着的机器
    const all = (data.stations || []).slice().sort((a, b) =>
      ((HOME_ORDER[a.state] == null ? 9 : HOME_ORDER[a.state]) -
       (HOME_ORDER[b.state] == null ? 9 : HOME_ORDER[b.state])) || (a.station_id - b.station_id));
    let rows = state.homeFilter === 'running'
      ? all.filter((s) => s.state === 'running' || s.state === 'recording') : all;
    if (state.wsFilter) rows = rows.filter((s) => wsFilterMatch(s, state.wsFilter));
    $('home-grid').innerHTML = rows.length
      ? rows.map((s) => tileHtml(Object.assign(
        { now: data.now, online_devices: data.online_devices || [] }, s))).join('')
      : '<div class="map-empty">没有符合条件的工位</div>';
    $('home-clear-filter').hidden = !(state.homeFilter || state.wsFilter);
    $('home-ws-filter').value = state.wsFilter || '';

    const running = all.filter((s) => s.state === 'running').length;
    const bad = all.filter((s) => s.state === 'error').length;
    const down = all.filter((s) => !(s.agent || {}).online).length;
    const occupied = all.filter((s) => s.session).length;
    $('home-hint').textContent = '共 ' + all.length + ' 台工位 · 会话占用 ' + occupied +
      ' 台 · 正在跑 ' + running + ' 台 · 状态异常 ' + bad + ' 台 · 掉线 ' + down +
      ' 台 · 每 5 秒自动刷新 · 更新于 ' +
      new Date(data.now * 1000).toLocaleTimeString('zh-CN', { hour12: false });

    const r = data.rules || {};
    $('home-legend').innerHTML =
      '<span class="rule"><b>工位会话：</b>绿 = 占用中；' +
      '橙 = 离线占用（执行端心跳中断 60 秒，宽限 10 分钟）；' +
      '紫 = 异常残留（超宽限未结束，可回收）；灰蓝 = 维修锁定。左上角红点数字 = ' +
      '待处理申请 + 异常工位。</span>' +
      '<span class="rule"><b>方块颜色：</b>灰 = 空闲（没有会话占用，采集端是否在线看下面的灯）；' +
      '蓝 = 正在跑；橙 = 在录但没在采集，或会话离线占用；' +
      '红 = 采集端掉线，或最近一次跑成异常。</span>' +
      '<span class="rule"><b>三盏灯：</b>采集盒子按 WebSocket 连接判断，执行 App 按 ' +
      esc(r.app_online_seconds || 60) + ' 秒内有没有工位心跳判断，录制手机按 WebSocket 连接判断。' +
      '盒子显示设备名（长设备号取尾号），执行 App 显示当前测试员（未选时写「未选人员」），' +
      '录制手机显示机器名与工位；长名字会换行，不省略。</span>' +
      '<span class="rule"><b>不装数据：</b>采集盒子的灯只认工位绑定的那台设备，没连时直写' +
      '「工位绑的设备 X 没连」并列出当前在线的设备号，绑错了一眼能看出来；' +
      '执行 App 没有绑定设备的概念，未上报过写「从没连上」，缺身份信息写「未记录」，' +
      '没有正在跑的工位不会显示假进度。</span>';
  }

  function wsFilterMatch(row, filter) {
    const s = row.session;
    if (filter === 'pending') {
      return !!row.request || (s && s.state === 'STALE');
    }
    if (filter === 'occupied') return !!s;
    if (filter === 'offline') return !!s && s.state === 'OFFLINE';
    if (filter === 'stale') return !!s && s.state === 'STALE';
    if (filter === 'locked') return !!row.locked;
    if (filter === 'free') return !s && !row.locked;
    return true;
  }

  async function loadHome() {
    state.home = await api('/api/test/home');
    renderHome();
    if (state.homeStation) openStationDrawer(state.homeStation, true);
  }

  function stationById(sid) {
    return ((state.home || {}).stations || []).find((s) => s.station_id === sid) || null;
  }

  // 抽屉里的「使用会话」：会话状态、宽限、交接申请，以及按角色给出的操作入口。
  // 强制类操作前端只是入口，服务端仍按管理员权限再校验一次。
  function wsSectionHtml(row, data) {
    const s = row.session;
    const me = (state.me && state.me.person) || {};
    const myId = Number(me.id || 0);
    const isAdmin = state.role === 'admin';
    const btn = (act, label, cls) => '<button class="btn' + (cls ? ' ' + cls : '') +
      '" data-ws-action="' + act + '" data-station="' + row.station_id + '">' +
      esc(label) + '</button>';
    let inner = '';
    let actions = '';
    if (!s) {
      inner = '<div class="drawer-row"><span>会话</span><span>' +
        (row.locked ? '维修锁定，期间任何人无法占用' : '该工位当前没有会话') +
        '</span></div>';
    } else {
      const used = fmtDur(Math.max(0, (data.now || 0) - (s.started_at || data.now || 0)));
      inner = '<div class="drawer-row"><span>使用者</span><span>' +
        esc(s.user_name || '未知使用者（历史数据）') + ' · ' + esc(s.code) + '</span></div>' +
        '<div class="drawer-row"><span>状态</span><span>' + esc(s.state_text || '') +
        '</span></div>' +
        '<div class="drawer-row"><span>已用</span><span>' + used + '（' +
        fmtTime(s.started_at) + ' 开始）</span></div>' +
        (s.agent_bound
          ? '<div class="drawer-row"><span>采集端</span><span>' +
            esc(s.agent_device_id) + (s.agent_online ? ' · 在线' : ' · 掉线') +
            '</span></div>'
          : '') +
        '<div class="drawer-row"><span>任务</span><span>' +
        (s.task_running ? '有任务在跑' : '没有在跑的任务') + '</span></div>' +
        (s.state === 'OFFLINE'
          ? '<div class="drawer-row"><span>宽限</span><span class="ws-warn">剩余 ' +
            clockText(s.grace_left) + '，到期转异常残留</span></div>' : '') +
        (s.state === 'STALE'
          ? '<div class="drawer-row"><span>处理</span><span>未正常结束 / 待回收</span></div>'
          : '');
      if (s.user_id === myId && s.state !== 'STALE') {
        actions += btn('logout', '结束我的会话');
      } else if (s.user_id === myId && s.state === 'STALE') {
        actions += btn('reclaim', '结束它并占用', 'primary');
      }
      if (row.request) {
        const left = Math.max(0, Math.round((row.request.expires_at || 0) - (data.now || 0)));
        inner += '<div class="drawer-row"><span>交接申请</span><span>' +
          (row.request.to_user_id === myId ? '我已申请' : '有人申请接手') +
          ' · ' + (left > 0 ? '剩 ' + clockText(left) : '已超时，可接管') +
          '</span></div>';
        if (s.user_id === myId) {
          actions += btn('accept', '同意交接', 'primary');
          actions += btn('reject', '拒绝交接');
        } else if (row.request.to_user_id === myId) {
          actions += btn('revoke', '撤回申请');
          if (left <= 0 && !s.task_running) actions += btn('takeover', '现在接管', 'primary');
        }
      } else if (!isAdmin && s.user_id !== myId && s.state !== 'STALE') {
        actions += btn('request', '申请使用');
      }
    }
    if (isAdmin) {
      if (s) {
        actions += btn('release', '强制释放');
        actions += btn('takeover', '强制接管');
      }
      actions += btn(row.locked ? 'unlock' : 'lock',
                     row.locked ? '解除维修' : '设为维修');
    }
    return '<div class="drawer-sec"><h3>使用会话</h3>' + inner +
      (actions ? '<div class="drawer-actions">' + actions + '</div>' : '') + '</div>';
  }

  function openStationDrawer(sid, keepScroll) {
    const data = state.home;
    const row = stationById(sid);
    if (!data || !row) return;
    state.homeStation = sid;
    $('drawer-title').textContent = row.name || '未命名工位';
    const linkBase = '/?token=' + encodeURIComponent(TOKEN);
    const sessionLink = (sessionId, label) => sessionId
      ? '<a class="btn" target="_blank" rel="noopener" href="' + linkBase + '#session=' +
        encodeURIComponent(sessionId) + '">' + label + '</a>' : '';
    const linkRow = (label, part, extra) =>
      '<div class="drawer-row"><span>' + label + '</span><span>' +
      (part.online ? '在线' : (part.never ? '从没连上' : connWhen(part))) +
      (extra ? ' · ' + esc(extra) : '') + '</span></div>';

    let html = '<div class="drawer-sub">' + esc(row.state_text || '') +
      ' · 更新于 ' + new Date(data.now * 1000).toLocaleTimeString('zh-CN', { hour12: false }) +
      '</div>';
    html += wsSectionHtml(row, data);
    html += '<div class="drawer-sec"><h3>三路连接</h3>' +
      '<div class="drawer-row"><span>设备地址</span><span>' + esc(row.device || '未记录') +
      '</span></div>' +
      '<div class="drawer-row"><span>采集盒子</span><span>' +
      esc(row.agent.online ? '在线' : agentMissText(row)) + '</span></div>' +
      '<div class="drawer-row"><span>当前在线采集端</span><span>' +
      esc((data.online_devices || []).join('、') || '没有') + '</span></div>' +
      linkRow('执行 App', row.app, row.app.never ? '这个版本的 App 没上报过工位身份' : '') +
      linkRow('录制手机', row.recorder,
        (row.recorder_model || row.recorder_name)
          ? [row.recorder_model,
             row.recorder_station_name || (row.recorder.station_id ? '' : '可跨工位'),
             row.recorder_name].filter(Boolean).join(' · ')
          : '未登记录制机') +
      '</div>';

    if (row.run) {
      const expired = Math.max(0, (data.now || 0) - (row.run.started_at || data.now));
      html += '<div class="drawer-sec"><h3>正在跑</h3>' +
        '<div class="drawer-row"><span>用例</span><span>' + esc(row.run.case_title || '未记录') +
        '</span></div>' +
        '<div class="drawer-row"><span>执行人</span><span>' + esc(row.run.person_name || '未记录') +
        '</span></div>' +
        '<div class="drawer-row"><span>已跑</span><span class="tile-timer" id="drawer-timer" ' +
        'data-start="' + (row.run.started_at || 0) + '">' + fmtDur(expired) + '</span></div>' +
        '<div class="drawer-links">' +
        (row.run.session_id ? sessionLink(row.run.session_id, '在监控台看实时曲线') : '') +
        (row.run.video ? sessionLink(row.run.session_id, '看录像') : '') +
        '</div></div>';
    }

    const last = row.latest;
    html += '<div class="drawer-sec"><h3>最近一次结果</h3>' + (last
      ? '<div class="drawer-row"><span>用例</span><span>' + esc(last.case_title || '未记录') +
        '</span></div>' +
        '<div class="drawer-row"><span>结果</span><span>' + esc(RESULT_TEXT[last.status] || last.status) +
        '</span></div>' +
        '<div class="drawer-row"><span>执行人</span><span>' + esc(last.person_name || '未记录') +
        '</span></div>' +
        '<div class="drawer-row"><span>结束时间</span><span>' + fmtTime(last.ended_at) + '</span></div>' +
        '<div class="drawer-links">' + sessionLink(last.session_id, '曲线回放') +
        (last.video ? sessionLink(last.session_id, '视频回放') : '') + '</div>'
      : '<div class="drawer-row"><span>结果</span><span>还没有跑过</span></div>') + '</div>';

    // 没有历史会话的工位也要能进监控台，否则"点名"完无路可走
    const hasSession = !!((row.run && row.run.session_id) || (last && last.session_id));
    if (!hasSession && row.device) {
      html += '<div class="drawer-sec"><h3>看实时数据</h3><div class="drawer-links">' +
        '<a class="btn" target="_blank" rel="noopener" href="' + linkBase + '#device=' +
        encodeURIComponent(row.device) + '">在监控台看这台设备</a></div></div>';
    }

    const box = $('drawer-body');
    const atTop = box.scrollTop;
    box.innerHTML = html;
    if (keepScroll) box.scrollTop = atTop;
    $('home-drawer-mask').hidden = false;
  }

  function closeStationDrawer() {
    state.homeStation = null;
    $('home-drawer-mask').hidden = true;
  }

  function tickHomeTimers() {
    const now = Date.now() / 1000;
    document.querySelectorAll('.tile-timer[data-start]').forEach((el) => {
      const start = Number(el.dataset.start) || 0;
      if (start > 0) el.textContent = fmtDur(now - start);
    });
  }

  function gotoResults(status) {
    $('result-date').value = todayStr();
    $('result-status').value = status || '';
    document.querySelector('.tab[data-tab="results"]').click();
  }

  // ---- 工位会话操作（V1） -----------------------------------------------
  async function wsAct(act, sid) {
    const row = stationById(sid);
    if (!row) return;
    const s = row.session || {};
    const req = row.request || {};
    try {
      if (act === 'logout') {
        if (!confirm('结束这次工位使用？结束后工位变为空闲，需要重新登录才能再用。')) return;
        await api('/api/test/workstation/logout',
                  { method: 'POST', body: JSON.stringify({ session_id: s.id }) });
        toast('已结束本次使用');
        await loadHome();
        return;
      }
      if (act === 'reclaim') {
        if (!confirm('结束这条未正常结束的会话并占用？已采集的数据仍归属你之前那次使用。')) return;
        await api('/api/test/workstation/session/' + s.id + '/reclaim',
                  { method: 'POST', body: JSON.stringify({ confirmed: true }) });
        await api('/api/test/workstation/login',
                  { method: 'POST', body: JSON.stringify({ station_id: sid }) });
        toast('已回收残留并建立新会话');
        await loadHome();
        return;
      }
      if (act === 'request') {
        await api('/api/test/workstation/' + sid + '/request',
                  { method: 'POST', body: '{}' });
        toast('申请已发出，等' + (s.user_name || '对方') + '响应');
        await loadHome();
        return;
      }
      if (act === 'accept' || act === 'reject' || act === 'revoke') {
        await api('/api/test/workstation/handover/' + req.id + '/' + act,
                  { method: 'POST', body: '{}' });
        toast(act === 'accept' ? '已交接给申请人' : act === 'reject'
          ? '已拒绝这次申请' : '已撤回申请');
        await loadHome();
        return;
      }
      if (act === 'takeover') {
        if (!confirm('现在接管这个工位？旧会话会关闭，新会话从接管时间点开始，历史数据仍归原使用者。')) return;
        await api('/api/test/workstation/' + sid + '/takeover-after-timeout',
                  { method: 'POST', body: '{}' });
        toast('已接管，登录后绑定采集端即可');
        await loadHome();
        return;
      }
      openWsModal(act, sid);
    } catch (err) {
      toast(err.message, true);
    }
  }

  function openWsModal(kind, sid) {
    const data = state.home || {};
    const row = stationById(sid);
    if (!row) return;
    const s = row.session;
    state.wsAction = kind;
    state.wsSid = sid;
    const used = s ? fmtDur(Math.max(0, (data.now || 0) - (s.started_at || data.now || 0))) : '';
    const box = $('ws-modal-body');
    $('ws-modal-title').textContent = {
      release: '释放工位', takeover: '接管工位', lock: '设为维修', unlock: '解除维修',
    }[kind] || '工位会话';
    if (kind === 'release') {
      box.innerHTML = '<div>当前使用者 <b>' + esc(s ? s.user_name : '（无）') + '</b>' +
        (s ? '，已用 <b>' + used + '</b>' : '') +
        '。释放后会话立即关闭，工位变为空闲，' +
        (s ? esc(s.user_name) + ' 需要重新登录才能再用。' : '') + '</div>' +
        (s && s.task_running
          ? '<span class="warn">注意：该工位有任务在跑。释放会中断任务，采集数据不会丢失，但归属到此为止。</span>'
          : '<span class="warn" style="color:#64748b">该工位当前没有正在跑的采集任务。</span>');
    } else if (kind === 'takeover') {
      box.innerHTML = '<div>旧会话会关闭，新会话从接管时间点开始，历史数据仍归原使用者。</div>' +
        '<div>当前使用者 <b>' + esc(s ? s.user_name : '（无）') + '</b>' +
        (s ? '，已用 ' + used : '') +
        (s && s.task_running ? '，<span class="warn" style="display:inline">有任务在跑</span>' : '') +
        '。接管后对方需要重新登录。</div>';
    } else if (kind === 'lock') {
      box.innerHTML = '<div>设为维修保留后，期间任何人无法占用这个工位，看板显示灰蓝色。</div>';
    } else {
      box.innerHTML = '<div>解除维修后，执行端可以重新登录占用这个工位。</div>';
    }
    const reasons = (data.release_reasons || []);
    $('ws-reason').innerHTML = reasons.map((r) =>
      '<option value="' + esc(r.value) + '">' + esc(r.label) + '</option>').join('');
    const people = (data.candidates || []);
    $('ws-person').innerHTML = people.map((p) =>
      '<option value="' + p.id + '"' + (p.occupied ? ' disabled' : '') + '>' +
      esc(p.name) + (p.occupied ? '（已在 ' + esc(p.workstation_name || '其他工位') + ' 使用中）' : '') +
      '</option>').join('');
    $('ws-reason-field').hidden = kind === 'unlock' || kind === 'lock';
    $('ws-person-field').hidden = kind !== 'takeover';
    $('ws-note-field').hidden = kind === 'unlock';
    $('ws-note').placeholder = kind === 'lock' ? '维修说明，例如：触控失灵返修' : '会写进操作日志';
    $('ws-note').value = '';
    $('ws-confirm').checked = false;
    $('ws-confirm-field').hidden = kind === 'unlock';
    $('ws-modal').hidden = false;
  }

  async function submitWsModal() {
    const kind = state.wsAction;
    const sid = state.wsSid;
    if (!kind || !sid) return;
    const body = { confirmed: $('ws-confirm').checked };
    if (kind !== 'unlock' && !body.confirmed) {
      toast('请先勾选确认，操作会留下记录', true);
      return;
    }
    if (kind === 'release') {
      body.reason = $('ws-reason').value;
      body.note = $('ws-note').value.trim();
    } else if (kind === 'takeover') {
      const opt = $('ws-person').selectedOptions[0];
      if (!opt || opt.disabled) {
        toast('所选人员已在其他工位使用中，请先释放原工位', true);
        return;
      }
      body.to_user_id = Number($('ws-person').value || 0);
      if (!body.to_user_id) {
        toast('请选择接管人', true);
        return;
      }
      body.note = $('ws-note').value.trim();
    } else if (kind === 'lock') {
      body.locked = true;
      body.lock_note = $('ws-note').value.trim();
    } else if (kind === 'unlock') {
      body.locked = false;
    }
    const url = '/api/test/workstation/' + sid + '/' +
      (kind === 'lock' || kind === 'unlock' ? 'lock' : kind);
    await api(url, { method: 'POST', body: JSON.stringify(body) });
    $('ws-modal').hidden = true;
    toast(kind === 'release' ? '工位已释放，已记录操作日志'
      : kind === 'takeover' ? '已接管，等待对方登录并绑定采集端'
        : kind === 'lock' ? '已设为维修保留，期间任何人无法占用'
          : '已解除维修');
    await loadHome();
  }

  function bindHome() {
    $('home-refresh').addEventListener('click', () => {
      loadHome().catch((err) => toast(err.message, true));
    });
    $('home-clear-filter').addEventListener('click', () => {
      state.homeFilter = '';
      state.wsFilter = '';
      renderHome();
    });
    $('home-ledger').addEventListener('click', (event) => {
      const card = event.target.closest('[data-ledger]');
      if (!card) return;
      const key = card.dataset.ledger;
      if (key === 'running') {
        state.homeFilter = state.homeFilter === 'running' ? '' : 'running';
        renderHome();
        return;
      }
      if (key === 'ws_pending') {
        state.wsFilter = state.wsFilter === 'pending' ? '' : 'pending';
        renderHome();
        return;
      }
      gotoResults(key === 'pass' ? 'pass' : key === 'error' ? 'error'
        : key === 'deferred' ? 'skip' : key === 'duplicate' ? 'duplicate' : '');
    });
    $('home-ws-filter').addEventListener('change', (event) => {
      state.wsFilter = event.target.value || '';
      renderHome();
    });
    $('drawer-body').addEventListener('click', (event) => {
      const btn = event.target.closest('[data-ws-action]');
      if (btn) wsAct(btn.dataset.wsAction, Number(btn.dataset.station));
    });
    $('ws-cancel').addEventListener('click', () => { $('ws-modal').hidden = true; });
    $('ws-submit').addEventListener('click', () => {
      submitWsModal().catch((err) => toast(err.message, true));
    });
    $('ws-modal').addEventListener('click', (event) => {
      if (event.target === $('ws-modal')) $('ws-modal').hidden = true;
    });
    $('home-grid').addEventListener('click', (event) => {
      const tile = event.target.closest('[data-station]');
      if (tile) openStationDrawer(Number(tile.dataset.station));
    });
    $('drawer-close').addEventListener('click', closeStationDrawer);
    $('home-drawer-mask').addEventListener('click', (event) => {
      if (event.target === $('home-drawer-mask')) closeStationDrawer();
    });
    document.addEventListener('keydown', (event) => {
      if (event.key === 'Escape' && !$('home-drawer-mask').hidden) closeStationDrawer();
    });
  }

  function renderStations() {
    const rows = state.stations.map((s) => {
      const rebinding = state.rebind === s.id;
      const renaming = state.rename === s.id;
      const nameCell = renaming
        ? '<input class="rebind-select" data-rename-input="' + s.id + '" value="' +
          esc(s.name) + '">'
        : esc(s.name);
      const deviceCell = rebinding
        ? '<select class="rebind-select" data-rebind-select="' + s.id + '">' +
          deviceOptions(s.device) + '</select>'
        : '<span class="mono">' + esc(s.device) + '</span>';
      const actions = renaming
        ? '<div class="row-actions"><button class="op-link" data-rename-save="' + s.id +
          '">保存</button><button class="op-link" data-rename-cancel="1">取消</button></div>'
        : rebinding
        ? '<div class="row-actions"><button class="op-link" data-rebind-save="' + s.id +
          '">保存</button><button class="op-link" data-rebind-cancel="1">取消</button></div>'
        : '<div class="row-actions"><button class="op-link" data-rename-station="' + s.id +
          '">改名</button><button class="op-link" data-rebind-station="' + s.id +
          '">改绑设备</button><button class="op-link danger" data-del-station="' + s.id +
          '">删除</button></div>';
      return '<tr><td class="num">' + s.id + '</td><td>' + nameCell + '</td>' +
        '<td>' + deviceCell + '</td>' +
        '<td><span class="status-tag ' + (s.agent_online ? 'pass' : 'expired') + '">' +
        (s.agent_online ? '在线' : '离线') + '</span></td>' +
        '<td><span class="status-tag ' + (s.recorder_online ? 'pass' : 'expired') + '">' +
        (s.recorder_online ? '在线' : '离线') + '</span></td>' +
        '<td>' + actions + '</td></tr>';
    });
    $('station-rows').innerHTML = rows.length ? rows.join('')
      : '<tr class="empty-row"><td colspan="6">暂无工位</td></tr>';
    $('station-meta').textContent = state.stations.length + ' 个工位';
    if (state.rebind) {
      const select = $('station-rows').querySelector('[data-rebind-select]');
      const station = state.stations.find((s) => s.id === state.rebind);
      if (select && station) select.value = station.device;
    }
  }

  // ---- project / version management ---------------------------------------
  function reloadActiveScope() {
    if ($('sheet-assign').classList.contains('active')) {
      loadAssignAll().catch((e) => toast(e.message, true));
      loadAssignments().catch((e) => toast(e.message, true));
    }
    if ($('sheet-results').classList.contains('active')) {
      loadResults().catch((e) => toast(e.message, true));
    }
  }

  async function openScopeModal() {
    $('scope-modal').hidden = false;
    $('project-new-name').value = '';
    $('version-new-name').value = '';
    state.scopeProjectId = state.projectId;
    await loadScopeModal();
  }

  async function loadScopeModal() {
    const data = await api('/api/test/projects?all=1');
    state.projectsAll = data.projects || [];
    if (!state.projectsAll.some((p) => p.id === state.scopeProjectId)) {
      state.scopeProjectId = state.projectsAll.length ? state.projectsAll[0].id : 0;
    }
    renderProjects();
    await loadScopeVersions();
  }

  function renderProjects() {
    const rows = state.projectsAll.map((p) =>
      '<tr' + (p.id === state.scopeProjectId ? ' class="picked-row"' : '') + '>' +
      '<td>' + esc(p.name) +
      (p.active ? '' : ' <span class="status-tag archived">已停用</span>') + '</td>' +
      '<td class="num">' + (p.case_count == null ? '—' : p.case_count) + '</td>' +
      '<td class="num">' + (p.version_count == null ? '—' : p.version_count) + '</td>' +
      '<td class="mono">' + (p.last_activity ? fmtTime(p.last_activity) : '—') + '</td>' +
      '<td><div class="row-actions">' +
      '<button class="op-link" data-pick-project="' + p.id + '">查看版本</button>' +
      '<button class="op-link" data-rename-project="' + p.id + '">改名</button>' +
      '<button class="op-link" data-toggle-project="' + p.id + '" data-active="' +
      (p.active ? 1 : 0) + '">' + (p.active ? '停用' : '启用') + '</button>' +
      '</div></td></tr>');
    $('proj-rows').innerHTML = rows.length ? rows.join('')
      : '<tr class="empty-row"><td colspan="5">还没有项目</td></tr>';
    $('proj-meta').textContent = state.projectsAll.length + ' 个项目';
  }

  async function loadScopeVersions() {
    if (!state.scopeProjectId) {
      $('ver-project-name').textContent = '—';
      $('ver-rows').innerHTML = '<tr class="empty-row"><td colspan="5">先选一个项目</td></tr>';
      $('ver-meta').textContent = '—';
      return;
    }
    const data = await api('/api/test/projects/' + state.scopeProjectId + '/versions');
    const project = data.project || {};
    const versions = data.versions || [];
    $('ver-project-name').textContent = project.name || '—';
    const rows = versions.map((v) => {
      const baseline = v.kind === 'baseline';
      const archived = v.state === 'archived';
      return '<tr><td>' + esc(v.name) +
        (baseline ? ' <span class="status-tag baseline">基线</span>' : '') + '</td>' +
        '<td class="num">' + (v.case_count == null ? '—' : v.case_count) + '</td>' +
        '<td class="num">' + (baseline ? '—' : (v.diff_total == null ? '—' : v.diff_total)) + '</td>' +
        '<td>' + (archived ? '<span class="status-tag archived">已归档</span>'
          : '<span class="status-tag pass">使用中</span>') + '</td>' +
        '<td><div class="row-actions">' +
        (baseline ? '<span class="mono">标准用例库</span>' :
          '<button class="op-link" data-open-version="' + v.id + '">本版差异 / 从基线追加</button>' +
          '<button class="op-link" data-archive-version="' + v.id + '" data-state="' +
          (archived ? 'active' : 'archived') + '">' + (archived ? '恢复' : '归档') + '</button>') +
        '</div></td></tr>';
    });
    $('ver-rows').innerHTML = rows.length ? rows.join('')
      : '<tr class="empty-row"><td colspan="5">该项目还没有版本</td></tr>';
    $('ver-meta').textContent = versions.length + ' 个版本';
  }

  async function createProjectFromScope() {
    const name = $('project-new-name').value.trim();
    if (!name) return toast('项目名不能为空', true);
    try {
      const data = await api('/api/test/projects', {
        method: 'POST', body: JSON.stringify({ name: name }),
      });
      toast('项目已创建，基线与 v1.0 已就绪');
      $('project-new-name').value = '';
      state.projectId = data.project.id;
      state.versionId = data.version.id;
      state.assign.versionId = 0;
      state.scopeProjectId = data.project.id;
      await loadBootstrap();
      await loadScopeModal();
      await loadCases();
    } catch (err) { toast(err.message, true); }
  }

  async function renameProject(pid) {
    const project = state.projectsAll.find((p) => p.id === pid);
    if (!project) return;
    const name = prompt('新的项目名', project.name);
    if (name == null) return;
    if (!name.trim()) return toast('项目名不能为空', true);
    try {
      await api('/api/test/projects/' + pid, {
        method: 'PUT', body: JSON.stringify({ name: name.trim() }),
      });
      toast('项目已改名');
      await loadBootstrap();
      await loadScopeModal();
    } catch (err) { toast(err.message, true); }
  }

  async function toggleProject(pid, active) {
    try {
      await api('/api/test/projects/' + pid, {
        method: 'PUT', body: JSON.stringify({ active: active }),
      });
      toast(active ? '项目已启用' : '项目已停用，历史结果仍可查');
      await loadBootstrap();
      await loadScopeModal();
      await loadCases();
    } catch (err) { toast(err.message, true); }
  }

  async function createVersionFromScope() {
    const name = $('version-new-name').value.trim();
    if (!name) return toast('版本号不能为空', true);
    if (!state.scopeProjectId) return toast('先选一个项目', true);
    try {
      let caseIds = [];
      if ($('version-copy-baseline').checked) {
        const baseline = state.versions.find((v) =>
          v.project_id === state.scopeProjectId && v.kind === 'baseline');
        if (baseline) {
          const all = await api('/api/test/cases/ids?version_id=' + baseline.id + '&enabled=1');
          caseIds = all.ids || [];
        }
      }
      const data = await api('/api/test/versions', {
        method: 'POST',
        body: JSON.stringify({ project_id: state.scopeProjectId, name: name,
          case_ids: caseIds }),
      });
      toast('版本已创建');
      $('version-new-name').value = '';
      state.projectId = state.scopeProjectId;
      state.versionId = data.id;
      await loadBootstrap();
      await loadScopeModal();
      await loadCases();
    } catch (err) { toast(err.message, true); }
  }

  async function toggleVersionArchive(vid, stateName) {
    try {
      await api('/api/test/versions/' + vid, {
        method: 'PUT', body: JSON.stringify({ state: stateName }),
      });
      toast(stateName === 'archived' ? '版本已归档，历史结果仍可查' : '版本已恢复');
      await loadBootstrap();
      await loadScopeModal();
      await loadCases();
    } catch (err) { toast(err.message, true); }
  }

  function openVersionFromScope(vid) {
    state.versionId = vid;
    fillScopeSelects();
    $('scope-modal').hidden = true;
    openVersionModal().catch((err) => toast(err.message, true));
  }

  // ---- events -------------------------------------------------------------
  function showTab(name, keepHash) {
    const tab = document.querySelector('.tab[data-tab="' + name + '"]');
    if (!tab) return false;
    const group = tab.closest('.nav-group');
    if (group) group.open = true;
    document.querySelectorAll('.tab[data-tab]').forEach((t) => t.classList.toggle('active', t === tab));
    document.querySelectorAll('.sheet').forEach((sheet) => {
      sheet.classList.toggle('active', sheet.id === 'sheet-' + name);
    });
    if (window.PerfBoxNav) window.PerfBoxNav.setActive(name);
    if (!keepHash && history.replaceState) {
      const suffix = name === 'stats' ? statsHash().slice(1) : name;
      const want = name === 'home' ? location.pathname
        : location.pathname + '#' + suffix;
      if (location.pathname + location.hash !== want) history.replaceState(null, '', want);
    }
    if (name === 'home') { loadHome().catch((err) => toast(err.message, true)); }
    if (name === 'stats') {
      setStatsTab(state.statsTab, true)
        .catch((err) => toast(err.message, true));
    }
    if (name === 'assign') {
      fillAssignScope();
      loadAssignAll().catch((err) => toast(err.message, true));
      loadAssignments().catch((err) => toast(err.message, true));
    }
    if (name === 'results') { loadResults().catch((err) => toast(err.message, true)); }
    if (name === 'storage') { loadStoragePage(); }
    if (name === 'reports') { loadReportsPage().catch((err) => toast(err.message, true)); }
    if (name === 'stations') {
      loadBootstrap().catch((err) => toast(err.message, true));
      loadConnections().catch((err) => toast(err.message, true));
    }
    return true;
  }

  // hash 路由：#stats 是汇总，#stats-errors?… 是报错看板（含筛选深链）。
  function parseHash(raw) {
    const text = String(raw || '').replace(/^#/, '');
    const cut = text.indexOf('?');
    const key = cut >= 0 ? text.slice(0, cut) : text;
    const qs = cut >= 0 ? text.slice(cut + 1) : '';
    if (key === 'stats-errors') return { tab: 'stats', sub: 'errors', qs: qs };
    if (key === 'stats') return { tab: 'stats', sub: 'summary', qs: qs };
    return { tab: key || 'home', sub: '', qs: qs };
  }

  function statsHash() {
    if (state.statsTab !== 'errors') return '#stats';
    const qs = errQueryParams().toString();
    return '#stats-errors' + (qs ? '?' + qs : '');
  }

  // ---- 测试报告 -----------------------------------------------------------
  function reportToday(offset) {
    const d = new Date();
    d.setDate(d.getDate() + (offset || 0));
    const p = (n) => String(n).padStart(2, '0');
    return d.getFullYear() + '-' + p(d.getMonth() + 1) + '-' + p(d.getDate());
  }

  function reportDefaults() {
    $('report-from').value = $('report-from').value || reportToday(-6);
    $('report-to').value = $('report-to').value || reportToday(0);
    $('report-cutoff').value = $('report-cutoff').value ||
      ($('report-to').value + 'T23:59');
  }

  async function loadReportsPage() {
    if (state.role === 'tester') {
      $('report-gen-panel').hidden = true;
      $('report-readonly').hidden = false;
      await loadReportHistory();
      return;
    }
    $('report-gen-panel').hidden = false;
    $('report-readonly').hidden = true;
    reportDefaults();
    const mode = $('report-mode');
    $('report-file-wrap').hidden = mode.value !== 'customer';
    if (!state.reportProjects.length) {
      const data = await api('/api/test/projects?all=1');
      state.reportProjects = data.projects || [];
      const sel = $('report-project');
      sel.innerHTML = state.reportProjects.map((p) =>
        '<option value="' + p.id + '">' + esc(p.name) + '</option>').join('');
      if (state.reportProjects.length) {
        await loadReportVersions();
      }
    } else if ($('report-version').value) {
      await loadReportOptions();
    }
    await loadReportHistory();
  }

  async function loadReportVersions() {
    const pid = Number($('report-project').value || 0);
    if (!pid) return;
    const data = await api('/api/test/projects/' + pid + '/versions');
    state.reportVersions = data.versions || [];
    const sel = $('report-version');
    sel.innerHTML = state.reportVersions.map((v) =>
      '<option value="' + v.id + '">' + esc(v.name) + '</option>').join('');
    if (!state.reportVersions.length) {
      $('report-effective').textContent = '该项目没有版本';
      return;
    }
    await loadReportOptions();
  }

  function reportQuery() {
    const query = new URLSearchParams();
    query.set('project_id', $('report-project').value || '0');
    query.set('version_id', $('report-version').value || '0');
    query.set('date_from', $('report-from').value || '');
    query.set('date_to', $('report-to').value || '');
    const cutoff = ($('report-cutoff').value || '').replace('T', ' ');
    if (cutoff) query.set('cutoff', cutoff);
    return query.toString();
  }

  async function loadReportOptions() {
    const vid = Number($('report-version').value || 0);
    if (!vid) return;
    const data = await api('/api/test/reports/options?' + reportQuery());
    state.reportOptions = data;
    $('report-effective').textContent =
      '启用用例 ' + data.effective_cases + ' 条';
    const fill = (id, withBlank) => {
      const sel = $(id);
      const current = sel.value;
      sel.innerHTML = (withBlank ? '<option value="">不选</option>' : '') +
        (data.perf_modules || []).map((name) =>
          '<option value="' + esc(name) + '">' + esc(name) + '</option>').join('');
      sel.value = (data.perf_modules || []).includes(current) ? current : '';
    };
    fill('report-module-a', true);
    fill('report-module-b', true);
    const long = $('report-long');
    long.innerHTML = '<option value="">不选</option>' +
      (data.long_sessions || []).map((s) =>
        '<option value="' + esc(s.id) + '">' + esc(s.id) + ' · ' +
        esc(s.device || '—') + ' · ' + (s.samples || 0) + ' 样本</option>').join('');
  }

  async function loadReportHistory() {
    const data = await api('/api/test/reports?limit=100');
    state.reportItems = data.items || [];
    $('report-list-meta').textContent = '共 ' + (data.total || 0) + ' 份';
    const canManage = state.role === 'admin' || state.role === 'lead';
    $('report-rows').innerHTML = state.reportItems.map((item) => {
      const actions = ['<a class="btn" href="' + item.download_url + '">下载</a>'];
      if (canManage && item.source_url) {
        actions.push('<a class="btn" href="' + item.source_url + '">源文件</a>');
      }
      if (canManage) {
        actions.push('<button class="btn danger" data-report-delete="' +
          item.id + '">删除</button>');
      }
      const sizeText = item.source_size_label &&
        item.source_size_label !== '—'
        ? item.size_label + '（源 ' + item.source_size_label + '）'
        : item.size_label;
      return '<tr><td>' + item.id + '</td><td>' +
        (item.defect_mode === 'customer' ? '客户清单' : '系统缺陷') + '</td><td>' +
        esc(item.project_name) + ' / ' + esc(item.version_name) + '</td><td>' +
        esc(item.period_start) + ' ~ ' + esc(item.period_end) + '</td><td>' +
        esc(item.cutoff_at) + '</td><td>' + esc(sizeText) + '</td><td>' +
        esc(item.created_by_name || '—') + '</td><td>' +
        fmtTime(item.created_at) + '</td><td>' + actions.join(' ') +
        '</td></tr>';
    }).join('') || '<tr><td colspan="9">暂无报告</td></tr>';
  }

  async function generateReport() {
    if (state.reportLoading) return;
    const mode = $('report-mode').value;
    const fd = new FormData();
    fd.append('project_id', $('report-project').value || '');
    fd.append('version_id', $('report-version').value || '');
    fd.append('date_from', $('report-from').value || '');
    fd.append('date_to', $('report-to').value || '');
    fd.append('cutoff', ($('report-cutoff').value || '').replace('T', ' '));
    fd.append('defect_mode', mode);
    const modules = [$('report-module-a').value, $('report-module-b').value]
      .filter((v, i, arr) => v && arr.indexOf(v) === i);
    fd.append('perf_modules', JSON.stringify(modules));
    fd.append('long_session_id', $('report-long').value || '');
    const file = $('report-file').files[0];
    if (mode === 'customer') {
      if (!file) { toast('请选择客户清单', true); return; }
      fd.append('customer_file', file, file.name);
    }
    const button = $('report-generate');
    state.reportLoading = true;
    button.disabled = true;
    const old = button.textContent;
    button.textContent = '生成中…';
    try {
      const resp = await fetch('/api/test/reports', {
        method: 'POST', body: fd, credentials: 'same-origin',
        headers: { 'X-CSRF-Token': cookieValue('perfbox_csrf') },
      });
      let data = {};
      try { data = await resp.json(); } catch (err) { data = {}; }
      if (!resp.ok) {
        throw new Error(data.message || data.error || ('HTTP ' + resp.status));
      }
      toast('报告已生成');
      await loadReportHistory();
      if (data.report && data.report.download_url) {
        const a = document.createElement('a');
        a.href = data.report.download_url;
        a.click();
      }
    } catch (err) {
      toast('生成失败：' + err.message, true);
    } finally {
      state.reportLoading = false;
      button.disabled = false;
      button.textContent = old;
    }
  }

  function bindReports() {
    $('report-project').addEventListener('change', () => {
      loadReportVersions().catch((err) => toast(err.message, true));
    });
    $('report-version').addEventListener('change', () => {
      loadReportOptions().catch((err) => toast(err.message, true));
    });
    ['report-from', 'report-to', 'report-cutoff'].forEach((id) => {
      $(id).addEventListener('change', () => {
        if (id === 'report-to') {
          $('report-cutoff').value = $('report-to').value + 'T23:59';
        }
        loadReportOptions().catch(() => {});
      });
    });
    $('report-mode').addEventListener('change', () => {
      $('report-file-wrap').hidden = $('report-mode').value !== 'customer';
    });
    $('report-generate').addEventListener('click', generateReport);
    $('report-rows').addEventListener('click', async (ev) => {
      const button = ev.target.closest('[data-report-delete]');
      if (!button) return;
      if (!confirm('删除这份报告及其客户源文件？')) return;
      try {
        await api('/api/test/reports/' + button.dataset.reportDelete,
                  { method: 'DELETE' });
        toast('已删除');
        await loadReportHistory();
      } catch (err) { toast(err.message, true); }
    });
  }

  function bindTabs() {
    // 导航由 sidebar.js 统一渲染，用事件委托保证异步渲染后也能切换。
    document.addEventListener('click', (ev) => {
      const tab = ev.target.closest('.tab[data-tab]');
      if (!tab) return;
      ev.preventDefault();
      showTab(tab.dataset.tab);
    });
    window.addEventListener('hashchange', () => {
      const route = parseHash(location.hash);
      if (route.tab === 'stats') {
        state.statsTab = route.sub || 'summary';
        if (route.qs) applyErrQuery(route.qs);
      }
      showTab(route.tab, true);
    });
    $('storage-go').addEventListener('click', () => {
      const tab = document.querySelector('.tab[data-tab="results"]');
      if (tab) tab.click();
    });
    $('storage-refresh').addEventListener('click', () => loadStorage());
    $('storage-page-refresh').addEventListener('click', () => loadStoragePage());
    document.querySelectorAll('[data-storage-tab]').forEach((tab) => {
      tab.addEventListener('click', () => switchStorageTab(tab.dataset.storageTab));
    });
    $('storage-policy-edit').addEventListener('click', openPolicyModal);
    $('storage-policy-cancel').addEventListener('click', () => {
      $('storage-policy-modal').hidden = true;
    });
    $('storage-policy-preview-btn').addEventListener('click', () => {
      previewPolicy().catch((err) => toast(err.message, true));
    });
    $('storage-policy-save').addEventListener('click', () => {
      savePolicy().catch((err) => toast(err.message, true));
    });
    $('storage-purge-preview').addEventListener('click', () => {
      previewManualPurge().catch((err) => toast(err.message, true));
    });
    $('storage-purge-run').addEventListener('click', () => {
      runManualPurge().catch((err) => toast(err.message, true));
    });
    $('storage-purge-cancel').addEventListener('click', () => {
      $('storage-purge-confirm').hidden = true;
    });
    $('storage-recycle-refresh').addEventListener('click', () => {
      loadStorageRecycle().catch((err) => toast(err.message, true));
    });
    $('storage-export-create').addEventListener('click', () => {
      createExport().catch((err) => toast(err.message, true));
    });
    for (const [pid, vid] of [['storage-purge-project', 'storage-purge-version'],
                              ['storage-export-project', 'storage-export-version']]) {
      $(pid).addEventListener('change', () => refillStorageVersions($(pid), $(vid)));
    }
    $('storage-recycle-rows').addEventListener('click', (event) => {
      const btn = event.target.closest('[data-restore]');
      if (btn && !btn.disabled) {
        restoreRecycle(btn.dataset.restore).catch((err) => toast(err.message, true));
      }
    });
  }

  function bindCaseEvents() {
    $('case-search').addEventListener('click', () => loadCases().catch((e) => toast(e.message, true)));
    $('case-q').addEventListener('keydown', (e) => { if (e.key === 'Enter') $('case-search').click(); });
    $('case-project').addEventListener('change', () => {
      state.projectId = Number($('case-project').value) || 0;
      state.versionId = 0;
      state.assign.versionId = 0;
      fillScopeSelects();
      fillAssignScope();
      loadCases().catch((e) => toast(e.message, true));
      reloadActiveScope();
    });
    $('case-version').addEventListener('change', () => {
      state.versionId = Number($('case-version').value) || 0;
      $('case-include-dropped').value = '';
      fillScopeSelects();
      fillAssignScope();
      loadCases().catch((e) => toast(e.message, true));
      reloadActiveScope();
    });
    $('case-include-dropped').addEventListener('change', () =>
      loadCases().catch((e) => toast(e.message, true)));
    $('case-new').addEventListener('click', () => openCaseModal(null));
    $('case-cancel').addEventListener('click', () => { $('case-modal').hidden = true; });
    $('case-save').addEventListener('click', saveCase);
    $('case-import').addEventListener('click', openImportModal);
    $('case-version-manage').addEventListener('click', () => openVersionModal());
    $('tree-refresh').addEventListener('click', () => {
      tree.cases.clear();
      tree.pull = null;
      loadBootstrap().catch((e) => toast(e.message, true));
    });
    $('scope-manage').addEventListener('click', () =>
      openScopeModal().catch((e) => toast(e.message, true)));
    $('scope-close').addEventListener('click', () => { $('scope-modal').hidden = true; });
    $('project-add').addEventListener('click', createProjectFromScope);
    $('version-add').addEventListener('click', createVersionFromScope);
    $('proj-rows').addEventListener('click', (event) => {
      const pick = event.target.closest('[data-pick-project]');
      const rename = event.target.closest('[data-rename-project]');
      const toggle = event.target.closest('[data-toggle-project]');
      if (pick) {
        state.scopeProjectId = Number(pick.dataset.pickProject) || 0;
        renderProjects();
        loadScopeVersions().catch((e) => toast(e.message, true));
      } else if (rename) {
        renameProject(Number(rename.dataset.renameProject) || 0);
      } else if (toggle) {
        toggleProject(Number(toggle.dataset.toggleProject) || 0,
          !Number(toggle.dataset.active));
      }
    });
    $('ver-rows').addEventListener('click', (event) => {
      const open = event.target.closest('[data-open-version]');
      const archive = event.target.closest('[data-archive-version]');
      if (open) {
        openVersionFromScope(Number(open.dataset.openVersion) || 0);
      } else if (archive) {
        toggleVersionArchive(Number(archive.dataset.archiveVersion) || 0,
          archive.dataset.state);
      }
    });
    $('import-cancel').addEventListener('click', () => { $('import-modal').hidden = true; });
    $('import-preview').addEventListener('click', previewImport);
    $('import-commit').addEventListener('click', commitImport);
    $('import-template').addEventListener('click', downloadImportTemplate);
    $('import-file').addEventListener('change', () => {
      state.importDigest = '';
      $('import-commit').disabled = true;
      $('import-summary').hidden = true;
      $('import-preview-wrap').hidden = true;
      $('import-errors').innerHTML = '';
      $('import-msg').textContent = '';
    });
    $('import-mode').addEventListener('change', () => {
      state.importDigest = '';
      $('import-commit').disabled = true;
      $('import-msg').textContent = '重复策略已变化，请重新预览。';
    });

    $('case-rows').addEventListener('click', async (event) => {
      const edit = event.target.closest('[data-edit-case]');
      const toggle = event.target.closest('[data-toggle-case]');
      const drop = event.target.closest('[data-drop-case]');
      const restore = event.target.closest('[data-restore-case]');
      try {
        if (edit) {
          const id = Number(edit.dataset.editCase);
          const found = state.cases.find((c) => c.id === id);
          if (found) openCaseModal(found);
        } else if (toggle) {
          const id = Number(toggle.dataset.toggleCase);
          await api('/api/test/cases/' + id, {
            method: 'PUT',
            body: JSON.stringify({ enabled: toggle.dataset.enabled === '1' ? 0 : 1,
              version_id: state.versionId }),
          });
          toast('状态已更新');
          await loadCases();
        } else if (drop) {
          if (!confirm('把该用例标记为「本版不要」？基线内容不受影响，可撤销。')) return;
          await api('/api/test/cases/' + drop.dataset.dropCase + '?version_id=' + state.versionId,
            { method: 'DELETE' });
          toast('已标记本版不要');
          await loadCases();
          if (!$('version-modal').hidden) await loadVersionModal();
        } else if (restore) {
          await api('/api/test/cases/' + restore.dataset.restoreCase + '/restore', {
            method: 'POST', body: JSON.stringify({ version_id: state.versionId }),
          });
          toast('已撤销剔除');
          await loadCases();
          if (!$('version-modal').hidden) await loadVersionModal();
        }
      } catch (err) { toast(err.message, true); }
    });
  }

  function bindVersionEvents() {
    $('version-close').addEventListener('click', () => { $('version-modal').hidden = true; });
    $('version-append').addEventListener('click', appendToVersion);
    $('version-create').addEventListener('click', createVersion);
    $('version-unpull-all').addEventListener('click', () => {
      document.querySelectorAll('[data-pull]').forEach((box) => { box.checked = true; });
    });
  }

  function bindAssignEvents() {
    $('assign-project').addEventListener('change', () => {
      state.projectId = Number($('assign-project').value) || 0;
      state.versionId = 0;
      state.assign.projectId = state.projectId;
      state.assign.versionId = 0;
      state.assign.page = 1;
      state.assign.picked.clear();
      state.assign.nodes.clear();
      state.assign.type = '';
      fillScopeSelects();
      fillAssignScope();
      loadCases().catch((e) => toast(e.message, true));
      loadAssignAll().catch((e) => toast(e.message, true));
      loadAssignments().catch((e) => toast(e.message, true));
    });
    $('assign-version-select').addEventListener('change', () => {
      state.assign.versionId = Number($('assign-version-select').value) || 0;
      state.versionId = state.assign.versionId;
      state.assign.page = 1;
      state.assign.picked.clear();
      fillScopeSelects();
      fillAssignScope();
      loadCases().catch((e) => toast(e.message, true));
      loadAssignAll().catch((e) => toast(e.message, true));
      loadAssignments().catch((e) => toast(e.message, true));
    });
    $('assign-types').addEventListener('click', (event) => {
      const chip = event.target.closest('[data-type]');
      if (!chip) return;
      state.assign.type = chip.dataset.type === 'all' ? '' : chip.dataset.type;
      state.assign.page = 1;
      state.assign.picked.clear();
      renderAssignTypes();
      loadAssignAll().catch((e) => toast(e.message, true));
    });
    $('assign-tree').addEventListener('change', (event) => {
      const box = event.target.closest('[data-node]');
      if (!box) return;
      let path;
      try { path = JSON.parse(box.dataset.node); } catch (err) { return; }
      const key = path.join(SEP);
      const descendants = (candidate) => candidate === key ||
        candidate.startsWith(key + SEP);
      if (box.checked) {
        Array.from(state.assign.nodes).forEach((k) => {
          if (descendants(k) && k !== key) state.assign.nodes.delete(k);
        });
        state.assign.nodes.add(key);
      } else {
        Array.from(state.assign.nodes).forEach((k) => {
          if (descendants(k)) state.assign.nodes.delete(k);
        });
      }
      state.assign.page = 1;
      state.assign.picked.clear();
      renderAssignTree();
      loadAssignAll().catch((e) => toast(e.message, true));
    });
    let filterTimer = 0;
    $('assign-filter').addEventListener('input', () => {
      clearTimeout(filterTimer);
      filterTimer = setTimeout(() => {
        state.assign.page = 1;
        state.assign.picked.clear();
        loadAssignAll().catch((e) => toast(e.message, true));
      }, 260);
    });
    $('assign-page-size').addEventListener('change', () => {
      state.assign.pageSize = Number($('assign-page-size').value) || 50;
      state.assign.page = 1;
      state.assign.picked.clear();
      loadAssignAll().catch((e) => toast(e.message, true));
    });
    $('assign-prev').addEventListener('click', () => {
      if (state.assign.page <= 1) return;
      state.assign.page -= 1;
      loadAssignAll().catch((e) => toast(e.message, true));
    });
    $('assign-next').addEventListener('click', () => {
      const pages = Math.max(1, Math.ceil(state.assign.total / state.assign.pageSize));
      if (state.assign.page >= pages) return;
      state.assign.page += 1;
      loadAssignAll().catch((e) => toast(e.message, true));
    });
    $('assign-case-rows').addEventListener('change', (event) => {
      const box = event.target.closest('[data-assign-case]');
      if (!box) return;
      const id = Number(box.dataset.assignCase);
      if (box.checked) state.assign.picked.add(id); else state.assign.picked.delete(id);
      renderAssignCases();
    });
    $('assign-check-page').addEventListener('change', () => {
      const checked = $('assign-check-page').checked;
      state.assign.rows.forEach((c) => {
        if (checked) state.assign.picked.add(c.id); else state.assign.picked.delete(c.id);
      });
      renderAssignCases();
    });
    $('assign-scope-tabs').addEventListener('click', (event) => {
      const tab = event.target.closest('[data-scope]');
      if (!tab || tab.dataset.scope === state.assign.scope) return;
      state.assign.scope = tab.dataset.scope;
      Array.from($('assign-scope-tabs').querySelectorAll('.scope-tab'))
        .forEach((el) => el.classList.toggle('active', el === tab));
      state.assign.page = 1;
      state.assign.picked.clear();
      $('assign-hint').textContent = '';
      loadAssignAll().catch((e) => toast(e.message, true));
    });
    $('assign-all-page').addEventListener('click', () => {
      state.assign.rows.forEach((c) => state.assign.picked.add(c.id));
      renderAssignCases();
    });
    $('assign-invert').addEventListener('click', () => {
      state.assign.rows.forEach((c) => {
        if (state.assign.picked.has(c.id)) state.assign.picked.delete(c.id);
        else state.assign.picked.add(c.id);
      });
      renderAssignCases();
    });
    $('assign-all-filtered').addEventListener('click', async () => {
      try {
        const data = await api('/api/test/cases/ids?' + assignFilterParams().toString());
        state.assign.picked = new Set(data.ids || []);
        renderAssignCases();
        toast('已按筛选结果勾选 ' + state.assign.picked.size + ' 条');
      } catch (err) { toast(err.message, true); }
    });
    $('assign-clear').addEventListener('click', () => {
      state.assign.picked.clear();
      renderAssignCases();
    });
    $('assign-person').addEventListener('change', () => {
      loadAssignments().catch((e) => toast(e.message, true));
    });
    ASSIGN_FILTER_IDS.forEach((id) => {
      const el = $(id);
      if (!el) return;
      el.addEventListener('input', renderAssignRows);
      el.addEventListener('change', renderAssignRows);
    });
    $('af-reset').addEventListener('click', () => {
      ASSIGN_FILTER_IDS.forEach((id) => { if ($(id)) $(id).value = ''; });
      renderAssignRows();
    });
    $('assign-submit').addEventListener('click', submitAssignments);
    $('assign-rows').addEventListener('click', async (event) => {
      const caseLink = event.target.closest('[data-case-detail]');
      if (caseLink) {
        openCaseDetail(parseInt(caseLink.dataset.caseDetail, 10))
          .catch((err) => toast(err.message, true));
        return;
      }
      const cancel = event.target.closest('[data-cancel-assign]');
      if (!cancel) return;
      try {
        await api('/api/test/assignments/' + cancel.dataset.cancelAssign, { method: 'DELETE' });
        toast('已取消分配');
        await loadAssignments();
      } catch (err) { toast(err.message, true); }
    });
  }

  function bindResultEvents() {
    document.querySelectorAll('.th-filter').forEach((btn) => {
      btn.addEventListener('click', (event) => {
        event.stopPropagation();
        if (!$('col-filter').hidden && colFilterCol === btn.dataset.col) {
          closeColFilter();
          return;
        }
        openColFilter(btn.dataset.col, btn);
      });
    });
    $('cf-apply').addEventListener('click', applyColFilter);
    $('cf-clear').addEventListener('click', clearColFilter);
    document.addEventListener('click', (event) => {
      if ($('col-filter').hidden) return;
      if (event.target.closest('#col-filter') || event.target.closest('.th-filter')) return;
      closeColFilter();
    });
    document.addEventListener('keydown', (event) => {
      if (event.key === 'Escape' && !$('col-filter').hidden) closeColFilter();
    });
    $('result-project').addEventListener('change', () => {
      // 换项目后同步全局范围（用例树/分配页一起跟着变），版本回落到该项目的基线。
      state.projectId = Number($('result-project').value) || 0;
      state.versionId = 0;
      fillScopeSelects();
      fillResultScope();
      loadCases().catch((e) => toast(e.message, true));
      state.resultPage = 1;
      loadResults().catch((e) => toast(e.message, true));
    });
    $('result-version').addEventListener('change', () => {
      state.versionId = Number($('result-version').value) || 0;
      fillScopeSelects();
      fillResultScope();
      loadCases().catch((e) => toast(e.message, true));
      state.resultPage = 1;
      loadResults().catch((e) => toast(e.message, true));
    });
    $('result-search').addEventListener('click', () => {
      state.resultPage = 1;
      loadResults().catch((e) => toast(e.message, true));
    });
    $('result-q').addEventListener('keydown', (event) => {
      if (event.key === 'Enter') {
        state.resultPage = 1;
        loadResults().catch((e) => toast(e.message, true));
      }
    });
    $('result-today').addEventListener('click', () => {
      const now = new Date();
      $('result-date').value = now.getFullYear() + '-' +
        String(now.getMonth() + 1).padStart(2, '0') + '-' + String(now.getDate()).padStart(2, '0');
      state.resultPage = 1;
      loadResults().catch((e) => toast(e.message, true));
    });
    $('result-export').addEventListener('click', () => {
      exportResults($('result-export')).catch((e) => toast(e.message, true));
    });
    $('result-prev').addEventListener('click', () => {
      if (state.resultPage <= 1) return;
      state.resultPage -= 1;
      loadResults().catch((e) => toast(e.message, true));
    });
    $('result-next').addEventListener('click', () => {
      if (state.resultPage * state.resultPageSize >= state.resultTotal) return;
      state.resultPage += 1;
      loadResults().catch((e) => toast(e.message, true));
    });
    $('result-page-size').addEventListener('change', () => {
      state.resultPageSize = Number($('result-page-size').value) || 50;
      state.resultPage = 1;
      loadResults().catch((e) => toast(e.message, true));
    });
    $('result-rows').addEventListener('click', (event) => {
      const caseLink = event.target.closest('[data-case]');
      if (caseLink) {
        openCaseDetail(parseInt(caseLink.dataset.case, 10))
          .catch((e) => toast(e.message, true));
        return;
      }
      const dupBug = event.target.closest('[data-dup-bug]');
      if (dupBug) {
        const bugId = parseInt(dupBug.dataset.dupBug, 10);
        if (bugId > 0) openBug(bugId).catch((e) => toast(e.message, true));
        return;
      }
      const logs = event.target.closest('[data-logs]');
      if (logs) {
        openLogs(logs.dataset.logs);
        return;
      }
      const videoDel = event.target.closest('[data-video-del]');
      if (videoDel) {
        deleteRunVideo(videoDel.dataset.videoDel);
        return;
      }
      const history = event.target.closest('[data-history]');
      if (history) {
        openHistory(parseInt(history.dataset.history, 10))
          .catch((e) => toast(e.message, true));
        return;
      }
      const pack = event.target.closest('[data-package]');
      if (pack) {
        packageRun(pack.dataset.package, pack);
        return;
      }
      const reveal = event.target.closest('[data-reveal]');
      if (reveal) {
        revealPackage(reveal.dataset.reveal);
        return;
      }
      const evidence = event.target.closest('[data-evidence]');
      if (evidence) {
        toggleEvidence(evidence.dataset.evidence).catch((e) => toast(e.message, true));
        return;
      }
      const play = event.target.closest('[data-play]');
      if (!play) return;
      const src = play.dataset.play;
      $('video-player').src = src + (src.includes('?') ? '&' : '?') +
        'token=' + encodeURIComponent(TOKEN);
      $('video-title').textContent = '执行视频';
      $('video-error').hidden = true;
      $('video-error').textContent = '';
      $('video-modal').hidden = false;
    });
    $('video-player').addEventListener('loadedmetadata', () => {
      $('video-error').hidden = true;
    });
    // A blank player used to be silent: surface the decode failure and the HTTP
    // status so a truncated/fake mp4 is distinguishable from a 401/404.
    $('video-player').addEventListener('error', async () => {
      const video = $('video-player');
      const reasons = {
        1: '加载被中止', 2: '网络错误，视频没有取到',
        3: '解码失败，文件可能不完整', 4: '格式不支持或文件不完整，无法播放',
      };
      const code = video.error ? video.error.code : 0;
      let text = '视频无法播放：' + (reasons[code] || '未知错误');
      try {
        const resp = await fetch(video.currentSrc || video.src, { method: 'HEAD' });
        const size = resp.headers.get('Content-Length');
        text += resp.ok
          ? '（HTTP ' + resp.status + '，' + (resp.headers.get('Content-Type') || '未知类型') +
            (size ? '，' + size + ' 字节' : '') + '；服务端正常返回，通常是文件本身缺 moov/mdat）'
          : '（HTTP ' + resp.status + '）';
      } catch (err) {
        text += '（HEAD 请求失败：' + err.message + '）';
      }
      $('video-error').textContent = text;
      $('video-error').hidden = false;
    });
    $('video-close').addEventListener('click', () => {
      $('video-player').pause();
      $('video-player').removeAttribute('src');
      $('video-error').hidden = true;
      $('video-modal').hidden = true;
    });
    $('history-close').addEventListener('click', () => { $('history-modal').hidden = true; });
    $('case-view-close').addEventListener('click', () => { $('case-view-modal').hidden = true; });
    $('history-rows').addEventListener('click', (event) => {
      const logs = event.target.closest('[data-logs]');
      if (logs) {
        openLogs(logs.dataset.logs);
        return;
      }
      const videoDel = event.target.closest('[data-video-del]');
      if (videoDel) {
        deleteRunVideo(videoDel.dataset.videoDel);
        return;
      }
      const play = event.target.closest('[data-play]');
      if (!play) return;
      const src = play.dataset.play;
      $('video-player').src = src + (src.includes('?') ? '&' : '?') +
        'token=' + encodeURIComponent(TOKEN);
      $('video-title').textContent = '执行视频';
      $('video-modal').hidden = false;
    });
    $('log-close').addEventListener('click', () => { $('log-modal').hidden = true; });
    $('log-rows').addEventListener('click', async (event) => {
      const download = event.target.closest('[data-log-dl]');
      if (download) {
        window.location.href = withToken(download.dataset.logDl);
        return;
      }
      const open = event.target.closest('[data-log-open]');
      if (!open) return;
      const pre = $('log-view');
      pre.hidden = false;
      pre.textContent = '读取中…';
      try {
        const resp = await fetch(withToken(open.dataset.logOpen));
        if (!resp.ok) throw new Error('HTTP ' + resp.status);
        if (typeof DecompressionStream !== 'function') {
          throw new Error('当前浏览器不支持在线解压，请用“下载”');
        }
        const stream = resp.body.pipeThrough(new DecompressionStream('gzip'));
        let text = await new Response(stream).text();
        if (text.length > 400000) text = text.slice(0, 400000) + '\n…（已截断）';
        pre.textContent = text || '（这一段的压缩包是空的）';
        pre.scrollTop = 0;
      } catch (err) {
        pre.textContent = '无法查看：' + err.message;
      }
    });
    $('log-delete').addEventListener('click', async () => {
      const runId = $('log-delete').dataset.run;
      if (!runId) return;
      if (!confirm('将删除该次执行（run）的全部日志段，不可恢复。继续？')) return;
      try {
        await api('/api/test/logs/' + encodeURIComponent(runId), { method: 'DELETE' });
        $('log-modal').hidden = true;
        toast('日志已删除');
        await loadResults();
        if (!$('history-modal').hidden && state.logCaseId) {
          await openHistory(state.logCaseId);
        }
      } catch (err) {
        toast(err.message, true);
      }
    });
  }

  function bindPersonEvents() {
    $('person-add').addEventListener('click', async () => {
      const name = $('person-name').value.trim();
      if (!name) return toast('姓名不能为空', true);
      try {
        await api('/api/test/persons', {
          method: 'POST',
          body: JSON.stringify({ name: name, code: $('person-code').value.trim() }),
        });
        $('person-name').value = '';
        $('person-code').value = '';
        toast('人员已添加');
        await loadBootstrap();
      } catch (err) { toast(err.message, true); }
    });
    $('person-rows').addEventListener('click', async (event) => {
      const toggle = event.target.closest('[data-toggle-person]');
      if (!toggle) return;
      try {
        await api('/api/test/persons/' + toggle.dataset.togglePerson, {
          method: 'PUT',
          body: JSON.stringify({ active: toggle.dataset.active === '1' ? 0 : 1 }),
        });
        await loadBootstrap();
      } catch (err) { toast(err.message, true); }
    });
  }

  function bindStationEvents() {
    $('station-add').addEventListener('click', async () => {
      const name = $('station-name').value.trim();
      const device = $('station-device').value;
      if (!name || !device) return toast('工位名和设备都要选', true);
      try {
        await api('/api/test/stations', {
          method: 'POST', body: JSON.stringify({ name: name, device: device }),
        });
        $('station-name').value = '';
        toast('工位已添加');
        await loadBootstrap();
      } catch (err) { toast(err.message, true); }
    });
    $('station-rows').addEventListener('click', async (event) => {
      const renameOpen = event.target.closest('[data-rename-station]');
      if (renameOpen) {
        state.rename = Number(renameOpen.dataset.renameStation);
        state.rebind = null;
        renderStations();
        const input = $('station-rows').querySelector('[data-rename-input]');
        if (input) { input.focus(); input.select(); }
        return;
      }
      const renameCancel = event.target.closest('[data-rename-cancel]');
      if (renameCancel) {
        state.rename = null;
        renderStations();
        return;
      }
      const renameSave = event.target.closest('[data-rename-save]');
      if (renameSave) {
        const sid = Number(renameSave.dataset.renameSave);
        const station = state.stations.find((s) => s.id === sid) || {};
        const input = $('station-rows').querySelector('[data-rename-input]');
        const name = (input ? input.value : '').trim();
        if (!name) return toast('工位名不能为空', true);
        if (name === (station.name || '')) {
          return toast('名字没变，改完再保存', true);
        }
        if (!confirm('把工位「' + (station.name || '') + '」改名为「' + name +
                     '」？分配任务里显示的工位名会一起变。')) return;
        renameSave.disabled = true;
        try {
          await api('/api/test/stations/' + sid, {
            method: 'PUT', body: JSON.stringify({ name: name }),
          });
          state.rename = null;
          toast('工位已改名为 ' + name);
          await loadBootstrap();
          if (state.home) await loadHome();
        } catch (err) {
          renameSave.disabled = false;
          toast(err.message, true);
        }
        return;
      }
      const open = event.target.closest('[data-rebind-station]');
      if (open) {
        state.rebind = Number(open.dataset.rebindStation);
        state.rename = null;
        renderStations();
        return;
      }
      const cancel = event.target.closest('[data-rebind-cancel]');
      if (cancel) {
        state.rebind = null;
        renderStations();
        return;
      }
      const save = event.target.closest('[data-rebind-save]');
      if (save) {
        const sid = Number(save.dataset.rebindSave);
        const station = state.stations.find((s) => s.id === sid) || {};
        const select = $('station-rows').querySelector('[data-rebind-select]');
        const device = select ? select.value : '';
        if (!device) return toast('先选一台设备', true);
        if (device === station.device) return toast('和现在绑的是同一台，换一台再保存', true);
        save.disabled = true;
        try {
          await api('/api/test/stations/' + sid, {
            method: 'PUT', body: JSON.stringify({ device: device }),
          });
          state.rebind = null;
          toast('已改绑到 ' + device);
          await loadBootstrap();
          // 灯的状态要立刻跟着变，不等首页那 5 秒轮询
          if (state.home) await loadHome();
          if ($('sheet-stations').classList.contains('active')) loadConnections().catch(() => {});
        } catch (err) {
          save.disabled = false;
          toast(err.message, true);
        }
        return;
      }
      const del = event.target.closest('[data-del-station]');
      if (!del) return;
      if (!confirm('删除该工位？已有执行记录的工位不能删除。')) return;
      try {
        await api('/api/test/stations/' + del.dataset.delStation, { method: 'DELETE' });
        if (state.rebind === Number(del.dataset.delStation)) state.rebind = null;
        toast('工位已删除');
        await loadBootstrap();
      } catch (err) { toast(err.message, true); }
    });
    $('conn-rows').addEventListener('click', (event) => {
      const btn = event.target.closest('[data-conn-detail]');
      if (!btn) return;
      const key = btn.dataset.connDetail + ':' + btn.dataset.connKind;
      state.connOpen = state.connOpen === key ? '' : key;
      renderConnections();
    });
  }

  // ---------------------------------------------------------------------
  // M1: current account, role visibility
  // ---------------------------------------------------------------------
  async function loadMe() {
    try {
      const me = await api('/api/auth/me');
      state.me = me;
      state.role = me.role || 'tester';
      state.permissions = me.permissions || null;
      const person = me.person || {};
      $('side-user-name').textContent = me.legacy
        ? '兼容模式（共享 token）'
        : (person.name || person.username || '已登录') +
          ' · ' + (ROLE_TEXT[state.role] || state.role);
      applyRole(me);
    } catch (err) {
      $('side-user-name').textContent = '未登录';
    }
  }

  const ROLE_TEXT = { admin: '管理员', lead: '测试负责人', tester: '测试员' };

  function applyRole(me) {
    if (!me || me.legacy) return; // 旧共享 token：保持原有全部入口可用
    const perms = me.permissions || {};
    document.querySelectorAll('[data-perm]').forEach((el) => {
      const key = el.dataset.perm;
      el.hidden = !perms[key];
    });
    document.querySelectorAll('[data-roles]').forEach((el) => {
      const roles = (el.dataset.roles || '').split(',');
      el.hidden = roles.indexOf(me.role) < 0;
    });
    // 测试员没有首页/看板权限时，默认落在“我的测试结果”。
    if ($('sheet-home').classList.contains('active') && !perms.view_board) {
      const results = document.querySelector('.tab[data-tab="results"]');
      if (results) results.click();
    }
    if (!perms.manage_accounts && $('sheet-accounts')) {
      $('sheet-accounts').classList.remove('active');
    }
    if (!perms.manage_projects) {
      ['scope-manage', 'case-version-manage', 'project-add', 'version-add']
        .forEach((id) => { if ($(id)) $(id).hidden = true; });
    }
  }

  // ---------------------------------------------------------------------
  // M4: defects
  // ---------------------------------------------------------------------
  const BUG_NEXT = {
    pending: [['confirmed', '确认'], ['rejected', '拒绝']],
    confirmed: [['fixing', '开始修复'], ['rejected', '拒绝']],
    fixing: [['verifying', '改为待验证'], ['rejected', '拒绝']],
    verifying: [['closed', '关闭'], ['fixing', '重新修复']],
    closed: [['confirmed', '重新打开']],
    rejected: [['pending', '重新打开']],
  };

  // 回归状态：none 未分配 / todo 待回归 / doing 回归中 / passed 通过 / failed 不通过
  const REG_STATE_TEXT = {
    none: '未分配', todo: '待回归', doing: '回归中',
    passed: '回归通过', failed: '回归不通过', cancelled: '已取消',
  };

  function regBadge(reg) {
    const st = (reg && reg.state) || 'none';
    const cls = { todo: 'running', doing: 'running', passed: '', failed: 'fail' }[st] || '';
    const who = (reg && reg.person_name) ? ' · ' + esc(reg.person_name) : '';
    return '<span class="status-tag ' + cls + '">' + esc(REG_STATE_TEXT[st] || st) +
      '</span>' + who;
  }

  function canAssignRegression() {
    return state.role === 'admin' || state.role === 'lead';
  }

  function can(key) {
    if (!state.me || state.me.legacy) return true;
    return !!(state.permissions && state.permissions[key]);
  }

  function versionOptions(projectId, keep) {
    const list = state.versions.filter((v) => !projectId || v.project_id === projectId);
    return ['<option value="">全部版本</option>'].concat(list.map((v) =>
      '<option value="' + v.id + '">' + esc(v.name) +
      (v.kind === 'baseline' ? '（基线）' : '') + '</option>')).join('');
  }

  function fillBugScope() {
    const project = $('bug-project');
    if (!project) return;
    const keepP = project.value;
    project.innerHTML = ['<option value="">全部项目</option>'].concat(
      state.projects.map((p) => '<option value="' + p.id + '">' + esc(p.name) + '</option>')
    ).join('');
    project.value = keepP;
    const keepV = $('bug-version').value;
    $('bug-version').innerHTML = versionOptions(Number(project.value) || 0);
    $('bug-version').value = keepV;
    const statP = $('stat-project');
    if (statP) {
      const keep = statP.value;
      statP.innerHTML = ['<option value="">全部项目</option>'].concat(
        state.projects.map((p) => '<option value="' + p.id + '">' + esc(p.name) + '</option>')
      ).join('');
      statP.value = keep;
      const keepS = $('stat-version').value;
      $('stat-version').innerHTML = versionOptions(Number(statP.value) || 0);
      $('stat-version').value = keepS;
    }
    const bnCase = $('bn-case');
    if (bnCase) {
      const keep = bnCase.value;
      bnCase.innerHTML = ['<option value="">不关联</option>'].concat(
        (state.cases || []).slice(0, 500).map((c) =>
          '<option value="' + c.id + '">' + esc((c.case_no || '#' + c.id) + ' ' +
            (c.title || '')) + '</option>')).join('');
      bnCase.value = keep;
    }
    const bnVer = $('bn-version');
    if (bnVer) {
      const keep = bnVer.value;
      bnVer.innerHTML = ['<option value="">不指定版本</option>'].concat(
        (state.versions || []).map((v) =>
          '<option value="' + v.id + '">' + esc(v.name) +
          (v.kind === 'baseline' ? '（基线）' : '') + '</option>')).join('');
      if (Array.from(bnVer.options).some((o) => o.value === keep)) bnVer.value = keep;
    }
    const cust = $('bug-customer');
    if (cust) {
      const keep = cust.value;
      cust.innerHTML = ['<option value="">全部客户</option>'].concat(
        (state.bugCustomers || []).map((c) =>
          '<option value="' + c.id + '">' + esc(c.name) + '</option>')).join('');
      if (Array.from(cust.options).some((o) => o.value === keep)) cust.value = keep;
    }
    const batch = $('bug-batch');
    if (batch) {
      const keep = batch.value;
      batch.innerHTML = ['<option value="">全部批次</option>'].concat(
        (state.bugBatches || []).map((b) =>
          '<option value="' + b.id + '">' + esc(b.batch_no || ('#' + b.id)) +
          '</option>')).join('');
      if (Array.from(batch.options).some((o) => o.value === keep)) batch.value = keep;
    }
    const bc = $('batch-customer-filter');
    if (bc) {
      const keep = bc.value;
      bc.innerHTML = ['<option value="">全部客户</option>'].concat(
        (state.bugCustomers || []).map((c) =>
          '<option value="' + c.id + '">' + esc(c.name) + '</option>')).join('');
      if (Array.from(bc.options).some((o) => o.value === keep)) bc.value = keep;
    }
    ['bb-customer', 'bx-customer'].forEach((id) => {
      const el = $(id);
      if (!el) return;
      const keep = el.value;
      el.innerHTML = (id === 'bx-customer'
        ? ['<option value="">沿用当前客户</option>'] : []).concat(
        (state.bugCustomers || []).filter((c) => c.active !== 0).map((c) =>
          '<option value="' + c.id + '">' + esc(c.name) + '</option>')).join('');
      if (Array.from(el.options).some((o) => o.value === keep)) el.value = keep;
    });
  }

  // 缺陷列表表头筛选：控件只读写服务端已有的筛选参数
  // （state / severity / probability / regression / version_id / reporter_person_id / q），
  // 纯前端改动，不需要重启后端。
  function fillBugHeaderFilters() {
    const fill = (id, pairs, placeholder) => {
      const el = $(id);
      if (!el) return;
      const keep = el.value;
      el.innerHTML = '<option value="">' + esc(placeholder) + '</option>' +
        pairs.map((p) => '<option value="' + esc(String(p[0])) + '">' + esc(p[1]) + '</option>').join('');
      if (pairs.some((p) => String(p[0]) === keep)) el.value = keep;
    };
    const pairsOf = (texts) => Object.keys(texts).filter((k) => k !== '').map((k) => [k, texts[k]]);
    fill('bf-state', pairsOf(BUG_STATE_TEXT), '全部状态');
    fill('bf-severity', pairsOf(SEVERITY_TEXT), '全部严重级');
    fill('bf-probability', pairsOf(PROBABILITY_TEXT), '全部概率');
    fill('bf-regression', [['unassigned', '未分配回归'], ['todo', '待回归'], ['doing', '回归中'],
      ['passed', '回归通过'], ['failed', '回归不通过']], '全部回归');
    const pj = Number(($('bug-project') || {}).value) || 0;
    fill('bf-version', (state.versions || []).filter((v) => !pj || v.project_id === pj)
      .map((v) => [String(v.id), v.name + (v.kind === 'baseline' ? '（基线）' : '')]), '全部版本');
    fill('bf-reporter', (state.persons || []).map((p) => [String(p.id), p.name]), '全部提交人');
    // 顶部筛选条 → 表头（同一份取值，两边任何一侧改动都会同步）
    [['bf-state', 'bug-state-filter'], ['bf-severity', 'bug-severity-filter'],
     ['bf-probability', 'bug-probability-filter'], ['bf-regression', 'bug-regression-filter'],
     ['bf-version', 'bug-version'], ['bf-q', 'bug-q']].forEach((pair) => {
      const h = $(pair[0]);
      const t = $(pair[1]);
      if (h && t && String(h.value) !== String(t.value)) h.value = t.value;
    });
  }

  function applyBugHeaderFilter() {
    // 表头控件 → 顶部筛选条（bugQuery 读顶部控件），重置到第 1 页再查
    [['bf-state', 'bug-state-filter'], ['bf-severity', 'bug-severity-filter'],
     ['bf-probability', 'bug-probability-filter'], ['bf-regression', 'bug-regression-filter'],
     ['bf-version', 'bug-version'], ['bf-q', 'bug-q']].forEach((pair) => {
      const h = $(pair[0]);
      const t = $(pair[1]);
      if (h && t) t.value = h.value;
    });
    state.bugPage = 1;
    loadBugs().catch((e) => toast(e.message, true));
  }

  function bindBugHeaderFilters() {
    ['bf-state', 'bf-severity', 'bf-probability', 'bf-regression', 'bf-version', 'bf-reporter']
      .forEach((id) => {
        const el = $(id);
        if (el) el.addEventListener('change', applyBugHeaderFilter);
      });
    const q = $('bf-q');
    if (q) {
      q.addEventListener('change', applyBugHeaderFilter);
      q.addEventListener('keydown', (e) => { if (e.key === 'Enter') applyBugHeaderFilter(); });
    }
  }

  function bugQuery() {
    const params = new URLSearchParams();
    params.set('page', String(state.bugPage));
    params.set('page_size', '50');
    if (state.bugStage) params.set('stage', state.bugStage);
    if ($('bug-state-filter').value) params.set('state', $('bug-state-filter').value);
    if ($('bug-severity-filter').value) params.set('severity', $('bug-severity-filter').value);
    if ($('bug-probability-filter').value) params.set('probability', $('bug-probability-filter').value);
    if ($('bug-regression-filter').value) params.set('regression', $('bug-regression-filter').value);
    if ($('bug-customer') && $('bug-customer').value) params.set('customer_id', $('bug-customer').value);
    if ($('bug-batch') && $('bug-batch').value) params.set('batch_id', $('bug-batch').value);
    if ($('bug-project').value) params.set('project_id', $('bug-project').value);
    if ($('bug-version').value) params.set('version_id', $('bug-version').value);
    if ($('bug-q').value.trim()) params.set('q', $('bug-q').value.trim());
    if ($('bug-order') && $('bug-order').value === 'stage') params.set('order', 'stage');
    if ($('bf-reporter') && $('bf-reporter').value) params.set('reporter_person_id', $('bf-reporter').value);
    if (state.bugFilters.run_id) params.set('run_id', state.bugFilters.run_id);
    return params.toString();
  }

  async function loadBugs() {
    fillBugScope();
    fillBugHeaderFilters();
    const data = await api('/api/test/bugs?' + bugQuery());
    state.bugs = data.bugs || [];
    state.bugTotal = data.total || 0;
    fillBugScope();
    fillBugHeaderFilters();
    const rows = state.bugs.map((b) => {
      const stage = b.stage || '';
      const stay = fmtStay(b.stage_since || b.created_at);
      const overdue = STAGE_OVERDUE_SECONDS[stage] &&
        (Date.now() / 1000 - Number(b.stage_since || b.created_at || 0)) >
        STAGE_OVERDUE_SECONDS[stage];
      const canReview = stage === 'pending_review' && can('review_bugs');
      const canFill = ['to_send', 'sent', 'regress_failed'].includes(stage) &&
        can('fill_external');
      return '<tr>' +
        '<td><input type="checkbox" class="bug-pick" data-id="' + b.id + '"' +
        (state.bugSelected.has(Number(b.id)) ? ' checked' : '') + '></td>' +
        '<td class="mono">' + esc(b.bug_no || ('#' + b.id)) + '</td>' +
        '<td><button class="op-link bug-title" data-bug="' + b.id + '">' +
        esc(b.title) + '</button>' +
        (b.case_no_snapshot ? '<div class="mono">' + esc(b.case_no_snapshot) +
          ' · ' + esc(b.version_name || '未指定版本') + '</div>' : '') + '</td>' +
        '<td><span class="severity-tag ' + esc(b.severity) + '">' +
        esc(SEVERITY_TEXT[b.severity] || b.severity) + '</span></td>' +
        '<td>' + (b.customer_name ? esc(b.customer_name) : '—') +
        (b.issue_no ? '<div class="mono">' + esc(b.issue_no) + '</div>' : '') + '</td>' +
        '<td><span class="stage-tag ' + esc(stage) + '">' +
        esc(BUG_STAGE_TEXT[stage] || '历史数据') + '</span></td>' +
        '<td>' + regBadge(b.regression) + '</td>' +
        '<td>' + esc(b.reporter_name || '—') +
        '<div class="mono">' + esc(b.version_name || '未指定版本') + '</div></td>' +
        '<td class="mono' + (overdue ? ' stay-over' : '') + '">' + esc(stay) + '</td>' +
        '<td><button class="op-link" data-bug="' + b.id + '">详情</button>' +
        (canReview ? ' <button class="op-link" data-review-bug="' + b.id +
          '">审核</button>' : '') +
        (canFill ? ' <button class="op-link" data-external-bug="' + b.id +
          '">回填</button>' : '') + '</td>' +
        '</tr>';
    });
    $('bug-rows').innerHTML = rows.length ? rows.join('')
      : '<tr class="empty-row"><td colspan="10">' +
        (state.bugFilters.run_id ? '这条执行记录没有关联缺陷' : '没有符合条件的缺陷') +
        '</td></tr>';
    const pages = Math.max(1, Math.ceil(state.bugTotal / 50));
    $('bug-page-info').textContent = '第 ' + state.bugPage + ' / ' + pages + ' 页';
    $('bug-meta').textContent = '共 ' + state.bugTotal + ' 条' +
      (state.bugFilters.run_id ? ' · 已按执行记录过滤' : '');
    updateBugBulk();
    loadBugStages();
  }

  async function loadBugStages() {
    try {
      const params = new URLSearchParams();
      if ($('bug-project').value) params.set('project_id', $('bug-project').value);
      if ($('bug-version').value) params.set('version_id', $('bug-version').value);
      const data = await api('/api/test/bugs/stages?' + params.toString());
      state.bugStages = data.counts || {};
      const total = Number(state.bugStages.total || 0);
      const tabs = ['<button class="stage-tab' + (state.bugStage === '' ? ' on' : '') +
        '" data-stage="">全部<b>' + total + '</b></button>'];
      BUG_STAGE_ORDER.forEach((key) => {
        const n = Number(state.bugStages[key] || 0);
        tabs.push('<button class="stage-tab' + (state.bugStage === key ? ' on' : '') +
          '" data-stage="' + key + '">' + esc(BUG_STAGE_TEXT[key]) +
          '<b>' + n + '</b></button>');
      });
      if (Number(state.bugStages.pending_review || 0) && can('review_bugs')) {
        tabs.push('<button class="stage-tab" data-review-queue="1">审核队列</button>');
      }
      $('bug-stage-tabs').innerHTML = tabs.join('');
      if (data.overdue) {
        $('bug-meta').textContent += ' · 超时 ' + data.overdue + ' 条';
      }
    } catch (err) { /* 统计失败不影响列表 */ }
  }

  function fmtStay(ts) {
    const sec = Math.max(0, Date.now() / 1000 - Number(ts || 0));
    if (!ts) return '—';
    if (sec < 3600) return Math.max(1, Math.round(sec / 60)) + ' 分钟';
    if (sec < 86400) return (sec / 3600).toFixed(1) + ' 小时';
    return Math.floor(sec / 86400) + ' 天' +
      (Math.floor((sec % 86400) / 3600) ? ' ' + Math.floor((sec % 86400) / 3600) + ' 小时' : '');
  }

  function selectedBugIds() {
    return Array.from(state.bugSelected);
  }

  function updateBugBulk() {
    const n = state.bugSelected.size;
    $('bug-bulk').hidden = n === 0;
    $('bug-bulk-count').textContent = '已选 ' + n + ' 条';
  }

  async function downloadXlsx(btn, url, fallbackName) {
    const oldText = btn.textContent;
    btn.disabled = true;
    btn.textContent = '导出中…';
    try {
      const res = await fetch(withToken(url), { credentials: 'same-origin' });
      if (!res.ok) {
        let data = {};
        try { data = await res.json(); } catch (err) { data = {}; }
        throw new Error(data.message || data.error || ('HTTP ' + res.status));
      }
      const blob = await res.blob();
      const cd = res.headers.get('Content-Disposition') || '';
      let name = fallbackName;
      const star = /filename\*=UTF-8''([^;]+)/i.exec(cd);
      const plain = /filename="?([^";]+)"?/i.exec(cd);
      if (star) {
        try { name = decodeURIComponent(star[1]); } catch (err) { name = star[1]; }
      } else if (plain) {
        name = plain[1];
      }
      const url2 = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url2;
      a.download = name;
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url2), 1000);
      toast('已导出 ' + name);
    } catch (err) {
      toast('导出失败：' + err.message, true);
    } finally {
      btn.disabled = false;
      btn.textContent = oldText;
    }
  }

  async function exportBugs(btn) {
    // 导出当前筛选下的全部缺陷，不带 page/page_size，服务端一次返回 xlsx。
    const params = new URLSearchParams(bugQuery());
    params.delete('page');
    params.delete('page_size');
    return downloadXlsx(btn, '/api/test/bugs/export?' + params.toString(),
      'PerfBox_缺陷清单.xlsx');
  }

  async function exportResults(btn) {
    // 与结果列表同一套筛选；不带分页，服务端一次返回 xlsx。
    const q = new URLSearchParams();
    if ($('result-date').value) q.set('date', $('result-date').value);
    if ($('result-person').value) q.set('person_id', $('result-person').value);
    if ($('result-status').value) q.set('status', $('result-status').value);
    if (state.resultFilters.station) q.set('station_id', state.resultFilters.station);
    if (state.resultFilters.video) q.set('video_state', state.resultFilters.video);
    if (state.resultFilters.log) q.set('log_state', state.resultFilters.log);
    const kw = ($('result-q').value || '').trim();
    if (kw) q.set('q', kw);
    if ($('result-kind') && $('result-kind').value) q.set('kind', $('result-kind').value);
    const version = currentVersion();
    if (version) q.set('version_id', version.id);
    else if (state.projectId) q.set('project_id', state.projectId);
    return downloadXlsx(btn, '/api/test/results/export?' + q.toString(),
      'PerfBox_执行结果.xlsx');
  }

  async function openBug(bugId) {
    const data = await api('/api/test/bugs/' + bugId);
    state.bugDetail = data.bug;
    state.bugRegression = data.regression || {};
    $('bug-modal-title').textContent = '缺陷 ' + (data.bug.bug_no || ('#' + bugId));
    $('bm-title').value = data.bug.title || '';
    $('bm-severity').value = data.bug.severity || 'major';
    $('bm-probability').value = data.bug.probability || '';
    $('bm-probability-detail').value = data.bug.probability_detail || '';
    $('bm-environment').value = data.bug.environment || '';
    $('bm-description').value = data.bug.description || '';
    $('bm-resolution').value = data.bug.resolution || '';
    $('bm-comment').value = '';
    $('bm-assignee').innerHTML = ['<option value="0">未指定</option>'].concat(
      state.persons.map((p) => '<option value="' + p.id + '">' + esc(p.name) + '</option>')
    ).join('');
    $('bm-assignee').value = String(data.bug.assignee_person_id || 0);
    const run = data.run;
    $('bm-meta').textContent = [
      '编号 ' + (data.bug.bug_no || ('#' + data.bug.id)),
      '来源 ' + (data.bug.source === 'run' ? '执行端提交' : '手工新建'),
      '用例 ' + (data.bug.case_no_snapshot || (data.bug.case_id ? '#' + data.bug.case_id : '—')) +
        (data.bug.case_title_snapshot ? ' ' + data.bug.case_title_snapshot : ''),
      '版本 ' + (data.bug.version_name || (run && run.version_name) || '—'),
      '提交人 ' + (data.bug.reporter_name || '—'),
      run ? ('执行记录 ' + run.id + ' · ' + (STATUS_TEXT[run.status] || run.status))
        : '无关联执行记录',
    ].join(' · ');
    renderBugStage(data);
    renderBugCustomer(data);
    const box = $('bm-run-box');
    box.hidden = !run;
    const partsBox = $('bm-package-parts');
    if (partsBox) {
      partsBox.hidden = true;
      partsBox.innerHTML = '';
    }
    if (run) {
      $('bm-run-meta').textContent = [
        '执行人 ' + (run.person_name || ('#' + (run.person_id || '—'))),
        '工位 ' + (run.station_name || ('#' + (run.station_id || '—'))),
        '录像 ' + (VIDEO_TEXT[run.video_state] || run.video_state),
        '日志 ' + (LOG_STATE_TEXT[run.log_state] || run.log_state) +
          (run.log_segments ? ' · ' + run.log_segments + ' 段' : ''),
        '备注 ' + (run.note || '—'),
      ].join(' · ');
      const links = [];
      if (run.replay) {
        links.push('<a class="op-link" href="' + esc(run.replay) +
          '" target="_blank">看板回放</a>');
      }
      links.push('<button class="op-link" data-log-run="' + esc(run.id) +
        '">运行日志</button>');
      if (run.video) {
        links.push('<a class="op-link" href="' + esc(run.video) +
          '" target="_blank">录像</a>');
      }
      links.push('<button class="btn" data-bug-package="' + esc(data.bug.id) +
        '" title="把该执行记录的运行日志和录像打成一个 ZIP，下载到本地">' +
        '打包下载（日志+录像）</button>');
      $('bm-run-links').innerHTML = links.join(' ');
    } else {
      $('bm-run-links').innerHTML = '';
    }
    $('bm-events').innerHTML = (data.events || []).map((ev) =>
      '<li><b>' + esc(BUG_STAGE_TEXT[ev.stage] ||
        BUG_STATE_TEXT[ev.to_state] || ev.to_state || '') + '</b> ' +
      esc(ev.comment || '') + '<div class="ev-meta">' +
      esc(ev.actor_name || '系统') + ' · ' + fmtTime(ev.created_at) +
      (ev.event_type && ev.event_type !== 'state' ? ' · ' + esc(ev.event_type) : '') +
      '</div></li>').join('') || '<li class="dim">暂无流转记录</li>';
    const canMove = state.role === 'admin' &&
      (!state.permissions || state.permissions.manage_bugs_state !== false);
    $('bm-advanced').hidden = !canMove;
    const actions = canMove ? (BUG_NEXT[data.bug.state] || []).map((pair) =>
      '<button class="btn" data-bug-state="' + pair[0] + '">' + esc(pair[1]) + '</button>')
      .join('') : '';
    $('bm-actions').innerHTML = actions;
    renderBugRegression(data);
    const editable = state.role !== 'tester' ||
      (Number(data.bug.reporter_person_id || 0) === Number((state.me || {}).person_id) &&
       ['pending_review', 'review_rejected'].includes(data.bug.stage || ''));
    $('bm-save').hidden = !editable;
    $('bug-modal').hidden = false;
  }

  function renderBugStage(data) {
    const stage = data.bug.stage || '';
    const flow = ['pending_review', 'to_send', 'sent', 'to_regress', 'regressing',
      'closed'];
    const rejected = ['review_rejected', 'customer_rejected', 'regress_failed',
      'cancelled'].includes(stage);
    let html = flow.map((key) => '<span class="' +
      (key === stage ? 'on' : '') + '">' + esc(BUG_STAGE_TEXT[key]) + '</span>').join('');
    if (rejected) {
      html += '<span class="bad">' + esc(BUG_STAGE_TEXT[stage] || stage) + '</span>';
    }
    $('bm-stage').innerHTML = html;
  }

  function renderBugCustomer(data) {
    const bug = data.bug || {};
    const links = data.links || [];
    const active = links.find((l) => l.state !== 'superseded') || {};
    const name = active.customer_name || data.customer_name ||
      (bug.customer_id ? '客户 #' + bug.customer_id : '尚未送客户');
    const issue = active.issue_no || bug.external_issue_no || '';
    $('bm-customer-meta').innerHTML = [
      '客户 ' + esc(name),
      '有效单号 ' + esc(issue || '未回填'),
      '客户状态 ' + esc(LINK_STATE_TEXT[active.state] || '—'),
      '轮次 ' + esc(String(active.round_no || 0) || '—'),
    ].join(' · ');
    const stage = bug.stage || '';
    const mine = state.me && Number(bug.reporter_person_id) ===
      Number(state.me.person_id);
    const actions = [];
    if (stage === 'review_rejected' && (mine || can('review_bugs'))) {
      actions.push('<button class="btn primary" data-bug-resubmit="' + bug.id +
        '">修改后重新提交</button>');
    }
    if (can('fill_external') && ['to_send', 'sent', 'regress_failed'].includes(stage)) {
      actions.push('<button class="btn primary" data-bug-external="' + bug.id +
        '">回填 / 更新客户信息</button>');
      if (stage === 'sent') {
        actions.push('<button class="btn" data-bug-external-quick="fixed" data-bug-id="' +
          bug.id + '">标记客户已修复</button>');
        actions.push('<button class="btn" data-bug-external-quick="rejected" data-bug-id="' +
          bug.id + '">客户拒绝 / 不修</button>');
      }
    }
    if (stage === 'closed' && can('review_bugs')) {
      actions.push('<button class="btn" data-bug-reopen="' + bug.id + '">重开缺陷</button>');
    }
    if (!['closed', 'cancelled'].includes(stage) && can('review_bugs')) {
      actions.push('<button class="btn" data-bug-cancel="' + bug.id + '">作废缺陷</button>');
    }
    $('bm-customer-actions').innerHTML = actions.join(' ');
    $('bm-links').innerHTML = links.length ? links.map((l) =>
      '<li>' + esc(l.batch_no || ('批次 #' + (l.batch_id || '—'))) +
      ' · ' + esc(l.issue_no || '未回填') + ' · ' +
      esc(LINK_STATE_TEXT[l.state] || l.state) +
      '<div class="ev-meta">第 ' + esc(String(l.round_no || 1)) + ' 轮 · ' +
      fmtTime(l.updated_at) + (l.note ? ' · ' + esc(l.note) : '') + '</div></li>')
      .join('') : '<li class="dim">还没有客户单记录</li>';
  }

  // 缺陷详情里的「回归」区块：分配 / 改派 / 取消，仅 admin/lead 可操作。
  function renderBugRegression(data) {
    const reg = data.regression || { state: 'none' };
    const st = reg.state || 'none';
    const bits = ['状态 ' + (REG_STATE_TEXT[st] || st)];
    if (reg.person_name) bits.push('回归人 ' + reg.person_name);
    if (reg.assignment_id) bits.push('任务 #' + reg.assignment_id);
    $('bm-regression-meta').textContent = bits.join(' · ');
    const personSel = $('bm-regression-person');
    personSel.innerHTML = state.persons.map((p) =>
      '<option value="' + p.id + '">' + esc(p.name) + '</option>').join('');
    const defaultPerson = reg.person_id || data.bug.reporter_person_id ||
      (state.persons[0] || {}).id || 0;
    if (defaultPerson) personSel.value = String(defaultPerson);
    const canAssign = canAssignRegression();
    const assignable = ['to_regress', 'regress_failed', 'sent'].includes(
      data.bug.stage || '');
    const form = $('bm-regression-form');
    form.hidden = !canAssign;
    const actions = [];
    if (canAssign && assignable) {
      actions.push('<button class="btn primary" data-bug-reg="assign">' +
        (st === 'todo' || st === 'doing' ? '改派回归' : '分配回归') + '</button>');
      if (reg.assignment_id) {
        actions.push('<button class="btn" data-bug-reg="cancel">取消回归</button>');
      }
    } else if (!assignable) {
      actions.push('<span class="hint">只有「待回归 / 回归不通过」的缺陷可以分配回归</span>');
    } else {
      actions.push('<span class="hint">只有管理员 / 测试负责人可以分配回归</span>');
    }
    $('bm-regression-actions').innerHTML = actions.join(' ');
    $('bm-regression-runs').innerHTML = (data.regression_runs || []).map((r) =>
      '<li><b>' + esc(STATUS_TEXT[r.status] || r.status) + '</b> ' +
      esc(r.person_name || '') + ' · 工位 ' + esc(r.station_name || '—') +
      ' · ' + fmtTime(r.ended_at || r.started_at) +
      (r.note ? '<div class="ev-meta">' + esc(r.note) + '</div>' : '') + '</li>').join('') ||
      '<li class="dim">还没有回归执行记录</li>';
  }

  async function assignRegression() {
    const bug = state.bugDetail;
    if (!bug) return;
    const personId = Number($('bm-regression-person').value) || 0;
    if (!personId) { toast('请选择回归人', true); return; }
    const cur = (state.bugRegression && state.bugRegression.state) || 'none';
    const body = { person_id: personId };
    // 已有进行中的回归时必须显式改派；不允许并行建第二条。
    if (cur === 'todo' || cur === 'doing') body.reassign = true;
    const data = await api('/api/test/bugs/' + bug.id + '/regression', {
      method: 'POST', body: JSON.stringify(body),
    });
    toast(data.moved && data.moved.length ? '已改派回归（旧任务已取消）' : '已分配回归');
    const fresh = await api('/api/test/bugs/' + bug.id);
    state.bugDetail = fresh.bug;
    state.bugRegression = fresh.regression || {};
    renderBugRegression(fresh);
    await loadBugs();
  }

  async function cancelRegression() {
    const bug = state.bugDetail;
    if (!bug) return;
    const reg = (state.bugRegression && state.bugRegression.assignment_id) || 0;
    if (!reg) { toast('当前没有进行中的回归', true); return; }
    await api('/api/test/assignments/' + reg, { method: 'DELETE' });
    toast('已取消回归');
    const fresh = await api('/api/test/bugs/' + bug.id);
    state.bugDetail = fresh.bug;
    state.bugRegression = fresh.regression || {};
    renderBugRegression(fresh);
    await loadBugs();
  }

  // ---- 回归任务列表（服务端） -------------------------------------------
  function fillRegScope() {
    const person = $('reg-person-filter');
    if (!person) return;
    const keepPv = person.value;
    person.innerHTML = ['<option value="">全部负责人</option>'].concat(
      state.persons.map((p) => '<option value="' + p.id + '">' + esc(p.name) + '</option>')
    ).join('');
    person.value = keepPv;
    const project = $('reg-project');
    const keepPr = project.value;
    project.innerHTML = ['<option value="">全部项目</option>'].concat(
      state.projects.map((p) => '<option value="' + p.id + '">' + esc(p.name) + '</option>')
    ).join('');
    project.value = keepPr;
    const version = $('reg-version');
    const keepV = version.value;
    version.innerHTML = versionOptions(Number(project.value) || 0);
    version.value = keepV;
  }

  async function loadRegressions() {
    fillRegScope();
    const params = new URLSearchParams();
    params.set('page', String(state.regPage));
    params.set('page_size', '50');
    if ($('reg-state-filter').value) params.set('state', $('reg-state-filter').value);
    if ($('reg-person-filter').value) params.set('person_id', $('reg-person-filter').value);
    if ($('reg-project').value) params.set('project_id', $('reg-project').value);
    if ($('reg-version').value) params.set('version_id', $('reg-version').value);
    const data = await api('/api/test/regressions?' + params.toString());
    state.regressions = data.regressions || [];
    state.regTotal = data.total || 0;
    const rows = state.regressions.map((r) => '<tr>' +
      '<td class="mono">' + esc(r.bug_no || ('#' + r.bug_id)) + '</td>' +
      '<td><button class="op-link bug-title" data-bug="' + r.bug_id + '">' +
      esc(r.bug_title || '') + '</button></td>' +
      '<td><span class="severity-tag ' + esc(r.bug_severity || 'major') + '">' +
      esc(SEVERITY_TEXT[r.bug_severity] || r.bug_severity || '—') + '</span></td>' +
      '<td><span class="stage-tag ' + esc(r.bug_stage || '') + '">' +
      esc(BUG_STAGE_TEXT[r.bug_stage] || '—') + '</span></td>' +
      '<td><span class="status-tag ' + (r.regression_state === 'todo' ? 'running' : '') + '">' +
      esc(REG_STATE_TEXT[r.regression_state] || r.regression_state) + '</span></td>' +
      '<td class="mono">' + esc(String(r.round_no || 1)) + '</td>' +
      '<td>' + esc(r.person_name || '—') + '</td>' +
      '<td>' + esc(r.version_name || '—') + '</td>' +
      '<td class="mono">' + (r.due_at ? fmtTime(r.due_at) : '—') + '</td>' +
      '<td><button class="op-link" data-bug="' + r.bug_id + '">详情</button></td>' +
      '</tr>');
    $('reg-rows').innerHTML = rows.length ? rows.join('')
      : '<tr class="empty-row"><td colspan="10">没有符合条件的回归任务</td></tr>';
    const pages = Math.max(1, Math.ceil(state.regTotal / 50));
    $('reg-page-info').textContent = '第 ' + state.regPage + ' / ' + pages + ' 页';
    $('reg-meta').textContent = '共 ' + state.regTotal + ' 条';
  }

  async function saveBugDetail() {
    const bug = state.bugDetail;
    if (!bug) return;
    const body = {
      title: $('bm-title').value.trim(),
      severity: $('bm-severity').value,
      probability: $('bm-probability').value,
      probability_detail: $('bm-probability-detail').value.trim(),
      environment: $('bm-environment').value.trim(),
      description: $('bm-description').value,
      resolution: $('bm-resolution').value,
      assignee_person_id: Number($('bm-assignee').value) || 0,
    };
    await api('/api/test/bugs/' + bug.id, { method: 'PUT', body: JSON.stringify(body) });
    toast('缺陷已保存');
    $('bug-modal').hidden = true;
    await loadBugs();
  }

  async function moveBug(toState) {
    const bug = state.bugDetail;
    if (!bug) return;
    await api('/api/test/bugs/' + bug.id + '/state', {
      method: 'POST',
      body: JSON.stringify({ state: toState, comment: $('bm-comment').value.trim(),
                             resolution: $('bm-resolution').value.trim() }),
    });
    toast('状态已更新为「' + (BUG_STATE_TEXT[toState] || toState) + '」');
    $('bug-modal').hidden = true;
    await loadBugs();
  }

  // 从某次执行补录缺陷：把该次执行的已知环境写进「测试环境」，可再改。
  function environmentFromRun(run) {
    if (!run) return '';
    const bits = [];
    if (run.station) bits.push('工位：' + run.station);
    if (run.device) bits.push('设备：' + run.device);
    if (run.pkg) bits.push('包名：' + run.pkg);
    if (run.version_name) bits.push('项目版本：' + run.version_name);
    if (run.executor_version) bits.push('执行端：' + run.executor_version);
    if (run.recorder && run.recorder.version) {
      bits.push('录制端：' + run.recorder.version);
    }
    return bits.join('\n').slice(0, 500);
  }

  async function createBugManual(runId) {
    fillBugScope();
    const run = runId ? findRun(runId) : null;
    state.bugNewRunId = runId || '';
    $('bn-title').value = '';
    $('bn-description').value = BUG_TEMPLATE;
    $('bn-severity').value = 'major';
    $('bn-probability').value = run ? '' : 'occasional';
    $('bn-probability-detail').value = '';
    $('bn-environment').value = environmentFromRun(run);
    const versionId = run && run.case && run.case.version_id
      ? run.case.version_id : (run && run.version_id ? run.version_id
        : (state.versionId || ''));
    if (versionId) {
      const opt = Array.from($('bn-version').options)
        .find((o) => Number(o.value) === Number(versionId));
      if (opt) $('bn-version').value = String(versionId);
    }
    if (run && run.case && run.case.id) {
      const opt = Array.from($('bn-case').options)
        .find((o) => Number(o.value) === Number(run.case.id));
      if (opt) $('bn-case').value = String(run.case.id);
    }
    $('bug-new-modal').hidden = false;
  }

  async function submitBugManual() {
    const title = $('bn-title').value.trim();
    if (!title) { toast('请填写缺陷标题', true); return; }
    const caseId = Number($('bn-case').value) || 0;
    const versionId = Number($('bn-version').value) || 0;
    await api('/api/test/bugs', {
      method: 'POST',
      body: JSON.stringify({ title: title, severity: $('bn-severity').value,
                             probability: $('bn-probability').value,
                             probability_detail: $('bn-probability-detail').value.trim(),
                             environment: $('bn-environment').value.trim(),
                             description: $('bn-description').value,
                             case_id: caseId,
                             version_id: versionId,
                             run_id: state.bugNewRunId || '' }),
    });
    toast('缺陷已创建');
    $('bug-new-modal').hidden = true;
    state.bugPage = 1;
    await loadBugs();
  }

  // ---------------------------------------------------------------------
  // V1 手动闭环：审核 / 送客户批次 / 回填 / 回归分配
  // ---------------------------------------------------------------------
  async function loadBugCustomersAndBatches() {
    try {
      const data = await api('/api/test/bug-customers');
      state.bugCustomers = data.customers || [];
    } catch (err) { state.bugCustomers = []; }
    if (can('send_bugs')) {
      try {
        const data = await api('/api/test/bug-batches?page_size=200');
        state.bugBatches = data.batches || [];
      } catch (err) { state.bugBatches = []; }
    }
    fillBugScope();
  }

  function switchBugView(view) {
    state.bugView = view;
    document.querySelectorAll('[data-bug-view]').forEach((el) => {
      el.classList.toggle('on', el.dataset.bugView === view);
    });
    $('bug-list-view').hidden = view !== 'list';
    $('bug-batches-view').hidden = view !== 'batches';
    if (view === 'batches') {
      loadBatches().catch((e) => toast(e.message, true));
    } else {
      loadBugs().catch((e) => toast(e.message, true));
    }
  }

  function fillReviewOptions() {
    const reason = $('rv-reason-code');
    if (reason && !reason.options.length) {
      reason.innerHTML = ['<option value="">请选择</option>'].concat(
        Object.keys(REVIEW_REASON_TEXT).map((k) =>
          '<option value="' + k + '">' + esc(REVIEW_REASON_TEXT[k]) + '</option>')
      ).join('');
    }
    ['rv-severity', 'bm-severity'].forEach((id) => {
      const el = $(id);
      if (!el || el.options.length) return;
      el.innerHTML = ['blocker', 'critical', 'major', 'minor', 'trivial'].map((k) =>
        '<option value="' + k + '">' + esc(SEVERITY_TEXT[k]) + '</option>').join('');
    });
    ['rv-probability', 'bm-probability'].forEach((id) => {
      const el = $(id);
      if (!el || el.options.length) return;
      el.innerHTML = ['<option value="">不修改</option>'].concat(
        ['always', 'high', 'occasional', 'rare', 'once'].map((k) =>
          '<option value="' + k + '">' + esc(PROBABILITY_TEXT[k]) + '</option>')).join('');
    });
  }

  function openReviewQueue(ids, summaries) {
    state.reviewQueue = (ids || []).map(Number).filter(Boolean);
    state.reviewIndex = 0;
    state.reviewSummaries = summaries || state.bugs || [];
    fillReviewOptions();
    $('bug-review-modal').hidden = false;
    showReviewItem().catch((e) => toast(e.message, true));
  }

  async function openPendingReviewQueue() {
    const data = await api('/api/test/bugs?stage=pending_review&page_size=200&order=stage');
    if (!(data.bugs || []).length) { toast('没有待审核的缺陷'); return; }
    openReviewQueue((data.bugs || []).map((b) => b.id), data.bugs || []);
  }

  async function showReviewItem() {
    if (state.reviewIndex >= state.reviewQueue.length) {
      $('bug-review-modal').hidden = true;
      await loadBugs();
      return;
    }
    const id = state.reviewQueue[state.reviewIndex];
    const data = await api('/api/test/bugs/' + id);
    const bug = data.bug || {};
    state.reviewBug = bug;
    $('rv-title').textContent = '缺陷审核 · ' + (state.reviewIndex + 1) + ' / ' +
      state.reviewQueue.length;
    $('rv-summary').textContent = [
      bug.bug_no || ('#' + bug.id),
      '提交人 ' + (bug.reporter_name || '—'),
      '严重级 ' + (SEVERITY_TEXT[bug.severity] || bug.severity),
      '概率 ' + (PROBABILITY_TEXT[bug.probability || ''] || '未标注') +
        (bug.probability_detail ? '（' + bug.probability_detail + '）' : ''),
      '版本 ' + (bug.version_name || '未指定'),
      '用例 ' + (bug.case_no_snapshot || '—'),
    ].join(' · ');
    $('rv-detail').innerHTML = '<b>' + esc(bug.title || '') + '</b><br>' +
      esc(bug.description || '（未填写描述）').replace(/\n/g, '<br>') +
      (bug.environment ? '<br><span class="dim">环境：' + esc(bug.environment) + '</span>' : '');
    if ($('rv-severity')) $('rv-severity').value = bug.severity || 'major';
    if ($('rv-probability')) $('rv-probability').value = bug.probability || '';
    $('rv-reason').value = '';
    $('rv-reason-code').value = '';
    setReviewDecision('approve');
    const summaries = state.reviewSummaries || [];
    $('rv-queue').innerHTML = state.reviewQueue.map((bid, idx) => {
      const item = summaries.find((b) => Number(b.id) === bid) || {};
      return '<div class="' + (idx === state.reviewIndex ? 'on' : '') +
        '" data-rv-id="' + bid + '" data-rv-idx="' + idx + '">' +
        esc(item.bug_no || ('#' + bid)) + ' ' + esc(item.title || '') + '</div>';
    }).join('');
  }

  function setReviewDecision(value) {
    document.querySelectorAll('input[name="rv-decision"]').forEach((el) => {
      el.checked = el.value === value;
      const line = el.closest('.radio-line');
      if (line) line.classList.toggle('on', el.checked);
    });
  }

  async function submitReview(decision) {
    const bug = state.reviewBug;
    if (!bug) return;
    if (decision === 'reject') {
      const reason = $('rv-reason').value.trim();
      if (!reason) { toast('驳回必须填写原因', true); return; }
      await api('/api/test/bugs/' + bug.id + '/review', {
        method: 'POST',
        body: JSON.stringify({ decision: 'reject', reason: reason,
                               reason_code: $('rv-reason-code').value,
                               severity: $('rv-severity').value,
                               probability: $('rv-probability').value,
                               expected_updated_at: bug.updated_at }),
      });
    } else {
      await api('/api/test/bugs/' + bug.id + '/review', {
        method: 'POST',
        body: JSON.stringify({ decision: 'approve',
                               severity: $('rv-severity').value,
                               probability: $('rv-probability').value,
                               expected_updated_at: bug.updated_at }),
      });
    }
    toast(decision === 'approve' ? '已通过审核' : '已驳回');
    state.reviewIndex += 1;
    state.bugSelected.delete(Number(bug.id));
    await showReviewItem();
  }

  async function bulkReview(decision, reason) {
    const ids = selectedBugIds();
    if (!ids.length) return;
    const body = { ids: ids, decision: decision };
    if (decision === 'reject') {
      body.reason = reason || '';
      body.reason_code = 'other';
    }
    const data = await api('/api/test/bugs/review', {
      method: 'POST', body: JSON.stringify(body),
    });
    toast('已审核 ' + (data.count || 0) + ' 条' +
      ((data.conflicts || []).length ? '，冲突 ' + data.conflicts.length + ' 条' : ''));
    state.bugSelected.clear();
    await loadBugs();
  }

  function runBulkAction(action) {
    const ids = selectedBugIds();
    if (!ids.length) return;
    if (action === 'clear') {
      state.bugSelected.clear();
      loadBugs();
    } else if (action === 'approve') {
      bulkReview('approve').catch((e) => toast(e.message, true));
    } else if (action === 'reject') {
      openReason('批量驳回原因', {
        onSave: (reason) => bulkReview('reject', reason),
      });
    } else if (action === 'batch') {
      openBatchCreate(ids);
    } else if (action === 'fill') {
      openFill('bugs', 0, ids, 'sent');
    } else if (action === 'fixed') {
      openFill('bugs', 0, ids, 'fixed');
    } else if (action === 'assign') {
      openAssign(ids).catch((e) => toast(e.message, true));
    }
  }

  function openBatchCreate(ids) {
    const eligible = (ids || []).filter((id) => {
      const bug = (state.bugs || []).find((b) => Number(b.id) === Number(id));
      return bug && ['to_send', 'regress_failed'].includes(bug.stage || '');
    });
    if (!eligible.length) {
      toast('勾选的缺陷里没有「待送客户 / 回归不通过」，不能生成批次', true);
      return;
    }
    ids = eligible;
    state.batchSelected = ids;
    fillBugScope();
    const active = (state.bugCustomers || []).filter((c) => c.active !== 0);
    if (!active.length) { toast('请先让管理员维护客户档案', true); return; }
    $('bb-customer').innerHTML = active.map((c) =>
      '<option value="' + c.id + '">' + esc(c.name) + '</option>').join('');
    $('bb-version').innerHTML = ['<option value="">不指定版本</option>'].concat(
      (state.versions || []).map((v) =>
        '<option value="' + v.id + '">' + esc(v.name) + '</option>')).join('');
    if ($('bug-version').value) $('bb-version').value = $('bug-version').value;
    $('bb-note').value = '';
    $('bb-count').textContent = '已选 ' + ids.length + ' 条（仅待送客户 / 回归不通过可入批次）';
    $('bug-batch-modal').hidden = false;
  }

  async function submitBatchCreate() {
    const ids = state.batchSelected || [];
    if (!ids.length) return;
    const data = await api('/api/test/bug-batches', {
      method: 'POST',
      body: JSON.stringify({ customer_id: Number($('bb-customer').value) || 0,
                             version_id: Number($('bb-version').value) || 0,
                             note: $('bb-note').value.trim(),
                             bug_ids: ids }),
    });
    toast('批次 ' + data.batch.batch_no + ' 已生成');
    $('bug-batch-modal').hidden = true;
    state.bugSelected.clear();
    await loadBugCustomersAndBatches();
    switchBugView('batches');
    openBatch(Number(data.batch.id)).catch((e) => toast(e.message, true));
  }

  async function loadBatches() {
    const params = new URLSearchParams();
    params.set('page', String(state.batchPage));
    params.set('page_size', '50');
    if ($('batch-customer-filter').value) params.set('customer_id', $('batch-customer-filter').value);
    if ($('batch-state-filter').value) params.set('state', $('batch-state-filter').value);
    const data = await api('/api/test/bug-batches?' + params.toString());
    state.bugBatches = data.batches || [];
    state.batchTotal = data.total || 0;
    $('batch-rows').innerHTML = (data.batches || []).map((b) => '<tr>' +
      '<td class="mono">' + esc(b.batch_no) + '</td>' +
      '<td>' + esc(b.customer_name || '—') + '</td>' +
      '<td>' + esc(b.version_name || '—') + '</td>' +
      '<td>' + esc(String(b.item_count || 0)) + '</td>' +
      '<td>' + esc(String(b.filled_count || 0)) + '</td>' +
      '<td><span class="status-tag">' + esc(BATCH_STATE_TEXT[b.state] || b.state) + '</span></td>' +
      '<td>' + esc(b.exporter_name || '—') + '</td>' +
      '<td class="mono">' + (b.exported_at ? fmtTime(b.exported_at) : '—') + '</td>' +
      '<td><button class="op-link" data-batch-open="' + b.id + '">详情</button> ' +
      '<button class="op-link" data-batch-export="' + b.id + '">导出</button> ' +
      '<button class="op-link" data-batch-fill="' + b.id + '">回填</button></td>' +
      '</tr>').join('') || '<tr class="empty-row"><td colspan="9">还没有送客户批次</td></tr>';
    const pages = Math.max(1, Math.ceil(state.batchTotal / 50));
    $('batch-page-info').textContent = '第 ' + state.batchPage + ' / ' + pages + ' 页';
    $('batch-meta').textContent = '共 ' + state.batchTotal + ' 个批次';
    fillBugScope();
  }

  async function openBatch(id) {
    const data = await api('/api/test/bug-batches/' + id);
    state.batchId = Number(id);
    state.batchDetail = data.batch;
    $('batch-detail').hidden = false;
    $('batch-detail-title').textContent = '批次 ' + data.batch.batch_no + ' · ' +
      BATCH_STATE_TEXT[data.batch.state];
    $('batch-detail-meta').textContent = [
      '客户 ' + (data.batch.customer_name || '—'),
      '版本 ' + (data.batch.version_name || '未指定'),
      '条数 ' + (data.batch.item_count || 0),
      '已回填 ' + (data.batch.filled_count || 0),
      '导出人 ' + (data.batch.exporter_name || '—'),
      '导出时间 ' + (data.batch.exported_at ? fmtTime(data.batch.exported_at) : '—'),
    ].join(' · ');
    const canFill = ['sent', 'partial', 'done'].includes(data.batch.state);
    $('batch-detail-rows').innerHTML = (data.items || []).map((it) => '<tr>' +
      '<td class="mono">' + esc(it.bug_no) + '</td>' +
      '<td><button class="op-link" data-bug="' + it.bug_id + '">' +
      esc(it.bug_title || '') + '</button></td>' +
      '<td><span class="stage-tag ' + esc(it.bug_stage || '') + '">' +
      esc(BUG_STAGE_TEXT[it.bug_stage] || '—') + '</span></td>' +
      '<td class="mono">' + esc(it.issue_no || '—') + '</td>' +
      '<td>' + esc(LINK_STATE_TEXT[it.state] || it.state) + '</td>' +
      '<td class="mono">' + fmtTime(it.updated_at) + '</td>' +
      '<td>' + (canFill ? '<button class="op-link" data-external-bug="' + it.bug_id +
        '">回填</button>' : '—') + '</td>' +
      '</tr>').join('') || '<tr class="empty-row"><td colspan="7">批次里没有缺陷</td></tr>';
    $('batch-submit').hidden = data.batch.state !== 'draft';
    $('batch-fill').hidden = !['sent', 'partial', 'done'].includes(data.batch.state);
    $('batch-cancel').hidden = ['cancelled', 'done'].includes(data.batch.state);
    $('batch-detail').scrollIntoView({ behavior: 'smooth', block: 'nearest' });
  }

  async function exportBatch(fmt, btn) {
    if (!state.batchId) return;
    await downloadXlsx(btn, '/api/test/bug-batches/' + state.batchId +
      '/export?format=' + fmt, 'batch.' + fmt);
    await loadBatches();
    await openBatch(state.batchId);
  }

  async function submitBatch(id) {
    if (!confirm('确认这批缺陷已经送到客户系统？送出后本批次不能加缺陷。')) return;
    await api('/api/test/bug-batches/' + id + '/submit', { method: 'POST',
      body: '{}' });
    toast('已标记为送出');
    await loadBatches();
    await openBatch(id);
    await loadBugs();
  }

  function openFill(mode, batchId, ids, status) {
    state.fillMode = mode;
    state.fillTarget = Number(batchId) || 0;
    state.fillBugIds = ids || [];
    $('bf-title').textContent = mode === 'batch'
      ? '回填客户单号' : ('批量回填 · 已选 ' + (ids || []).length + ' 条');
    $('bfill-status').value = status || 'sent';
    $('bfill-note').value = '';
    $('bfill-text').value = '';
    $('bfill-file').value = '';
    $('bfill-result').textContent = '先解析预览，确认后再写入；失败行会逐条列出。';
    $('bug-fill-modal').hidden = false;
  }

  function parseIssuePairs(text) {
    const out = [];
    String(text || '').replace(/\r\n/g, '\n').split('\n').forEach((line) => {
      line = line.trim();
      if (!line) return;
      const bits = line.split(/[\s,，;；\t]+/);
      if (bits.length >= 2) out.push([bits[0], bits[1]]);
    });
    return out;
  }

  function fillPreview() {
    const pairs = parseIssuePairs($('bfill-text').value);
    const file = $('bfill-file').files[0];
    $('bfill-result').textContent = '识别到 ' + pairs.length + ' 行' +
      (file ? '，并附带文件 ' + file.name + '（以服务端解析为准）' : '') + '。';
  }

  function readFileBase64(file) {
    return new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(String(reader.result || '').split(',')[1] || '');
      reader.onerror = () => reject(new Error('读取文件失败'));
      reader.readAsDataURL(file);
    });
  }

  async function saveFill() {
    const status = $('bfill-status').value;
    const note = $('bfill-note').value.trim();
    if (status === 'rejected' && !note) { toast('拒绝必须填写说明', true); return; }
    const file = $('bfill-file').files[0];
    const fileB64 = file ? await readFileBase64(file) : '';
    if (state.fillMode === 'batch') {
      const data = await api('/api/test/bug-batches/' + state.fillTarget + '/issues', {
        method: 'POST',
        body: JSON.stringify({ text: $('bfill-text').value, file_b64: fileB64,
                               file_name: file ? file.name : '',
                               status: status, note: note }),
      });
      $('bfill-result').textContent = '成功 ' + (data.updated || 0) +
        ' 条；未找到 ' + ((data.not_found || []).length) +
        ' 条；冲突 ' + ((data.conflicts || []).length) + ' 条；跳过 ' +
        (data.skipped || 0) + ' 条。';
      toast('回填完成：成功 ' + (data.updated || 0) + ' 条');
      await loadBatches();
      await openBatch(state.fillTarget);
      return;
    }
    const pairs = parseIssuePairs($('bfill-text').value);
    if (!pairs.length) { toast('请粘贴「PerfBox 编号 + 客户单号」两列', true); return; }
    let ok = 0;
    const conflicts = [];
    for (const pair of pairs) {
      const bug = (state.bugs || []).find((b) =>
        String(b.bug_no || '').toUpperCase() === String(pair[0]).toUpperCase());
      if (!bug) { conflicts.push(pair[0] + ' 不在当前列表'); continue; }
      try {
        await api('/api/test/bugs/' + bug.id + '/external', {
          method: 'POST',
          body: JSON.stringify({ issue_no: pair[1], status: status, note: note }),
        });
        ok += 1;
      } catch (err) { conflicts.push(pair[0] + '：' + err.message); }
    }
    $('bfill-result').textContent = '成功 ' + ok + ' 条；失败 ' + conflicts.length + ' 条' +
      (conflicts.length ? '：' + conflicts.join('；') : '');
    toast('回填完成：成功 ' + ok + ' 条');
  }

  async function openExternal(bugId, presetStatus) {
    let bug = state.bugDetail && Number(state.bugDetail.id) === Number(bugId)
      ? state.bugDetail : null;
    if (!bug) {
      const data = await api('/api/test/bugs/' + bugId);
      bug = data.bug;
      state.bugDetail = bug;
    }
    fillBugScope();
    $('bx-title').textContent = '回填客户信息 · ' + (bug.bug_no || '#' + bug.id);
    $('bx-issue-no').value = bug.external_issue_no || '';
    $('bx-status').value = presetStatus || (bug.external_status === 'fixed'
      ? 'fixed' : bug.external_status === 'rejected' ? 'rejected' : 'sent');
    if (bug.customer_id) $('bx-customer').value = String(bug.customer_id);
    $('bx-note').value = '';
    $('bx-no-issue').checked = false;
    $('bx-replace').checked = false;
    state.externalBugId = Number(bugId);
    $('bug-external-modal').hidden = false;
  }

  async function saveExternal() {
    const id = state.externalBugId;
    const status = $('bx-status').value;
    const note = $('bx-note').value.trim();
    if (status === 'rejected' && !note) { toast('客户拒绝必须填写说明', true); return; }
    if ($('bx-no-issue').checked && !note) { toast('无单号修复必须填写说明', true); return; }
    await api('/api/test/bugs/' + id + '/external', {
      method: 'POST',
      body: JSON.stringify({ issue_no: $('bx-issue-no').value.trim(),
                             status: status, note: note,
                             customer_id: Number($('bx-customer').value) || 0,
                             replace: $('bx-replace').checked,
                             no_issue: $('bx-no-issue').checked }),
    });
    toast('客户信息已更新');
    $('bug-external-modal').hidden = true;
    $('bug-modal').hidden = true;
    await loadBugs();
    if (state.batchId) openBatch(state.batchId).catch(() => {});
  }

  function openReason(title, options) {
    const opts = options || {};
    state.reasonAction = opts.onSave || null;
    $('br-title').textContent = title || '填写原因';
    $('br-target-field').hidden = !opts.withTarget;
    $('br-reason').value = '';
    $('br-target').value = opts.target || 'to_send';
    $('bug-reason-modal').hidden = false;
  }

  async function saveReason() {
    const reason = $('br-reason').value.trim();
    if (!reason) { toast('原因必填', true); return; }
    const action = state.reasonAction;
    $('bug-reason-modal').hidden = true;
    state.reasonAction = null;
    if (action) await action(reason, $('br-target').value);
  }

  async function openAssign(ids) {
    const active = (state.persons || []).filter((p) => p.active !== 0);
    if (!active.length) { toast('没有可选的人员', true); return; }
    let list = (ids || []).map(Number).filter(Boolean);
    let source = state.bugs || [];
    if (!list.length) {
      const data = await api('/api/test/bugs?stage=to_regress&page_size=200&order=stage');
      list = (data.bugs || []).map((b) => Number(b.id));
      source = data.bugs || [];
    }
    if (!list.length) { toast('没有待回归的缺陷'); return; }
    const bugs = source.filter((b) => list.includes(Number(b.id)));
    $('ba-bugs').innerHTML = list.map((id) => {
      const bug = bugs.find((b) => Number(b.id) === id) || { id: id };
      return '<label style="display:flex;gap:6px;padding:3px 0">' +
        '<input type="checkbox" class="ba-pick" value="' + id + '" checked>' +
        '<span>' + esc(bug.bug_no || ('#' + id)) + ' ' +
        esc(bug.title || '') + '</span></label>';
    }).join('');
    $('ba-person').innerHTML = active.map((p) =>
      '<option value="' + p.id + '">' + esc(p.name) + '</option>').join('');
    const bug = source.find((b) => Number(b.id) === Number(list[0]));
    const fallback = bug && bug.reporter_person_id ? bug.reporter_person_id : active[0].id;
    $('ba-person').value = String(fallback);
    $('ba-due').value = '';
    $('ba-count').textContent = '已选 ' + list.length + ' 条待回归缺陷';
    state.assignIds = list;
    $('bug-assign-modal').hidden = false;
  }

  async function saveAssign() {
    const ids = Array.from(document.querySelectorAll('.ba-pick:checked'))
      .map((el) => Number(el.value)).filter(Boolean);
    if (!ids.length) { toast('请至少勾选一条待回归缺陷', true); return; }
    const due = $('ba-due').value
      ? new Date($('ba-due').value).getTime() / 1000 : null;
    const data = await api('/api/test/regressions/assign', {
      method: 'POST',
      body: JSON.stringify({ bug_ids: ids, person_id: Number($('ba-person').value),
                             due_at: due }),
    });
    toast('已分配 ' + (data.count || 0) + ' 条' +
      ((data.conflicts || []).length ? '，冲突 ' + data.conflicts.length + ' 条' : ''));
    $('bug-assign-modal').hidden = true;
    state.bugSelected.clear();
    state.regBoardSelected.clear();
    await loadBugs();
    if (state.regView === 'board') loadRegBoard().catch(() => {});
  }

  function openReopen(id) {
    openReason('重开缺陷', {
      withTarget: true,
      onSave: async (reason, target) => {
        await api('/api/test/bugs/' + id + '/reopen', {
          method: 'POST', body: JSON.stringify({ reason: reason, to: target }),
        });
        toast('缺陷已重开');
        $('bug-modal').hidden = true;
        await loadBugs();
      },
    });
  }

  function openCancelBug(id) {
    openReason('作废缺陷', {
      onSave: async (reason) => {
        await api('/api/test/bugs/' + id + '/cancel', {
          method: 'POST', body: JSON.stringify({ reason: reason }),
        });
        toast('缺陷已作废');
        $('bug-modal').hidden = true;
        await loadBugs();
      },
    });
  }

  async function resubmitBug(id) {
    await api('/api/test/bugs/' + id + '/submit', {
      method: 'POST',
      body: JSON.stringify({
        title: $('bm-title').value.trim(),
        description: $('bm-description').value,
        severity: $('bm-severity').value,
        probability: $('bm-probability').value,
        probability_detail: $('bm-probability-detail').value.trim(),
        environment: $('bm-environment').value.trim(),
      }),
    });
    toast('已修改并重新提交审核');
    $('bug-modal').hidden = true;
    await loadBugs();
  }

  function switchRegView(view) {
    state.regView = view;
    document.querySelectorAll('[data-reg-view]').forEach((el) => {
      el.classList.toggle('active', el.dataset.regView === view);
    });
    $('reg-list-panel').hidden = view !== 'list';
    $('reg-board-panel').hidden = view !== 'board';
    if (view === 'board') loadRegBoard().catch((e) => toast(e.message, true));
    else loadRegressions().catch((e) => toast(e.message, true));
  }

  async function loadRegBoard() {
    const params = new URLSearchParams();
    params.set('page_size', '200');
    params.set('order', 'stage');
    if ($('reg-project').value) params.set('project_id', $('reg-project').value);
    if ($('reg-version').value) params.set('version_id', $('reg-version').value);
    const base = params.toString();
    const stages = ['to_regress', 'regressing', 'regress_failed', 'closed'];
    const [metrics, ...lists] = await Promise.all([
      api('/api/test/bug-metrics?' + base),
      ...stages.map((s) => api('/api/test/bugs?stage=' + s + '&' + base)),
    ]);
    const byStage = {};
    stages.forEach((s, idx) => { byStage[s] = lists[idx].bugs || []; });
    const personId = Number($('reg-person-filter').value) || 0;
    const filterPerson = (rows) => personId
      ? rows.filter((b) => b.regression && Number(b.regression.person_id) === personId)
      : rows;
    const today = new Date();
    today.setHours(0, 0, 0, 0);
    const passedToday = byStage.closed.filter((b) =>
      Number(b.closed_at || 0) >= today.getTime() / 1000);
    renderRegKpi(metrics, byStage, passedToday);
    const card = (bug, cls) => {
      const reg = bug.regression || {};
      const selectable = ['to_regress', 'regress_failed'].includes(bug.stage);
      return '<div class="board-card ' + (cls || '') + '">' +
        '<label style="display:flex;gap:6px;align-items:flex-start">' +
        (selectable ? '<input type="checkbox" class="reg-board-pick" data-id="' +
          bug.id + '"' + (state.regBoardSelected.has(Number(bug.id)) ? ' checked' : '') +
          '>' : '<span style="width:13px"></span>') +
        '<span><button class="op-link" data-bug="' + bug.id + '">' +
        esc(bug.bug_no || ('#' + bug.id)) + '</button> ' + esc(bug.title || '') +
        '</span></label>' +
        '<div class="dim">' + esc(reg.person_name || '未分配') +
        (reg.state ? ' · ' + esc(REG_STATE_TEXT[reg.state] || reg.state) : '') +
        (bug.issue_no ? ' · 单号 ' + esc(bug.issue_no) : '') +
        ' · 第 ' + esc(String(bug.round_no || 1)) + ' 轮</div>' +
        '<div class="dim">' + esc(bug.version_name || '未指定版本') + ' · ' +
        fmtStay(bug.stage_since) + '</div></div>';
    };
    const col = (title, cards) => '<div class="board-col"><h4><span>' + title +
      '</span><span>' + cards.length + '</span></h4>' +
      (cards.join('') || '<div class="dim" style="font-size:12px">暂无</div>') + '</div>';
    const cardList = (rows, cls) => rows.map((b) => card(b, cls));
    $('reg-board').innerHTML =
      col('待回归', cardList(filterPerson(byStage.to_regress), '')) +
      col('回归中', cardList(filterPerson(byStage.regressing), '')) +
      col('不通过 / 今日已通过',
        cardList(filterPerson(byStage.regress_failed), 'bad')
          .concat(cardList(passedToday, 'ok')));
    $('reg-meta').textContent = '看板数据来自缺陷阶段，执行工位请看执行记录';
    updateBoardBulk();
  }

  function renderRegKpi(metrics, byStage, passedToday) {
    const pct = (v) => v == null ? '—' : (v * 100).toFixed(0) + '%';
    const hours = (v) => v == null ? '—' : Number(v).toFixed(1) + 'h';
    const cards = [
      ['待回归', (byStage.to_regress || []).length + ' 条'],
      ['回归中', (byStage.regressing || []).length + ' 条'],
      ['回归不通过', (byStage.regress_failed || []).length + ' 条'],
      ['今日已通过', passedToday.length + ' 条'],
      ['回归通过率', pct(metrics.regression_pass_rate)],
      ['客户修复均值', hours(metrics.avg_fix_hours)],
    ];
    $('reg-kpis').innerHTML = cards.map((pair) =>
      kpiCard(pair[0], pair[1])).join('');
  }

  function updateBoardBulk() {
    const n = state.regBoardSelected.size;
    $('reg-board-bulk').hidden = n === 0;
    $('reg-board-count').textContent = '已选 ' + n + ' 条';
  }


  function kpiCard(label, value, extra, tone) {
    return '<div class="kpi-card"><small>' + esc(label) + '</small>' +
      '<strong class="' + (tone || '') + '">' + esc(value) + '</strong>' +
      (extra ? '<em>' + esc(extra) + '</em>' : '') + '</div>';
  }

  function pct(value) {
    if (value === null || value === undefined) return '—';
    return (Number(value) * 100).toFixed(1) + '%';
  }

  async function loadStats() {
    fillBugScope();
    const params = new URLSearchParams();
    if ($('stat-from').value) params.set('date_from', $('stat-from').value);
    if ($('stat-to').value) params.set('date_to', $('stat-to').value);
    if ($('stat-project').value) params.set('project_id', $('stat-project').value);
    if ($('stat-version').value) params.set('version_id', $('stat-version').value);
    const data = await api('/api/test/stats/summary?' + params.toString());
    state.stats = data;
    $('stat-cards').innerHTML = [
      kpiCard('执行数', data.executed, '通过/失败/阻塞/重复'),
      kpiCard('通过', data.pass, '', 'good'),
      kpiCard('失败', data.fail, '', 'bad'),
      kpiCard('阻塞', data.blocked, '', 'warn'),
      kpiCard('重复', data.duplicate, '单列，不计失败/通过率', 'warn'),
      kpiCard('暂缓', data.deferred, '不计执行数', 'warn'),
      kpiCard('通过率', pct(data.pass_rate), 'pass/(pass+fail)',
              data.pass_rate >= 0.9 ? 'good' : ''),
      kpiCard('完成率', pct(data.completion_rate),
              data.assigned_cases == null ? '' :
                (data.done_cases + '/' + data.assigned_cases + ' 用例')),
      kpiCard('缺陷数', data.bugs, '', data.bugs ? 'bad' : ''),
      kpiCard('缺陷密度', data.defect_density, '缺陷/执行'),
    ].join('');
    const cutoff = data.skip_cutoff ? new Date(data.skip_cutoff * 1000) : null;
    $('stat-note').textContent =
      '通过率 = 通过 /（通过 + 失败），阻塞与暂缓都不计入分母；' +
      '执行数 = 通过 + 失败 + 阻塞 + 重复 + 历史跳过；重复单列，不计失败。' +
      (cutoff ? (' 跳过语义切点：' + fmtTime(data.skip_cutoff) +
                 ' 之前的跳过仍算执行，之后的跳过是暂缓，回到待执行。') : '');
    $('stat-meta').textContent = '统计完成 · ' + fmtTime(Date.now() / 1000);
    await loadBugFlow(params);
  }

  async function loadBugFlow(params) {
    try {
      const flow = await api('/api/test/bug-metrics?' + params.toString());
      const hours = (v) => v == null ? '—' : Number(v).toFixed(1) + 'h';
      $('stat-flow-cards').innerHTML = [
        kpiCard('待审核', flow.pending_review, '', flow.pending_review ? 'warn' : ''),
        kpiCard('超时未推进', flow.overdue, '审核/送客 24h、修复 7d、回归 48h',
                flow.overdue ? 'bad' : ''),
        kpiCard('首审通过率', pct(flow.first_review_pass_rate), '首次审核结论'),
        kpiCard('审核均值', hours(flow.avg_review_hours), '提交 → 首次通过'),
        kpiCard('送客户均值', hours(flow.avg_send_hours), '通过 → 首次送出'),
        kpiCard('客户修复均值', hours(flow.avg_fix_hours), '送出 → 客户修复'),
        kpiCard('回归通过率', pct(flow.regression_pass_rate),
                (flow.regression_pass || 0) + ' 通过 / ' + (flow.regression_fail || 0) + ' 不通过'),
        kpiCard('重送率', pct(flow.resend_rate), '有客户单缺陷中送过 ≥2 次'),
        kpiCard('平均轮次', flow.avg_rounds == null ? '—' : Number(flow.avg_rounds).toFixed(1),
                '每缺陷客户单轮次'),
      ].join('');
      $('stat-flow-customers').innerHTML = (flow.by_customer || []).map((c) =>
        '<tr><td>' + esc(c.customer_name) + '</td>' +
        '<td class="num">' + esc(String(c.sent || 0)) + '</td>' +
        '<td class="num">' + esc(String(c.fixed || 0)) + '</td>' +
        '<td class="num">' + esc(String(c.rejected || 0)) + '</td></tr>').join('') ||
        '<tr class="empty-row"><td colspan="4">本期还没有送客户记录</td></tr>';
      $('stat-flow-note').textContent = flow.cutoff
        ? '自 ' + fmtTime(flow.cutoff) + ' 起只统计新缺陷；历史缺口不补假数据，空值显示 —'
        : '暂无流转切点数据';
    } catch (err) {
      $('stat-flow-cards').innerHTML = '<div class="hint">缺陷流转指标加载失败：' +
        esc(err.message) + '</div>';
    }
  }

  // ---------------------------------------------------------------------
  // 报错看板（统计报表子 Tab）
  // ---------------------------------------------------------------------
  function setStatsTab(tab, keepHash) {
    state.statsTab = tab === 'errors' ? 'errors' : 'summary';
    document.querySelectorAll('[data-stat-tab]').forEach((btn) => {
      btn.classList.toggle('on', btn.dataset.statTab === state.statsTab);
    });
    $('stats-pane-summary').hidden = state.statsTab !== 'summary';
    $('stats-pane-errors').hidden = state.statsTab !== 'errors';
    // 项目/版本不参与报错口径：切过去只隐藏，已选值保留。
    $('stat-project-wrap').hidden = state.statsTab === 'errors';
    $('stat-version-wrap').hidden = state.statsTab === 'errors';
    if (!keepHash && history.replaceState) {
      const want = location.pathname + statsHash();
      if (location.pathname + location.hash !== want) {
        history.replaceState(null, '', want);
      }
    }
    if (state.statsTab === 'errors') return loadErrorBoard(false);
    return loadStats();
  }

  function errStationValue() {
    const v = $('err-station').value;
    return v !== '' ? v : (state.errPendingStation || '');
  }

  function errPkgValue() {
    const v = $('err-pkg').value;
    return v || state.errPendingPkg || '';
  }

  function errQueryParams() {
    const params = new URLSearchParams();
    if ($('stat-from').value) params.set('date_from', $('stat-from').value);
    if ($('stat-to').value) params.set('date_to', $('stat-to').value);
    const station = errStationValue();
    if (station !== '') params.set('station_id', station);
    const pkg = errPkgValue();
    if (pkg) params.set('pkg', pkg);
    if ($('err-kind').value) params.set('kind', $('err-kind').value);
    params.set('level', $('err-level').value || 'ef');
    params.set('origin', $('err-origin').value || 'app');
    const kw = ($('err-q').value || '').trim();
    if (kw) params.set('q', kw);
    return params;
  }

  function applyErrQuery(qs) {
    const p = new URLSearchParams(qs || '');
    // 深链两种写法都认：页面自己写 date_from/station_id，监控台写 from/station。
    const from = p.get('date_from') || p.get('from') || '';
    const to = p.get('date_to') || p.get('to') || '';
    if (from) $('stat-from').value = from;
    if (to) $('stat-to').value = to;
    const station = p.has('station_id') ? p.get('station_id')
      : (p.has('station') ? p.get('station') : null);
    if (station !== null) state.errPendingStation = station;
    if (p.has('pkg')) state.errPendingPkg = p.get('pkg');
    if (p.has('kind')) $('err-kind').value = p.get('kind');
    if (p.has('level')) $('err-level').value = p.get('level');
    if (p.has('origin')) $('err-origin').value = p.get('origin');
    if (p.has('q')) $('err-q').value = p.get('q');
    // 监控台只有设备序列号，拿到后按设备找工位。
    state.errDevice = p.get('device') || '';
    if (state.errDevice && station === null) {
      const hit = (state.stations || []).find((s) => s.device === state.errDevice);
      if (hit) state.errPendingStation = String(hit.id);
    }
  }

  function applyDataWindow(win) {
    if (!win) return;
    state.dataWindow = win;
    const keep = Number(win.keep_days || 0);
    const note = $('stat-window-note');
    if (keep > 0) {
      ['stat-from', 'stat-to'].forEach((id) => {
        if (win.min_date) $(id).min = win.min_date;
      });
      note.textContent = '数据窗口：最近 ' + keep + ' 天（服务端 --keep-days ' +
        keep + '），更早的报错已清理；日期最早可选 ' + win.min_date + '。';
    } else {
      ['stat-from', 'stat-to'].forEach((id) => $(id).removeAttribute('min'));
      note.textContent = '数据窗口：永久保留（服务端 --keep-days 0），不限制最早日期。';
    }
    if (win.truncated) note.textContent += ' 所选范围超出窗口，起始日已自动收敛。';
  }

  function fillErrStationOptions(board) {
    const stations = (state.stations || []).slice().sort((a, b) => a.id - b.id);
    const cov = (board && board.coverage) || [];
    const uncap = new Set(cov.filter((c) => c.state === 'not_captured')
      .map((c) => String(c.station_id)));
    const seen = new Set();
    const opts = ['<option value="">全部工位</option>'];
    stations.forEach((s) => {
      const id = String(s.id);
      seen.add(id);
      opts.push('<option value="' + id + '">' +
        esc((s.name || ('工位 ' + id)) + (uncap.has(id) ? '（未采集）' : '')) + '</option>');
    });
    uncap.forEach((id) => {
      if (seen.has(id)) return;
      opts.push('<option value="' + id + '">' +
        esc((id === '0' ? '未关联工位' : '工位 ' + id) + '（未采集）') + '</option>');
    });
    opts.push('<option value="0">未关联工位</option>');
    const sel = $('err-station');
    const keep = state.errPendingStation || sel.value;
    sel.innerHTML = opts.join('');
    state.errPendingStation = '';
    if (keep && Array.from(sel.options).some((o) => o.value === keep)) {
      sel.value = keep;
    } else {
      sel.value = '';
    }
    // 深链只带了设备序列号：映射到工位。
    if (state.errDevice) {
      const hit = stations.find((s) => s.device === state.errDevice);
      if (hit) sel.value = String(hit.id);
      state.errDevice = '';
    }
  }

  async function loadErrPkgs() {
    const params = new URLSearchParams();
    if ($('stat-from').value) params.set('date_from', $('stat-from').value);
    if ($('stat-to').value) params.set('date_to', $('stat-to').value);
    const data = await api('/api/test/errors/pkgs?' + params.toString());
    const sel = $('err-pkg');
    const keep = state.errPendingPkg || sel.value;
    const opts = ['<option value="">全部包名</option>'];
    (data.pkgs || []).forEach((x) => {
      opts.push('<option value="' + esc(x.pkg || '__unknown__') + '">' +
        esc((x.pkg || '未标注') + '（' + x.count + '）') + '</option>');
    });
    sel.innerHTML = opts.join('');
    state.errPendingPkg = '';
    if (keep && Array.from(sel.options).some((o) => o.value === keep)) {
      sel.value = keep;
    }
  }

  async function loadErrorBoard(force) {
    // 报错看板默认看今天；日期与汇总共用同一组输入框，不另起一套。
    if (!$('stat-from').value) $('stat-from').value = reportToday(0);
    if (!$('stat-to').value) $('stat-to').value = reportToday(0);
    const params = errQueryParams();
    const sig = params.toString();
    if (!force && state.errLoaded && state.errSig === sig) return;
    $('err-meta').textContent = '加载中…';
    const data = await api('/api/test/errors/board?' + sig);
    state.errBoard = data;
    state.errSig = sig;
    state.errLoaded = true;
    applyDataWindow(data.window || state.dataWindow);
    fillErrStationOptions(data);
    await loadErrPkgs();
    renderErrBoard();
    state.errPage = 1;
    state.errOpen = '';
    state.errDetail = null;
    state.errDetailFor = '';
    await loadErrRows();
  }

  function errKindText(kind) {
    return { crash: '崩溃', anr: 'ANR', exc: '异常', line: '普通' }[kind] || '普通';
  }

  function originText(origin) {
    return origin === 'sys' ? '系统' : '应用';
  }

  function selectedUncaptured() {
    const sid = $('err-station').value;
    if (sid === '') return null;
    const cov = (state.errBoard && state.errBoard.coverage) || [];
    const hit = cov.find((c) => String(c.station_id) === String(sid));
    return hit && hit.state === 'not_captured' ? hit : null;
  }

  function renderErrBoard() {
    const data = state.errBoard || {};
    const k = data.kpis || {};
    const scope = data.scope || {};
    const uncap = selectedUncaptured();
    $('err-kpis').hidden = !!uncap;
    $('err-trend-panel').hidden = !!uncap;
    $('err-tops').hidden = !!uncap;
    $('err-detail-panel').hidden = !!uncap;
    $('err-scope-note').hidden = !!uncap;
    $('err-kpis').innerHTML = [
      kpiCard(scope.level === 'w' ? 'W 级日志' : '报错总数（E 及以上）', k.total,
              scope.level === 'w' ? 'W 不计入默认报错总数' : 'SUM(条数)',
              k.total ? 'bad' : ''),
      kpiCard('崩溃', k.crash, '含在总数内', k.crash ? 'bad' : ''),
      kpiCard('ANR', k.anr, '含在总数内', k.anr ? 'warn' : ''),
      kpiCard('涉及会话', k.sessions, '被污染的执行次数'),
      kpiCard('涉及工位', k.stations,
              k.uncaptured_stations ? '另有 ' + k.uncaptured_stations + ' 台未采集'
                : '不含未关联工位'),
      kpiCard('独立指纹', k.fingerprints, '多少个不同问题'),
    ].join('');
    $('err-scope-note').textContent = [
      scope.level === 'w' ? '当前筛选：仅 W 级日志（W 不计入默认报错总数）。'
        : '当前筛选：E 及以上（F 计入）。',
      scope.origin === 'sys' ? '来源：仅系统日志，不计入默认报错口径。'
        : (scope.origin === 'all' ? '来源：应用 + 系统。'
          : '来源：仅应用（系统噪声默认隐藏）。'),
      scope.kind ? '类型：' + ({ crash: '崩溃', anr: 'ANR', other: '普通错误' }[scope.kind] || scope.kind) + '。' : '',
      scope.pkg === '__unknown__' ? '包名：未标注。' : '',
    ].filter(Boolean).join(' ');
    renderErrCoverage(data);
    renderErrTrend(data);
    renderErrTops(data);
    renderErrUncaptured();
    const keep = Number((data.window || {}).keep_days || 0);
    $('err-note').textContent =
      '① 默认只统计 E 及以上（含 F）；W 单独筛选，不计入默认报错总数。' +
      '② 默认只统计应用日志，系统噪声（ActivityManager / lowmemorykiller 等）需切「全部来源 / 仅系统」。' +
      '③ 只统计服务端保留窗口内的数据（当前' + (keep > 0 ? '最近 ' + keep + ' 天' : '永久保留') + '）。' +
      '④ 与监控台「报错」Tab 数字不同：那边含 W 与系统日志、且只看当前会话；本页按筛选跨会话聚合。' +
      '⑤ 与「汇总」子 Tab 不互相校验：汇总按执行算通过率，看板按报错条数。' +
      '⑥ 工位归属优先取执行记录的工位，取不到才按设备当前绑定兜底；未采集工位显示「未采集」，不是 0。';
  }

  function renderErrCoverage(data) {
    const box = $('err-cover');
    const bad = (data.coverage || []).filter((c) => c.state !== 'captured');
    if (!bad.length) { box.hidden = true; box.innerHTML = ''; return; }
    box.hidden = false;
    box.innerHTML = bad.map((c) => {
      const name = c.station_name || (c.station_id ? ('工位 ' + c.station_id) : '未关联工位');
      if (c.state === 'not_captured') {
        return '<button type="button" data-err-cover-station="' + c.station_id + '">' +
          esc(name) + ' 未开启报错采集，已显示未采集</button>';
      }
      return '<span>' + esc(name) + ' 部分会话未采集（' + c.captured + '/' +
        c.sessions + '），数字只含已采集部分</span>';
    }).join('');
  }

  function renderErrTrend(data) {
    const trend = data.trend || { bucket: 'hour', points: [] };
    const points = trend.points || [];
    const max = Math.max(1, ...points.map((p) => p.count));
    $('err-trend-note').textContent = (trend.bucket === 'day' ? '按自然日' : '按小时') +
      '堆叠：崩溃 / ANR / 普通';
    const step = Math.max(1, Math.ceil(points.length / 12));
    $('err-trend').innerHTML = points.map((p, i) => {
      const segs = [['crash', p.crash], ['anr', p.anr], ['other', p.other]]
        .filter((x) => x[1] > 0)
        .map((x) => '<i class="' + x[0] + '" style="height:' +
          Math.max(2, Math.round((x[1] / max) * 100)) + '%"></i>').join('');
      const label = trend.bucket === 'day' ? p.label.slice(5) : p.label.slice(11, 16);
      return '<div class="err-bar" title="' + esc(p.label + ' · ' + p.count + ' 条') + '">' +
        '<div class="err-bar-stack">' + segs + '</div>' +
        '<b>' + (i % step === 0 ? esc(label) : '') + '</b></div>';
    }).join('') || '<div class="hint">所选范围没有报错</div>';
  }

  function renderErrTops(data) {
    const fmtRow = (left, n) => '<div class="err-top-row"><span title="' + esc(left) +
      '">' + esc(left) + '</span><b>' + (n == null ? '—' : n) + '</b></div>';
    const fps = data.top_fingerprints || [];
    $('err-top-fp').innerHTML = fps.length ? fps.map((r) =>
      fmtRow(errKindText(r.kind) + ' · ' + (r.tag || '-') + ' · ' +
        (r.message || '').slice(0, 40), r.n)).join('')
      : '<div class="hint">暂无</div>';
    const pkgs = data.top_pkgs || [];
    $('err-top-pkg').innerHTML = pkgs.length ? pkgs.map((r) =>
      fmtRow(r.pkg || '未标注', r.n)).join('') : '<div class="hint">暂无</div>';
    const stations = data.top_stations || [];
    $('err-top-station').innerHTML = stations.length ? stations.map((r) =>
      fmtRow(r.station_name || (r.station_id ? ('工位 ' + r.station_id) : '未关联工位'),
        r.n)).join('') : '<div class="hint">暂无</div>';
  }

  function renderErrUncaptured() {
    const box = $('err-uncaptured');
    const cov = selectedUncaptured();
    if (!cov) { box.hidden = true; box.innerHTML = ''; return; }
    const name = cov.station_name || (cov.station_id ? ('工位 ' + cov.station_id) : '未关联工位');
    box.hidden = false;
    box.innerHTML = '<div class="panel-head"><h2>' + esc(name) +
      ' 未开启 logcat 报错采集</h2></div>' +
      '<div class="err-empty-card">这台工位这段时间有 ' + cov.sessions +
      ' 次执行，但没有开启报错采集，所以没有报错可看——不是 0 条。' +
      '<div class="hint">开启方式：服务端 --run-logcat-devices 加上该工位设备（或设为 *）。</div>' +
      '<button class="btn" type="button" data-err-goto-results="1">看这台工位的执行记录 →</button></div>';
  }

  function errEmptyText() {
    const board = state.errBoard || {};
    const cov = board.coverage || [];
    const anySessions = cov.some((c) => (c.sessions || 0) > 0);
    if (!anySessions) {
      return '这段时间没有任何执行会话：可能没开采集、工位离线，或超出保留窗口。' +
        '<br><button class="btn" type="button" data-err-quick="7">放宽到近 7 天</button>' +
        '<button class="btn" type="button" data-err-quick="30">看最近 30 天</button>';
    }
    if (((board.kpis || {}).total || 0) === 0) {
      return '这段范围有采集、确实没有报错；换级别或来源试试。' +
        '<br><button class="btn" type="button" data-err-reset="1">清除筛选</button>';
    }
    return '当前页没有数据';
  }

  function renderErrPager() {
    const pages = Math.max(1, Math.ceil(state.errTotal / state.errPageSize));
    $('err-page-info').textContent = '第 ' + state.errPage + ' / ' + pages +
      ' 页 · 共 ' + state.errTotal + ' 行';
    $('err-prev').disabled = state.errPage <= 1;
    $('err-next').disabled = state.errPage >= pages;
  }

  function errDetailHtml() {
    const d = state.errDetail;
    if (!d) return '<div class="hint">会话明细加载中…</div>';
    const sessions = (d.sessions || []).map((s) => {
      const sid = encodeURIComponent(s.session_id || '');
      const who = s.station_name || (s.station_id ? ('工位 ' + s.station_id) : '未关联工位');
      const replay = '/?session=' + sid +
        (TOKEN ? '&token=' + encodeURIComponent(TOKEN) : '') + '#session=' + sid;
      return '<div class="err-session">' +
        '<a href="' + replay + '" target="_blank" rel="noopener">' +
        esc(s.session_id || '') + ' 在监控台回放</a>' +
        '<span>' + esc(who) + '</span><span>' + esc(s.pkg || '未标注') + '</span>' +
        '<span>' + fmtTime(s.first_ts) + ' → ' + fmtTime(s.last_ts) + '</span>' +
        '<b>' + (s.n || 0) + ' 条</b>' +
        (s.run_id ? '<a href="#results" data-err-run="' + esc(s.run_id) +
          '">看这次执行的测试结果 →</a>' : '') + '</div>';
    }).join('');
    return '<div class="err-detail"><div class="hint">' +
      esc(errKindText(d.kind)) + ' · ' + esc(originText(d.origin)) + ' · ' +
      esc(d.tag || '') + '</div>' +
      '<div class="err-detail-msg">' + esc(d.message || '') + '</div>' +
      (d.stack ? '<pre class="err-stack">' + esc(d.stack) + '</pre>' : '') +
      '<div class="hint">出现过的会话（最多 50 条）</div>' +
      (sessions || '<div class="hint">无会话记录</div>') + '</div>';
  }

  function renderErrRows() {
    const fpView = state.errView !== 'station_pkg';
    document.querySelectorAll('[data-err-view]').forEach((b) => {
      b.classList.toggle('on', b.dataset.errView === (fpView ? 'fingerprint' : 'station_pkg'));
    });
    $('err-thead').innerHTML = fpView
      ? '<tr><th>类型</th><th>级别</th><th>来源</th><th>TAG</th><th>消息</th>' +
        '<th class="num">次数</th><th class="num">会话</th><th class="num">工位</th>' +
        '<th>最近</th><th>证据</th></tr>'
      : '<tr><th>工位</th><th>包名</th><th class="num">报错数</th><th class="num">崩溃</th>' +
        '<th class="num">ANR</th><th class="num">会话</th><th class="num">指纹</th>' +
        '<th>Top 指纹</th><th>最近</th></tr>';
    const rows = state.errRows || [];
    if (!rows.length) {
      $('err-rows').innerHTML = '<tr><td colspan="10"><div class="err-empty-card">' +
        errEmptyText() + '</div></td></tr>';
      renderErrPager();
      return;
    }
    $('err-rows').innerHTML = rows.map((r) => {
      if (!fpView) {
        const who = r.station_name ||
          (r.station_id ? ('工位 ' + r.station_id) : '未关联工位');
        if (r.state === 'not_captured') {
          return '<tr data-err-station-row="' + r.station_id + '">' +
            '<td>' + esc(who) + ' <span class="stage-tag cancelled">未采集</span></td>' +
            '<td>—</td><td class="num">未采集</td><td class="num">—</td>' +
            '<td class="num">—</td><td class="num">' + (r.sessions_total || 0) + '</td>' +
            '<td class="num">—</td><td class="hint">没有开启 logcat 报错采集</td>' +
            '<td>' + (r.last_ts ? fmtTime(r.last_ts) : '—') + '</td></tr>';
        }
        const top = ((r.top_tag || '') + ' ' + (r.top_msg || '')).trim();
        return '<tr data-err-station-row="' + r.station_id + '">' +
          '<td>' + esc(who) + '</td><td>' + esc(r.pkg || '未标注') + '</td>' +
          '<td class="num">' + (r.count || 0) + '</td>' +
          '<td class="num">' + (r.crash || 0) + '</td>' +
          '<td class="num">' + (r.anr || 0) + '</td>' +
          '<td class="num">' + (r.sessions || 0) + '</td>' +
          '<td class="num">' + (r.fingerprints || 0) + '</td>' +
          '<td title="' + esc(top) + '">' + esc(top.slice(0, 48) || '—') + '</td>' +
          '<td>' + (r.last_ts ? fmtTime(r.last_ts) : '—') + '</td></tr>';
      }
      const open = state.errOpen === r.fingerprint;
      let html = '<tr data-err-fp="' + esc(r.fingerprint) + '">' +
        '<td>' + esc(errKindText(r.kind)) + '</td>' +
        '<td>' + esc(r.level || '') + '</td>' +
        '<td' + (r.origin === 'sys' ? ' class="err-sys"' : '') + '>' +
        esc(originText(r.origin)) + '</td>' +
        '<td>' + esc(r.tag || '') + '</td>' +
        '<td title="' + esc(r.message || '') + '">' +
        esc((r.message || '').slice(0, 90)) + '</td>' +
        '<td class="num">' + (r.n || 0) + '</td>' +
        '<td class="num">' + (r.sessions || 0) + '</td>' +
        '<td class="num">' + (r.stations || 0) + '</td>' +
        '<td>' + (r.last_ts ? fmtTime(r.last_ts) : '—') + '</td>' +
        '<td>' + (r.evidence ? '<span class="status-tag pass">有</span>' : '—') + '</td></tr>';
      if (open) {
        html += '<tr class="err-detail-row"><td colspan="10">' + errDetailHtml() + '</td></tr>';
      }
      return html;
    }).join('');
    renderErrPager();
  }

  async function loadErrRows() {
    const params = errQueryParams();
    params.set('group_by', state.errView);
    params.set('page', String(state.errPage));
    params.set('page_size', String(state.errPageSize));
    const data = await api('/api/test/errors/groups?' + params.toString());
    state.errRows = data.rows || [];
    state.errTotal = data.total || 0;
    renderErrRows();
    $('err-meta').textContent = '明细已更新 · ' + fmtTime(Date.now() / 1000);
  }

  async function loadErrFingerprint(fp) {
    const params = errQueryParams();
    params.set('fp', fp);
    const data = await api('/api/test/errors/fingerprint?' + params.toString());
    if (state.errDetailFor !== fp) return;
    state.errDetail = data;
    renderErrRows();
  }

  function resetErrFilters() {
    $('err-station').value = '';
    $('err-pkg').value = '';
    $('err-kind').value = '';
    $('err-level').value = 'ef';
    $('err-origin').value = 'app';
    $('err-q').value = '';
    $('stat-from').value = reportToday(-6);
    $('stat-to').value = reportToday(0);
    state.errPage = 1;
    state.errOpen = '';
    loadErrorBoard(true).catch((e) => toast(e.message, true));
  }

  function errQuickRange(value) {
    const keep = Number((state.dataWindow || {}).keep_days || 0);
    const maxSpan = keep > 0 ? keep : 90;
    if (value === 'today') {
      $('stat-from').value = reportToday(0);
      $('stat-to').value = reportToday(0);
    } else if (value === 'yesterday') {
      $('stat-from').value = reportToday(-1);
      $('stat-to').value = reportToday(-1);
    } else {
      const span = Math.min(Number(value) || 7, maxSpan);
      $('stat-from').value = reportToday(-(span - 1));
      $('stat-to').value = reportToday(0);
    }
    state.errPage = 1;
    state.errOpen = '';
    loadErrorBoard(true).catch((e) => toast(e.message, true));
  }

  function exportErrCsv() {
    const params = errQueryParams();
    params.set('group_by', state.errView);
    return downloadXlsx($('err-export'),
      '/api/test/errors/export?' + params.toString(), '报错看板.csv');
  }

  function bindErrorBoard() {
    document.querySelectorAll('[data-stat-tab]').forEach((btn) => {
      btn.addEventListener('click', () => {
        setStatsTab(btn.dataset.statTab).catch((e) => toast(e.message, true));
      });
    });
    document.addEventListener('click', (ev) => {
      const quick = ev.target.closest('[data-err-quick]');
      if (quick) { errQuickRange(quick.dataset.errQuick); return; }
      const reset = ev.target.closest('[data-err-reset]');
      if (reset) { resetErrFilters(); return; }
      const cover = ev.target.closest('[data-err-cover-station]');
      if (cover) {
        $('err-station').value = cover.dataset.errCoverStation;
        loadErrorBoard(true).catch((e) => toast(e.message, true));
        return;
      }
      if (ev.target.closest('[data-err-goto-results]')) {
        showTab('results');
      }
    });
    document.querySelectorAll('[data-err-view]').forEach((btn) => {
      btn.addEventListener('click', () => {
        state.errView = btn.dataset.errView === 'station_pkg'
          ? 'station_pkg' : 'fingerprint';
        state.errPage = 1;
        state.errOpen = '';
        state.errDetail = null;
        state.errDetailFor = '';
        loadErrRows().catch((e) => toast(e.message, true));
      });
    });
    $('err-query').addEventListener('click', () => {
      state.errPage = 1;
      state.errOpen = '';
      loadErrorBoard(true).catch((e) => toast(e.message, true));
    });
    $('err-reset').addEventListener('click', resetErrFilters);
    $('err-export').addEventListener('click', exportErrCsv);
    $('err-q').addEventListener('keydown', (ev) => {
      if (ev.key === 'Enter') $('err-query').click();
    });
    ['err-station', 'err-pkg', 'err-kind', 'err-level', 'err-origin']
      .forEach((id) => {
        $(id).addEventListener('change', () => {
          state.errPage = 1;
          state.errOpen = '';
          loadErrorBoard(true).catch((e) => toast(e.message, true));
        });
      });
    $('err-prev').addEventListener('click', () => {
      if (state.errPage <= 1) return;
      state.errPage -= 1;
      state.errOpen = '';
      loadErrRows().catch((e) => toast(e.message, true));
    });
    $('err-next').addEventListener('click', () => {
      const pages = Math.max(1, Math.ceil(state.errTotal / state.errPageSize));
      if (state.errPage >= pages) return;
      state.errPage += 1;
      state.errOpen = '';
      loadErrRows().catch((e) => toast(e.message, true));
    });
    $('err-rows').addEventListener('click', (ev) => {
      const runLink = ev.target.closest('[data-err-run]');
      if (runLink) {
        ev.preventDefault();
        showTab('results');
        return;
      }
      const fpRow = ev.target.closest('[data-err-fp]');
      if (fpRow) {
        const fp = fpRow.dataset.errFp;
        if (state.errOpen === fp) {
          state.errOpen = '';
          state.errDetail = null;
          state.errDetailFor = '';
          renderErrRows();
          return;
        }
        state.errOpen = fp;
        state.errDetail = null;
        state.errDetailFor = fp;
        renderErrRows();
        loadErrFingerprint(fp).catch((e) => toast(e.message, true));
        return;
      }
      const stRow = ev.target.closest('[data-err-station-row]');
      if (stRow) {
        $('err-station').value = stRow.dataset.errStationRow;
        loadErrorBoard(true).catch((e) => toast(e.message, true));
      }
    });
  }

  // ---------------------------------------------------------------------
  // M1: accounts
  // ---------------------------------------------------------------------
  async function loadCustomers() {
    const data = await api('/api/test/bug-customers');
    state.bugCustomers = data.customers || [];
    $('cust-rows').innerHTML = state.bugCustomers.map((c) => '<tr>' +
      '<td class="mono">' + c.id + '</td>' +
      '<td>' + esc(c.name) + '</td>' +
      '<td class="mono">' + esc(c.code || '—') + '</td>' +
      '<td>' + (c.active ? '<span class="status-tag pass">启用</span>'
        : '<span class="status-tag expired">停用</span>') + '</td>' +
      '<td>' + esc(c.note || '') + '</td>' +
      '<td><button class="op-link" data-cust-toggle="' + c.id + '" data-next="' +
      (c.active ? '0' : '1') + '">' + (c.active ? '停用' : '启用') + '</button></td>' +
      '</tr>').join('') || '<tr class="empty-row"><td colspan="6">还没有客户档案</td></tr>';
    $('cust-meta').textContent = '共 ' + state.bugCustomers.length + ' 个客户';
    fillBugScope();
  }

  async function createCustomer() {
    const name = $('cust-name').value.trim();
    if (!name) { toast('客户名称必填', true); return; }
    await api('/api/test/bug-customers', {
      method: 'POST',
      body: JSON.stringify({ name: name, code: $('cust-code').value.trim(),
                             note: $('cust-note').value.trim(),
                             active: Number($('cust-active').value) }),
    });
    $('cust-name').value = '';
    $('cust-code').value = '';
    $('cust-note').value = '';
    toast('客户已新增');
    await loadCustomers();
  }

  async function loadAccounts() {
    const data = await api('/api/auth/accounts');
    state.accounts = data.accounts || [];
    state.accountRoles = data.roles || [];
    const roles = state.accountRoles.map((r) =>
      '<option value="' + r.value + '">' + esc(r.label) + '</option>').join('');
    const rows = state.accounts.map((a) => {
      const roleSelect = '<select class="rebind-select" data-acct-role="' + a.id + '">' +
        state.accountRoles.map((r) => '<option value="' + r.value + '"' +
          (a.role === r.value ? ' selected' : '') + '>' + esc(r.label) + '</option>').join('') +
        '</select>';
      const ops = [
        '<button class="op-link" data-acct-reset="' + a.id + '">重置密码</button>',
        '<button class="op-link ' + (a.active ? 'danger' : '') + '" data-acct-active="' +
          a.id + '" data-next="' + (a.active ? '0' : '1') + '">' +
          (a.active ? '停用' : '启用') + '</button>',
      ].join(' ');
      return '<tr>' +
        '<td class="mono">' + a.id + '</td>' +
        '<td>' + esc(a.name || '') + '</td>' +
        '<td class="mono">' + esc(a.code || '—') + '</td>' +
        '<td class="mono">' + esc(a.username || '（未开号）') + '</td>' +
        '<td>' + roleSelect + '</td>' +
        '<td>' + (a.active ? '<span class="status-tag pass">启用</span>'
                            : '<span class="status-tag expired">停用</span>') +
          (a.must_change_password ? '<div class="mono">待改密</div>' : '') + '</td>' +
        '<td class="mono">' + (a.last_login_at ? fmtTime(a.last_login_at) : '—') + '</td>' +
        '<td>' + ops + '</td></tr>';
    });
    $('acct-rows').innerHTML = rows.length ? rows.join('')
      : '<tr class="empty-row"><td colspan="8">还没有人员，先新增人员并开号</td></tr>';
    $('acct-meta').textContent = '共 ' + state.accounts.length + ' 人 · 初始密码首次登录必须修改';
    if (can('manage_customers')) {
      await loadCustomers();
    }
  }

  async function batchAccounts() {
    const password = $('acct-batch-password').value;
    if (password.length < 8) { toast('初始密码至少 8 位', true); return; }
    $('acct-batch').disabled = true;
    try {
      const data = await api('/api/auth/accounts/batch', {
        method: 'POST',
        body: JSON.stringify({ password: password, role: $('acct-batch-role').value,
                               must_change_password: true }),
      });
      const created = data.created || [];
      $('acct-batch-meta').textContent = '新开 ' + created.length + ' 个账号' +
        (data.skipped && data.skipped.length ? '，跳过 ' + data.skipped.length + ' 个' : '');
      toast(created.length ? '已开通 ' + created.length + ' 个账号，初始密码：' + password
                           : '没有需要开号的人员');
      await loadAccounts();
    } finally {
      $('acct-batch').disabled = false;
    }
  }

  async function createAccount() {
    const name = $('acct-name').value.trim();
    const username = $('acct-username').value.trim();
    const password = $('acct-password').value;
    if (!name || !username) { toast('请填写姓名和账号', true); return; }
    if (!/^[A-Za-z0-9][A-Za-z0-9._-]{2,31}$/.test(username)) {
      toast('账号需为 3-32 位字母/数字/._-', true); return;
    }
    if (password.length < 8) { toast('初始密码至少 8 位', true); return; }
    await api('/api/auth/accounts', {
      method: 'POST',
      body: JSON.stringify({ name: name, code: $('acct-code').value.trim(),
                             username: username, password: password,
                             role: $('acct-role').value,
                             must_change_password: true }),
    });
    toast('已创建人员并开通账号');
    $('acct-name').value = '';
    $('acct-code').value = '';
    $('acct-username').value = '';
    await loadAccounts();
    await loadBootstrap();
  }

  async function resetAccount(pid) {
    const password = window.prompt('为该账号设置新的初始密码（至少 8 位）', 'Perfbox@2026');
    if (!password) return;
    if (password.length < 8) { toast('密码至少 8 位', true); return; }
    await api('/api/auth/accounts/' + pid + '/reset', {
      method: 'POST',
      body: JSON.stringify({ password: password, role:
        (state.accounts.find((a) => a.id === pid) || {}).role || 'tester',
        must_change_password: true }),
    });
    toast('已重置为初始密码，下次登录需改密');
    await loadAccounts();
  }

  async function setAccountRole(pid, role) {
    await api('/api/auth/accounts/' + pid, {
      method: 'PUT', body: JSON.stringify({ role: role }) });
    toast('角色已更新');
    await loadAccounts();
  }

  async function setAccountActive(pid, active) {
    await api('/api/auth/accounts/' + pid, {
      method: 'PUT', body: JSON.stringify({ active: !!active }) });
    toast(active ? '账号已启用' : '账号已停用');
    await loadAccounts();
  }

  function bindNewTabs() {
    $('logout-btn').addEventListener('click', logout);
    document.querySelectorAll('.tab[data-tab="bugs"]').forEach((tab) => {
      tab.addEventListener('click', () => {
        loadBugCustomersAndBatches()
          .then(() => (state.bugView === 'batches' ? loadBatches() : loadBugs()))
          .catch((e) => toast(e.message, true));
      });
    });
    document.querySelectorAll('.tab[data-tab="regressions"]').forEach((tab) => {
      tab.addEventListener('click', () => (state.regView === 'board'
        ? loadRegBoard() : loadRegressions())
        .catch((e) => toast(e.message, true)));
    });
    $('reg-search').addEventListener('click', () => {
      state.regPage = 1;
      loadRegressions().catch((e) => toast(e.message, true));
    });
    $('reg-state-filter').addEventListener('change', () => {
      state.regPage = 1;
      loadRegressions().catch((e) => toast(e.message, true));
    });
    $('reg-person-filter').addEventListener('change', () => {
      state.regPage = 1;
      loadRegressions().catch((e) => toast(e.message, true));
    });
    $('reg-project').addEventListener('change', () => {
      $('reg-version').innerHTML = versionOptions(Number($('reg-project').value) || 0);
      state.regPage = 1;
      loadRegressions().catch((e) => toast(e.message, true));
    });
    $('reg-version').addEventListener('change', () => {
      state.regPage = 1;
      loadRegressions().catch((e) => toast(e.message, true));
    });
    $('reg-prev').addEventListener('click', () => {
      if (state.regPage > 1) { state.regPage -= 1; loadRegressions().catch((e) => toast(e.message, true)); }
    });
    $('reg-next').addEventListener('click', () => {
      const pages = Math.max(1, Math.ceil(state.regTotal / 50));
      if (state.regPage < pages) { state.regPage += 1; loadRegressions().catch((e) => toast(e.message, true)); }
    });
    $('reg-rows').addEventListener('click', (ev) => {
      const hit = ev.target.closest('[data-bug]');
      if (hit) openBug(Number(hit.dataset.bug)).catch((e) => toast(e.message, true));
    });
    $('bug-regression-filter').addEventListener('change', () => {
      state.bugPage = 1;
      loadBugs().catch((e) => toast(e.message, true));
    });
    $('bm-regression-actions').addEventListener('click', (ev) => {
      const hit = ev.target.closest('[data-bug-reg]');
      if (!hit) return;
      if (hit.dataset.bugReg === 'assign') {
        assignRegression().catch((e) => toast(e.message, true));
      } else if (hit.dataset.bugReg === 'cancel') {
        cancelRegression().catch((e) => toast(e.message, true));
      }
    });
    // 统计报表的加载统一走 showTab -> setStatsTab（汇总/报错看板各自懒加载），
    // 这里不再重复绑定，避免一次点击发两遍请求。
    document.querySelectorAll('.tab[data-tab="accounts"]').forEach((tab) => {
      tab.addEventListener('click', () => loadAccounts().catch((e) => toast(e.message, true)));
    });
    $('bug-search').addEventListener('click', () => {
      state.bugPage = 1;
      state.bugFilters = {};
      loadBugs().catch((e) => toast(e.message, true));
    });
    bindBugHeaderFilters();
    ['bug-state-filter', 'bug-severity-filter'].forEach((id) => {
      const el = $(id);
      if (el) el.addEventListener('change', () => {
        state.bugPage = 1;
        loadBugs().catch((e) => toast(e.message, true));
      });
    });
    $('bug-export').addEventListener('click', () => {
      exportBugs($('bug-export')).catch((e) => toast(e.message, true));
    });
    $('bug-q').addEventListener('keydown', (e) => {
      if (e.key === 'Enter') $('bug-search').click();
    });
    $('bug-project').addEventListener('change', () => {
      $('bug-version').innerHTML = versionOptions(Number($('bug-project').value) || 0);
      state.bugPage = 1;
      loadBugs().catch((e) => toast(e.message, true));
    });
    $('bug-version').addEventListener('change', () => {
      state.bugPage = 1;
      loadBugs().catch((e) => toast(e.message, true));
    });
    $('bug-probability-filter').addEventListener('change', () => {
      state.bugPage = 1;
      loadBugs().catch((e) => toast(e.message, true));
    });
    $('bug-prev').addEventListener('click', () => {
      if (state.bugPage > 1) { state.bugPage -= 1; loadBugs().catch((e) => toast(e.message, true)); }
    });
    $('bug-next').addEventListener('click', () => {
      const pages = Math.max(1, Math.ceil(state.bugTotal / 50));
      if (state.bugPage < pages) { state.bugPage += 1; loadBugs().catch((e) => toast(e.message, true)); }
    });
    $('bug-rows').addEventListener('click', (ev) => {
      const hit = ev.target.closest('[data-bug]');
      if (hit) openBug(Number(hit.dataset.bug)).catch((e) => toast(e.message, true));
    });
    document.addEventListener('click', (ev) => {
      const hit = ev.target.closest('[data-run-bugs]');
      if (!hit) return;
      state.bugFilters = { run_id: hit.dataset.runBugs };
      state.bugPage = 1;
      const tab = document.querySelector('.tab[data-tab="bugs"]');
      if (tab) tab.click();
      loadBugs().catch((e) => toast(e.message, true));
    });
    document.addEventListener('click', (ev) => {
      const hit = ev.target.closest('[data-new-bug-run]');
      if (!hit) return;
      state.bugFilters = { run_id: hit.dataset.newBugRun };
      state.bugPage = 1;
      const tab = document.querySelector('.tab[data-tab="bugs"]');
      if (tab) tab.click();
      loadBugs().catch(() => {});
      createBugManual(hit.dataset.newBugRun);
    });
    $('bm-close').addEventListener('click', () => { $('bug-modal').hidden = true; });
    $('bm-save').addEventListener('click', () => saveBugDetail()
      .catch((e) => toast(e.message, true)));
    $('bm-actions').addEventListener('click', (ev) => {
      const hit = ev.target.closest('[data-bug-state]');
      if (hit) moveBug(hit.dataset.bugState).catch((e) => toast(e.message, true));
    });
    $('bm-run-links').addEventListener('click', (ev) => {
      const pack = ev.target.closest('[data-bug-package]');
      if (pack) {
        packageBug(pack.dataset.bugPackage, pack);
        return;
      }
      const hit = ev.target.closest('[data-log-run]');
      if (hit) openLogs(hit.dataset.logRun);
    });
    $('bug-new').addEventListener('click', () => createBugManual(state.bugFilters.run_id || '')
      .catch((e) => toast(e.message, true)));
    $('bn-cancel').addEventListener('click', () => { $('bug-new-modal').hidden = true; });
    $('bn-save').addEventListener('click', () => submitBugManual()
      .catch((e) => toast(e.message, true)));

    // ---- V1 缺陷流程交互 ----
    document.querySelectorAll('[data-bug-view]').forEach((el) => {
      el.addEventListener('click', () => switchBugView(el.dataset.bugView));
    });
    $('bug-stage-tabs').addEventListener('click', (ev) => {
      if (ev.target.closest('[data-review-queue]')) {
        openPendingReviewQueue().catch((e) => toast(e.message, true));
        return;
      }
      const hit = ev.target.closest('[data-stage]');
      if (hit) {
        state.bugStage = hit.dataset.stage;
        state.bugPage = 1;
        loadBugs().catch((e) => toast(e.message, true));
      }
    });
    ['bug-customer', 'bug-batch', 'bug-order'].forEach((id) => {
      if ($(id)) $(id).addEventListener('change', () => {
        state.bugPage = 1;
        loadBugs().catch((e) => toast(e.message, true));
      });
    });
    $('bug-rows').addEventListener('change', (ev) => {
      const pick = ev.target.closest('.bug-pick');
      if (!pick) return;
      const id = Number(pick.dataset.id);
      if (pick.checked) state.bugSelected.add(id);
      else state.bugSelected.delete(id);
      updateBugBulk();
    });
    $('bug-check-page').addEventListener('change', (ev) => {
      (state.bugs || []).forEach((b) => {
        if (ev.target.checked) state.bugSelected.add(Number(b.id));
        else state.bugSelected.delete(Number(b.id));
      });
      loadBugs().catch((e) => toast(e.message, true));
    });
    $('bug-bulk').addEventListener('click', (ev) => {
      const hit = ev.target.closest('[data-bug-bulk]');
      if (hit) runBulkAction(hit.dataset.bugBulk);
    });
    $('bug-rows').addEventListener('click', (ev) => {
      const review = ev.target.closest('[data-review-bug]');
      if (review) {
        openReviewQueue([Number(review.dataset.reviewBug)]);
        return;
      }
      const external = ev.target.closest('[data-external-bug]');
      if (external) {
        openExternal(Number(external.dataset.externalBug)).catch((e) =>
          toast(e.message, true));
      }
    });
    // 审核抽屉
    $('rv-close').addEventListener('click', () => { $('bug-review-modal').hidden = true; });
    $('rv-approve').addEventListener('click', () => submitReview('approve')
      .catch((e) => toast(e.message, true)));
    $('rv-reject').addEventListener('click', () => submitReview('reject')
      .catch((e) => toast(e.message, true)));
    $('rv-prev').addEventListener('click', () => {
      if (state.reviewIndex > 0) { state.reviewIndex -= 1; showReviewItem(); }
    });
    $('rv-next').addEventListener('click', () => {
      if (state.reviewIndex < state.reviewQueue.length - 1) {
        state.reviewIndex += 1;
        showReviewItem().catch((e) => toast(e.message, true));
      }
    });
    $('rv-queue').addEventListener('click', (ev) => {
      const hit = ev.target.closest('[data-rv-idx]');
      if (hit) {
        state.reviewIndex = Number(hit.dataset.rvIdx);
        showReviewItem().catch((e) => toast(e.message, true));
      }
    });
    document.querySelectorAll('input[name="rv-decision"]').forEach((el) => {
      el.addEventListener('change', () => setReviewDecision(el.value));
    });
    // 批次
    $('batch-search').addEventListener('click', () => {
      state.batchPage = 1;
      loadBatches().catch((e) => toast(e.message, true));
    });
    ['batch-customer-filter', 'batch-state-filter'].forEach((id) => {
      $(id).addEventListener('change', () => {
        state.batchPage = 1;
        loadBatches().catch((e) => toast(e.message, true));
      });
    });
    $('batch-prev').addEventListener('click', () => {
      if (state.batchPage > 1) { state.batchPage -= 1; loadBatches(); }
    });
    $('batch-next').addEventListener('click', () => {
      const pages = Math.max(1, Math.ceil(state.batchTotal / 50));
      if (state.batchPage < pages) { state.batchPage += 1; loadBatches(); }
    });
    $('batch-rows').addEventListener('click', (ev) => {
      const open = ev.target.closest('[data-batch-open]');
      if (open) { openBatch(Number(open.dataset.batchOpen)).catch((e) => toast(e.message, true)); return; }
      const fill = ev.target.closest('[data-batch-fill]');
      if (fill) { openFill('batch', Number(fill.dataset.batchFill)); return; }
      const exp = ev.target.closest('[data-batch-export]');
      if (exp) {
        openBatch(Number(exp.dataset.batchExport)).then(() =>
          exportBatch('xlsx', $('batch-export-xlsx'))).catch((e) => toast(e.message, true));
      }
    });
    $('batch-new').addEventListener('click', () => {
      if (!state.bugSelected.size) { toast('先在缺陷列表勾选待送客户的缺陷', true); return; }
      openBatchCreate(selectedBugIds());
    });
    $('batch-export-xlsx').addEventListener('click', () => exportBatch('xlsx',
      $('batch-export-xlsx')).catch((e) => toast(e.message, true)));
    $('batch-export-csv').addEventListener('click', () => exportBatch('csv',
      $('batch-export-csv')).catch((e) => toast(e.message, true)));
    $('batch-submit').addEventListener('click', () => submitBatch(state.batchId)
      .catch((e) => toast(e.message, true)));
    $('batch-fill').addEventListener('click', () => openFill('batch', state.batchId));
    $('batch-cancel').addEventListener('click', () => openReason('作废批次', {
      onSave: async (reason) => {
        await api('/api/test/bug-batches/' + state.batchId + '/cancel', {
          method: 'POST', body: JSON.stringify({ reason: reason }),
        });
        toast('批次已作废');
        await loadBatches();
        await openBatch(state.batchId);
        await loadBugs();
      },
    }));
    $('bb-cancel').addEventListener('click', () => { $('bug-batch-modal').hidden = true; });
    $('bb-save').addEventListener('click', () => submitBatchCreate()
      .catch((e) => toast(e.message, true)));
    // 回填 / 客户信息
    $('bfill-preview').addEventListener('click', fillPreview);
    $('bfill-cancel').addEventListener('click', () => { $('bug-fill-modal').hidden = true; });
    $('bfill-save').addEventListener('click', () => saveFill()
      .catch((e) => toast(e.message, true)));
    $('bx-cancel').addEventListener('click', () => { $('bug-external-modal').hidden = true; });
    $('bx-save').addEventListener('click', () => saveExternal()
      .catch((e) => toast(e.message, true)));
    $('br-cancel').addEventListener('click', () => { $('bug-reason-modal').hidden = true; });
    $('br-save').addEventListener('click', () => saveReason()
      .catch((e) => toast(e.message, true)));
    $('ba-cancel').addEventListener('click', () => { $('bug-assign-modal').hidden = true; });
    $('ba-save').addEventListener('click', () => saveAssign()
      .catch((e) => toast(e.message, true)));
    $('bm-customer-actions').addEventListener('click', (ev) => {
      const ext = ev.target.closest('[data-bug-external]');
      if (ext) { openExternal(Number(ext.dataset.bugExternal)).catch((e) => toast(e.message, true)); return; }
      const quick = ev.target.closest('[data-bug-external-quick]');
      if (quick) {
        openExternal(Number(quick.dataset.bugId), quick.dataset.bugExternalQuick)
          .catch((e) => toast(e.message, true));
        return;
      }
      const reopen = ev.target.closest('[data-bug-reopen]');
      if (reopen) { openReopen(Number(reopen.dataset.bugReopen)); return; }
      const resubmit = ev.target.closest('[data-bug-resubmit]');
      if (resubmit) {
        resubmitBug(Number(resubmit.dataset.bugResubmit))
          .catch((e) => toast(e.message, true));
        return;
      }
      const cancel = ev.target.closest('[data-bug-cancel]');
      if (cancel) { openCancelBug(Number(cancel.dataset.bugCancel)); }
    });
    // 回归看板
    document.querySelectorAll('[data-reg-view]').forEach((el) => {
      el.addEventListener('click', () => switchRegView(el.dataset.regView));
    });
    $('reg-board').addEventListener('click', (ev) => {
      const hit = ev.target.closest('[data-bug]');
      if (hit) openBug(Number(hit.dataset.bug)).catch((e) => toast(e.message, true));
    });
    $('reg-board').addEventListener('change', (ev) => {
      const pick = ev.target.closest('.reg-board-pick');
      if (!pick) return;
      const id = Number(pick.dataset.id);
      if (pick.checked) state.regBoardSelected.add(id);
      else state.regBoardSelected.delete(id);
      updateBoardBulk();
    });
    $('reg-board-clear').addEventListener('click', () => {
      state.regBoardSelected.clear();
      loadRegBoard().catch((e) => toast(e.message, true));
    });
    $('reg-board-assign').addEventListener('click', () => {
      openAssign(Array.from(state.regBoardSelected))
        .catch((e) => toast(e.message, true));
    });
    $('reg-assign-open').addEventListener('click', () => {
      openAssign([]).catch((e) => toast(e.message, true));
    });
    $('stat-query').addEventListener('click', () => {
      if (state.statsTab === 'errors') {
        state.errPage = 1;
        loadErrorBoard(true).catch((e) => toast(e.message, true));
        return;
      }
      loadStats().catch((e) => toast(e.message, true));
    });
    $('stat-project').addEventListener('change', () => {
      $('stat-version').innerHTML = versionOptions(Number($('stat-project').value) || 0);
    });
    $('acct-batch').addEventListener('click', () => batchAccounts()
      .catch((e) => toast(e.message, true)));
    $('acct-create').addEventListener('click', () => createAccount()
      .catch((e) => toast(e.message, true)));
    if ($('cust-create')) {
      $('cust-create').addEventListener('click', () => createCustomer()
        .catch((e) => toast(e.message, true)));
      $('cust-rows').addEventListener('click', (ev) => {
        const hit = ev.target.closest('[data-cust-toggle]');
        if (!hit) return;
        api('/api/test/bug-customers/' + hit.dataset.custToggle, {
          method: 'PUT', body: JSON.stringify({ active: hit.dataset.next === '1' }),
        }).then(() => loadCustomers()).catch((e) => toast(e.message, true));
      });
    }
    $('acct-rows').addEventListener('click', (ev) => {
      const reset = ev.target.closest('[data-acct-reset]');
      if (reset) { resetAccount(Number(reset.dataset.acctReset)).catch((e) => toast(e.message, true)); return; }
      const toggle = ev.target.closest('[data-acct-active]');
      if (toggle) {
        setAccountActive(Number(toggle.dataset.acctActive),
                         toggle.dataset.next === '1').catch((e) => toast(e.message, true));
      }
    });
    $('acct-rows').addEventListener('change', (ev) => {
      const sel = ev.target.closest('[data-acct-role]');
      if (sel) setAccountRole(Number(sel.dataset.acctRole), sel.value)
        .catch((e) => toast(e.message, true));
    });
  }

  async function init() {
    $('nav-monitor').href = TOKEN ? ('/?token=' + encodeURIComponent(TOKEN)) : '/';
    bindTabs();
    bindNewTabs();
    bindErrorBoard();
    bindReports();
    bindHome();
    bindCaseEvents();
    bindScopeTree();
    bindVersionEvents();
    bindAssignEvents();
    bindResultEvents();
    bindPersonEvents();
    bindStationEvents();
    try {
      await loadMe();
      await loadBootstrap();
      const perms = state.permissions || { view_board: true, manage_cases: true };
      const jobs = [loadResults()];
      if (perms.view_board) jobs.push(loadHome());
      if (perms.manage_cases) jobs.push(loadCases());
      await Promise.all(jobs);
      await loadBugCustomersAndBatches();
      fillBugScope();
    } catch (err) {
      toast('加载失败：' + err.message, true);
      $('pill-text').textContent = '未连接';
      $('pill-live').className = 'pill bad';
    }
    // 支持从监控台带 #cases / #results / #stats-errors?… 直接落到对应 Tab
    const route = parseHash(location.hash);
    if (route.tab === 'stats') {
      state.statsTab = route.sub || 'summary';
      if (route.qs) applyErrQuery(route.qs);
    }
    if (route.tab && route.tab !== 'home') {
      showTab(route.tab, true);
      if (route.tab === 'bugs') loadBugs().catch((e) => toast(e.message, true));
      if (route.tab === 'regressions') {
        (state.regView === 'board' ? loadRegBoard() : loadRegressions())
          .catch((e) => toast(e.message, true));
      }
    }
    setInterval(() => { loadBootstrap().catch(() => {}); }, 30000);
    loadStorage();
    setInterval(loadStorage, 60000);
    setInterval(() => {
      if ($('sheet-home').classList.contains('active')) {
        loadHome().catch(() => {});
      }
    }, 5000);
    setInterval(tickHomeTimers, 1000);
    setInterval(() => {
      if ($('sheet-stations').classList.contains('active')) {
        loadConnections().catch(() => {});
      }
    }, 10000);
  }

  init();
})();
