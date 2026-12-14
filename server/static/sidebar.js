/* 独立页面（工位账号 / 下载中心）共用的左侧导航。
   test.html 的侧边栏由 test.js 驱动 Tab 切换；这两个页面是独立页面，
   这里只渲染同一份导航、标记当前页、按权限隐藏入口并显示登录人。 */
(function () {
  "use strict";

  var mount = document.getElementById("side-nav");
  if (!mount) return;

  var ROLE_TEXT = { admin: "管理员", lead: "测试负责人", tester: "测试员" };

  mount.innerHTML = [
    '<div class="brand">',
    '  <span class="dot-mark"></span>',
    '  <div>',
    '    <h1>PerfBox</h1>',
    '    <p>安卓性能采集 · 测试任务 · 工位与监控</p>',
    '  </div>',
    '</div>',
    '<nav class="side-nav" aria-label="主导航">',
    '  <a class="tab side-link" href="/test.html" data-perm="view_board">',
    '    <span class="side-ico">⌂</span><span>首页</span>',
    '  </a>',
    '  <span class="nav-divider"></span>',
    '  <details class="nav-group" id="nav-task-group">',
    '    <summary class="nav-group-toggle">',
    '      <span class="side-ico">▣</span><span>测试任务管理</span>',
    '      <span class="nav-caret">▶</span>',
    '    </summary>',
    '    <div class="nav-sub">',
    '      <a class="tab side-link" href="/test.html#cases" data-perm="manage_cases">测试用例管理</a>',
    '      <a class="tab side-link" href="/test.html#assign" data-perm="assign_tasks">测试任务分配</a>',
    '      <a class="tab side-link" href="/test.html#results">测试结果</a>',
    '    </div>',
    '  </details>',
    '  <a class="tab side-link" href="/test.html#bugs">',
    '    <span class="side-ico">⚠</span><span>缺陷管理</span>',
    '  </a>',
    '  <a class="tab side-link" href="/test.html#regressions">',
    '    <span class="side-ico">↺</span><span>回归任务</span>',
    '  </a>',
    '  <a class="tab side-link" href="/test.html#stats" data-perm="view_board">',
    '    <span class="side-ico">∑</span><span>统计报表</span>',
    '  </a>',
    '  <span class="nav-divider"></span>',
    '  <a class="tab side-link" href="/test.html#stations" data-perm="manage_stations">',
    '    <span class="side-ico">▦</span><span>工位配置</span>',
    '  </a>',
    '  <a class="tab side-link" href="/pair.html" data-page="/pair.html">',
    '    <span class="side-ico">⇄</span><span>工位账号</span>',
    '  </a>',
    '  <a class="tab side-link" href="/download" data-page="/download">',
    '    <span class="side-ico">⤓</span><span>下载中心</span>',
    '  </a>',
    '  <a class="tab side-link" href="/help.html" data-page="/help.html">',
    '    <span class="side-ico">?</span><span>帮助</span>',
    '  </a>',
    '  <a class="tab side-link" href="/test.html#accounts" data-perm="manage_accounts">',
    '    <span class="side-ico">☺</span><span>账号管理</span>',
    '  </a>',
    '  <a class="tab side-link" href="/">',
    '    <span class="side-ico">◎</span><span>PerfBox 监控台</span>',
    '  </a>',
    '</nav>',
    '<div class="side-status">',
    '  <div class="side-user">',
    '    <span id="side-user-name">—</span>',
    '    <button class="op-link" id="logout-btn" type="button" hidden>退出</button>',
    '  </div>',
    '</div>',
  ].join("\n");

  // 当前页高亮：/download 与 /download.html 视为同一页
  var path = location.pathname.replace(/\/+$/, "") || "/";
  mount.querySelectorAll("[data-page]").forEach(function (item) {
    var page = item.dataset.page;
    var hit = page === path || (page === "/download" && path === "/download.html");
    if (hit) item.classList.add("active");
  });

  function cookieValue(name) {
    var m = document.cookie.match(new RegExp("(?:^|;\\s*)" + name + "=([^;]+)"));
    return m ? decodeURIComponent(m[1]) : "";
  }

  function applyMe(me) {
    var perms = (me && me.permissions) || null;
    var person = (me && me.person) || {};
    var nameEl = document.getElementById("side-user-name");
    var logoutEl = document.getElementById("logout-btn");
    if (me && me.legacy) {
      nameEl.textContent = "兼容模式（共享 token）";
      logoutEl.hidden = true;
    } else if (me && (person.name || person.username)) {
      nameEl.textContent = (person.name || person.username) + " · " +
        (ROLE_TEXT[me.role] || me.role || "");
      logoutEl.hidden = false;
    } else {
      nameEl.textContent = "未登录";
      logoutEl.hidden = true;
    }
    // 与 test.html 一致：旧共享 token 不做限制，其余按 permissions 隐藏入口
    mount.querySelectorAll("[data-perm]").forEach(function (item) {
      item.hidden = !(me && (me.legacy || (perms && perms[item.dataset.perm])));
    });
  }

  async function logout() {
    var headers = { "Content-Type": "application/json" };
    var csrf = cookieValue("perfbox_csrf");
    if (csrf) headers["X-CSRF-Token"] = csrf;
    try {
      await fetch("/api/auth/logout", { method: "POST", headers: headers,
                                        credentials: "same-origin" });
    } catch (err) { /* 本地已退出即可 */ }
    location.replace("/login.html?next=" + encodeURIComponent(location.pathname));
  }

  document.getElementById("logout-btn")
    .addEventListener("click", function () { logout(); });

  fetch("/api/auth/me", { credentials: "same-origin", cache: "no-store" })
    .then(function (resp) { return resp.ok ? resp.json() : null; })
    .catch(function () { return null; })
    .then(applyMe);
})();
