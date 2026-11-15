/* PerfBox test platform UI -- vanilla JS, no third-party code.
   All API calls carry ?token= because /api/test/* is token-checked. */
(() => {
  'use strict';

  const TOKEN = new URLSearchParams(location.search).get('token') || 'perfbox';
  const $ = (id) => document.getElementById(id);
  const TYPE_TEXT = { func: '功能', perf: '性能', other: '其他', all: '全部' };
  const SEP = '\u0001';
  const state = {
    persons: [], stations: [], devices: [], cases: [], results: [],
    projects: [], versions: [], projectId: 0, versionId: 0, editingId: null,
    projectsAll: [], scopeProjectId: 0,
    versionDiff: null, importDigest: "",
    conn: null, connOpen: "",
    home: null, homeFilter: "", homeStation: null,
    assign: {
      projectId: 0, versionId: 0, nodes: new Set(), type: '',
      page: 1, pageSize: 50, total: 0, rows: [], ids: [],
      picked: new Set(), tree: [], types: [], loading: false,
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

  async function api(path, options) {
    const url = path + (path.includes('?') ? '&' : '?') + 'token=' + encodeURIComponent(TOKEN);
    const resp = await fetch(url, Object.assign({ headers: { 'Content-Type': 'application/json' } },
      options || {}));
    let data = {};
    try { data = await resp.json(); } catch (err) { data = {}; }
    if (!resp.ok) throw new Error(data.message || data.error || ('HTTP ' + resp.status));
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
    pass: '通过', fail: '失败', skip: '跳过', blocked: '阻塞', running: '执行中', error: '异常',
  };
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
    state.projects = data.projects || [];
    state.versions = data.versions || [];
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

  function fillDeviceSelect() {
    const select = $('station-device');
    const keep = select.value;
    select.innerHTML = ['<option value="">选择设备</option>'].concat(state.devices.map((d) =>
      '<option value="' + esc(d.device) + '">' + esc(d.device) +
      (d.agent_online ? '（在线）' : '（离线）') + '</option>')).join('');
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
    const resp = await fetch('/api/test/cases/import?' + q.toString(),
      { method: 'POST', body: form });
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
      ? '只显示本版生效用例；基线不能直接分配。'
      : '还没有可分配版本，请先在用例页新建版本。';
    $('assign-submit').disabled = !releases.length;
    $('assign-scope-meta').textContent = releases.length ? '版本已锁定' : '无版本';
  }

  function assignFilterParams() {
    const q = new URLSearchParams();
    q.set('version_id', state.assign.versionId);
    q.set('enabled', '1');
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
        ? '当前筛选下没有用例' : '先选择版本') + '</td></tr>';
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

  async function loadAssignments() {
    const personId = $('assign-person').value;
    const q = new URLSearchParams();
    if (personId) q.set('person_id', personId);
    if (state.assign.versionId) q.set('version_id', String(state.assign.versionId));
    const data = await api('/api/test/assignments?' + q.toString());
    const rows = (data.assignments || []).map((a) =>
      '<tr><td class="num">' + a.id + '</td>' +
      '<td>' + esc(a.case_title || ('#' + a.case_id)) + '</td>' +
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
    $('assign-rows').innerHTML = rows.length ? rows.join('')
      : '<tr class="empty-row"><td colspan="9">该版本暂无分配记录</td></tr>';
    $('assign-meta').textContent = (data.assignments || []).length + ' 条';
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
      const text = '共 ' + preview.total + ' 条，其中 ' + preview.already + ' 条已分配；' +
        '本次将新增 ' + preview.will_assign + ' 条' +
        (preview.missing ? '（' + preview.missing + ' 条不在本版，已忽略）' : '') + '。确认分配？';
      if (!confirm(text)) return;
      const data = await api('/api/test/assignments', {
        method: 'POST', body: JSON.stringify(body),
      });
      toast('已分配 ' + (data.ids || []).length + ' 条' +
        ((data.skipped || []).length ? '，跳过重复 ' + data.skipped.length + ' 条' : ''));
      state.assign.picked.clear();
      await Promise.all([loadAssignAll(), loadAssignments()]);
    } catch (err) { toast(err.message, true); }
  }

  // ---- results ------------------------------------------------------------
  async function loadResults() {
    const q = new URLSearchParams();
    if ($('result-date').value) q.set('date', $('result-date').value);
    if ($('result-person').value) q.set('person_id', $('result-person').value);
    if ($('result-status').value) q.set('status', $('result-status').value);
    const kw = ($('result-q').value || '').trim();
    if (kw) q.set('q', kw);
    // 跟着顶部导航走：基线看本项目全部执行，版本只看本版。
    const version = currentVersion();
    if (version && version.kind === 'baseline') {
      if (state.projectId) q.set('project_id', state.projectId);
    } else if (version) {
      q.set('version_id', version.id);
    }
    const project = state.projects.find((p) => p.id === state.projectId);
    $('result-scope').textContent = '范围：' + (project ? project.name : '—') + ' · ' +
      (version ? (version.kind === 'baseline' ? '基线（本项目全部执行）' : version.name) : '—');
    const data = await api('/api/test/results?' + q.toString());
    state.results = data.results || [];
    const rows = state.results.map((r) => {
      let perf = '<span class="dim">无采样</span>';
      if (r.perf) {
        perf = 'FPS ' + (r.perf.fps_avg == null ? '—' : r.perf.fps_avg) +
          ' · P95 ' + (r.perf.frame_p95_ms == null ? '—' : r.perf.frame_p95_ms) + 'ms<br>' +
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
          '<div class="mono">' + fmtSize(r.uploaded_bytes) + '</div>';
      } else if (r.video_state === 'pending') {
        video = '<span class="status-tag running">待上传</span>';
      } else if (r.video_state === 'expired') {
        video = '<span class="status-tag expired">已过期</span>';
      }
      return '<tr><td class="mono">' + fmtTime(r.started_at) + '</td>' +
        '<td>' + esc(r.case.title || ('#' + r.case.id)) +
        (r.case.suite ? '<div class="mono">' + esc(r.case.suite) + '</div>' : '') +
        (r.match && r.match.field === 'note'
          ? '<div class="match-hint">备注命中：' + esc(r.match.text) + '</div>' : '') + '</td>' +
        '<td>' + esc(r.person || '—') + '</td>' +
        '<td>' + esc(r.station || '—') +
        '<div class="mono">录制手机 · ' +
        (r.recorder ? esc(r.recorder.name || '未记录') + (r.recorder.online ? '' : '（离线）')
                    : '未记录') + '</div></td>' +
        '<td><span class="status-tag ' + r.status + '">' +
        (STATUS_TEXT[r.status] || r.status) + '</span></td>' +
        '<td class="num">' + (r.duration_s == null ? '—' : r.duration_s + 's') + '</td>' +
        '<td class="num">' + attemptCell(r) + '</td>' +
        '<td class="perf-cell">' + perf + '</td>' +
        '<td>' + video + '</td></tr>';
    });
    $('result-rows').innerHTML = rows.length ? rows.join('')
      : '<tr class="empty-row"><td colspan="9">该条件下没有执行记录</td></tr>';
    $('result-meta').textContent = '共 ' + (data.total || 0) + ' 条' +
      (data.latest ? '（每人每用例只显示最新一次）' : '');
  }

  // “第 N/M 次”：同一个人复测多次才有 M>1，可点开看历史。
  function attemptCell(r) {
    const times = '1 次';
    if (!r.attempts || r.attempts <= 1) return times;
    return '第 ' + r.attempt + '/' + r.attempts + ' 次' +
      (r.is_latest ? ' <span class="status-tag pass">最新</span>' : '') +
      '<div><button class="op-link" data-history="' + r.case.id + '">看历史</button></div>';
  }

  async function openHistory(caseId) {
    const data = await api('/api/test/results/history?case_id=' + caseId + '&page_size=100');
    const info = data.case || {};
    const head = [info.case_no, info.title].filter(Boolean).join(' ');
    $('history-title').textContent = '执行历史 · ' + (head || ('#' + caseId));
    const rows = (data.results || []).map((r) => {
      const play = r.video
        ? '<button class="op-link" data-play="' + esc(r.video) + '">播放</button>'
        : '<span class="mono">—</span>';
      return '<tr><td class="num">第 ' + (r.attempt || 1) + ' 次' +
        (r.is_latest ? ' <span class="status-tag pass">最新</span>' : '') + '</td>' +
        '<td class="mono">' + fmtTime(r.started_at) + '</td>' +
        '<td>' + esc(r.person || '—') + '</td>' +
        '<td>' + esc(r.station || '—') +
        '<div class="mono">录制手机 · ' +
        (r.recorder ? esc(r.recorder.name || '未记录') + (r.recorder.online ? '' : '（离线）')
                    : '未记录') + '</div></td>' +
        '<td><span class="status-tag ' + r.status + '">' +
        (STATUS_TEXT[r.status] || r.status) + '</span></td>' +
        '<td class="num">' + (r.duration_s == null ? '—' : r.duration_s + 's') + '</td>' +
        '<td>' + play + '</td></tr>';
    });
    $('history-rows').innerHTML = rows.length ? rows.join('')
      : '<tr class="empty-row"><td colspan="7">这条用例还没有执行记录</td></tr>';
    $('history-modal').hidden = false;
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
      'App 被系统冻结，或这个版本的 App 没有上报工位身份，也会长这样——去那台机器重新打开 App 再刷新一次。',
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

  function connCell(kind, part, sid) {
    const when = kind === 'app' && part.online ? '在线' : connWhen(part);
    let lead = '';
    if (kind === 'app') {
      lead = '执行 App · ' + appPersonText(part) + ' ';
    } else if (kind === 'recorder' && (part.name || part.model || part.station_name)) {
      const where = part.station_name ? '（' + part.station_name + '）'
        : (part.station_id ? '' : '（可跨工位）');
      lead = '录制手机 · ' + (part.name || part.model) + where + ' ';
    }
    const inner = '<span class="conn-cell"><span class="conn-dot ' +
      (part.online ? 'on' : 'off') + '"></span><span class="conn-when ' +
      (part.online ? 'on' : 'off') + '">' + esc(lead + when) + '</span></span>';
    if (part.online) return '<td>' + inner + '</td>';
    return '<td><button class="conn-hint" data-conn-detail="' + sid +
      '" data-conn-kind="' + kind + '">' + inner + '</button></td>';
  }

  function renderConnLegend(rules) {
    if (!rules) return;
    const sec = rules.app_online_seconds;
    $('conn-legend').innerHTML =
      '<span class="rule"><b>判定口径：</b>执行 App —— ' + esc(sec) +
      ' 秒内有过任意接口请求算在线，超过 ' + esc(sec) + ' 秒算离线；' +
      '采集端、录制端 —— WebSocket 连接在就算在线，不看心跳时间。</span>' +
      '<span class="rule"><b>“多久前还在”：</b>在线显示「刚刚还在」，离线显示最后一次连上的时间差；' +
      '红灯那一格可以点开，会说明这意味着什么、该去那台机器做什么。</span>' +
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
          esc(CONN_ADVICE[kind] || '') + '</td></tr>');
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
    running: '执行中', error: '异常', cancelled: '已作废' };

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

  function tileHtml(row) {
    const st = row.state || 'idle';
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
      body = '<div class="tile-idle-text">采集端掉线 · ' +
        esc(row.agent.never ? '从没连上' : connWhen(row.agent)) + '</div>' + lastResultHtml(row);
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
    return '<button class="tile ' + esc(st) + '" data-station="' + row.station_id + '">' +
      '<div class="tile-head"><span class="tile-name">' + esc(row.name || '未命名工位') + '</span>' +
      '<span class="tile-state">' + esc(row.state_text || '') + '</span></div>' +
      '<div class="tile-device">' + esc(row.device || '未记录设备') + '</div>' + body +
      '<div class="tile-lamps">' +
      homeLamp('agent', row.agent, boxText, (row.device || '未记录设备') + ' · ' +
        (row.agent.never ? '从来没有连上过' : (row.agent.online ? '在线' : connWhen(row.agent)))) +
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
    $('home-ledger').innerHTML = cards.map((c) =>
      '<button class="ledger-card ' + c.key + (state.homeFilter === c.key ? ' on' : '') +
      '" data-ledger="' + c.key + '"><div class="ledger-k">' + c.label + '</div>' +
      '<div class="ledger-v">' + (c.value == null ? '—' : c.value) +
      '<small>' + c.unit + '</small></div>' +
      '<div class="ledger-sub">' + c.sub + '</div></button>').join('');

    // 正在跑 → 异常 → 空闲 → 掉线；同组按工位号，先看到活干着的机器
    const all = (data.stations || []).slice().sort((a, b) =>
      ((HOME_ORDER[a.state] == null ? 9 : HOME_ORDER[a.state]) -
       (HOME_ORDER[b.state] == null ? 9 : HOME_ORDER[b.state])) || (a.station_id - b.station_id));
    const rows = state.homeFilter === 'running'
      ? all.filter((s) => s.state === 'running' || s.state === 'recording') : all;
    $('home-grid').innerHTML = rows.length
      ? rows.map((s) => tileHtml(Object.assign({ now: data.now }, s))).join('')
      : '<div class="map-empty">没有符合条件的工位</div>';
    $('home-clear-filter').hidden = !state.homeFilter;

    const running = all.filter((s) => s.state === 'running').length;
    const bad = all.filter((s) => s.state === 'error').length;
    const down = all.filter((s) => s.state === 'offline').length;
    $('home-hint').textContent = '共 ' + all.length + ' 台工位 · 正在跑 ' + running +
      ' 台 · 状态异常 ' + bad + ' 台 · 掉线 ' + down + ' 台 · 每 5 秒自动刷新 · 更新于 ' +
      new Date(data.now * 1000).toLocaleTimeString('zh-CN', { hour12: false });

    const r = data.rules || {};
    $('home-legend').innerHTML =
      '<span class="rule"><b>方块颜色：</b>灰 = 空闲（采集端在线、没在跑）；蓝 = 正在跑；' +
      '橙 = 在录但没在采集（录制端在、采集端不在）；红 = 采集端掉线，或最近一次跑成异常。</span>' +
      '<span class="rule"><b>三盏灯：</b>采集盒子按 WebSocket 连接判断，执行 App 按 ' +
      esc(r.app_online_seconds || 60) + ' 秒内有没有接口请求判断，录制手机按 WebSocket 连接判断。' +
      '盒子显示设备名（长设备号取尾号），执行 App 显示当前测试员（未选时写「未选人员」），' +
      '录制手机显示机器名与工位；长名字会换行，不省略。</span>' +
      '<span class="rule"><b>不装数据：</b>从没连上过的写「从没连上」，旧数据缺的身份信息写「未记录」，' +
      '没有正在跑的工位不会显示假进度。</span>';
  }

  async function loadHome() {
    state.home = await api('/api/test/home');
    renderHome();
    if (state.homeStation) openStationDrawer(state.homeStation, true);
  }

  function stationById(sid) {
    return ((state.home || {}).stations || []).find((s) => s.station_id === sid) || null;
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
      '</div><div class="drawer-sec"><h3>三路连接</h3>' +
      '<div class="drawer-row"><span>设备地址</span><span>' + esc(row.device || '未记录') +
      '</span></div>' +
      linkRow('采集盒子', row.agent) +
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

  function bindHome() {
    $('home-refresh').addEventListener('click', () => {
      loadHome().catch((err) => toast(err.message, true));
    });
    $('home-clear-filter').addEventListener('click', () => {
      state.homeFilter = '';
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
      gotoResults(key === 'pass' ? 'pass' : key === 'error' ? 'error' : '');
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
    const rows = state.stations.map((s) =>
      '<tr><td class="num">' + s.id + '</td><td>' + esc(s.name) + '</td>' +
      '<td class="mono">' + esc(s.device) + '</td>' +
      '<td><span class="status-tag ' + (s.agent_online ? 'pass' : 'expired') + '">' +
      (s.agent_online ? '在线' : '离线') + '</span></td>' +
      '<td><span class="status-tag ' + (s.recorder_online ? 'pass' : 'expired') + '">' +
      (s.recorder_online ? '在线' : '离线') + '</span></td>' +
      '<td><button class="op-link danger" data-del-station="' + s.id + '">删除</button></td></tr>');
    $('station-rows').innerHTML = rows.length ? rows.join('')
      : '<tr class="empty-row"><td colspan="6">暂无工位</td></tr>';
    $('station-meta').textContent = state.stations.length + ' 个工位';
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
  function bindTabs() {
    document.querySelectorAll('.tab[data-tab]').forEach((tab) => {
      tab.addEventListener('click', () => {
        const group = tab.closest('.nav-group');
        if (group) group.open = true;
        document.querySelectorAll('.tab[data-tab]').forEach((t) => t.classList.toggle('active', t === tab));
        document.querySelectorAll('.sheet').forEach((sheet) => {
          sheet.classList.toggle('active', sheet.id === 'sheet-' + tab.dataset.tab);
        });
        const name = tab.dataset.tab;
        if (name === 'home') { loadHome().catch((err) => toast(err.message, true)); }
        if (name === 'assign') {
          fillAssignScope();
          loadAssignAll().catch((err) => toast(err.message, true));
          loadAssignments().catch((err) => toast(err.message, true));
        }
        if (name === 'results') { loadResults().catch((err) => toast(err.message, true)); }
        if (name === 'stations') {
          loadBootstrap().catch((err) => toast(err.message, true));
          loadConnections().catch((err) => toast(err.message, true));
        }
      });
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
    $('assign-submit').addEventListener('click', submitAssignments);
    $('assign-rows').addEventListener('click', async (event) => {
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
    $('result-search').addEventListener('click', () => loadResults().catch((e) => toast(e.message, true)));
    $('result-q').addEventListener('keydown', (event) => {
      if (event.key === 'Enter') loadResults().catch((e) => toast(e.message, true));
    });
    $('result-today').addEventListener('click', () => {
      const now = new Date();
      $('result-date').value = now.getFullYear() + '-' +
        String(now.getMonth() + 1).padStart(2, '0') + '-' + String(now.getDate()).padStart(2, '0');
      loadResults().catch((e) => toast(e.message, true));
    });
    $('result-rows').addEventListener('click', (event) => {
      const history = event.target.closest('[data-history]');
      if (history) {
        openHistory(parseInt(history.dataset.history, 10))
          .catch((e) => toast(e.message, true));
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
    $('history-rows').addEventListener('click', (event) => {
      const play = event.target.closest('[data-play]');
      if (!play) return;
      const src = play.dataset.play;
      $('video-player').src = src + (src.includes('?') ? '&' : '?') +
        'token=' + encodeURIComponent(TOKEN);
      $('video-title').textContent = '执行视频';
      $('video-modal').hidden = false;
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
      const del = event.target.closest('[data-del-station]');
      if (!del) return;
      if (!confirm('删除该工位？已有执行记录的工位不能删除。')) return;
      try {
        await api('/api/test/stations/' + del.dataset.delStation, { method: 'DELETE' });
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

  async function init() {
    $('nav-monitor').href = '/?token=' + encodeURIComponent(TOKEN);
    bindTabs();
    bindHome();
    bindCaseEvents();
    bindVersionEvents();
    bindAssignEvents();
    bindResultEvents();
    bindPersonEvents();
    bindStationEvents();
    try {
      await loadBootstrap();
      await Promise.all([loadHome(), loadCases(), loadResults()]);
    } catch (err) {
      toast('加载失败：' + err.message, true);
      $('pill-text').textContent = '未连接';
      $('pill-live').className = 'pill bad';
    }
    // 支持从监控台带 #cases / #results 等直接落到对应 Tab
    const initialTab = (location.hash || '').slice(1);
    if (initialTab && initialTab !== 'home') {
      const tab = document.querySelector('.tab[data-tab="' + initialTab + '"]');
      if (tab) tab.click();
    }
    setInterval(() => { loadBootstrap().catch(() => {}); }, 30000);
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
