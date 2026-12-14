/* 全站唯一导航源。
   五个页面（监控台 / 测试平台 / 工位账号 / 下载中心 / 帮助）都只留一个空的
   [data-sidebar-nav] 容器，入口、分组、权限和高亮全部由这里的 NAV 渲染。 */
(function () {
  "use strict";

  var NAV = [
    {"key": "home", "label": "首页", "href": "/test.html", "icon": "⌂",
     "perm": "view_board", "tab": "home"},
    {"key": "tasks", "label": "测试任务管理", "icon": "▣", "group": [
      {"key": "cases", "label": "测试用例管理", "href": "/test.html#cases",
       "perm": "manage_cases", "tab": "cases"},
      {"key": "assign", "label": "测试任务分配", "href": "/test.html#assign",
       "perm": "assign_tasks", "tab": "assign"},
      {"key": "results", "label": "测试结果", "href": "/test.html#results",
       "tab": "results"}
    ]},
    {"key": "bugs", "label": "缺陷管理", "href": "/test.html#bugs", "icon": "⚠",
     "tab": "bugs"},
    {"key": "regressions", "label": "回归任务", "href": "/test.html#regressions",
     "icon": "↺", "tab": "regressions"},
    {"key": "stats", "label": "统计报表", "href": "/test.html#stats", "icon": "∑",
     "perm": "view_board", "tab": "stats"},
    {"key": "reports", "label": "测试报告", "href": "/test.html#reports",
     "icon": "▤", "tab": "reports"},
    {"divider": true},
    {"key": "stations", "label": "工位配置", "href": "/test.html#stations",
     "icon": "▦", "perm": "manage_stations", "tab": "stations"},
    {"key": "pair", "label": "工位账号", "href": "/pair.html", "icon": "⇄"},
    {"key": "download", "label": "下载中心", "href": "/download", "icon": "⤓"},
    {"key": "help", "label": "帮助", "href": "/help.html", "icon": "?"},
    {"key": "accounts", "label": "账号管理", "href": "/test.html#accounts",
     "icon": "☺", "perm": "manage_accounts", "tab": "accounts"},
    {"key": "storage", "label": "存储与保留", "href": "/test.html#storage",
     "icon": "▤", "perm": "view_board", "roles": ["admin", "lead"],
     "tab": "storage"},
    {"key": "monitor", "label": "PerfBox 监控台", "href": "/", "icon": "◎"}
  ];

  var mount = document.querySelector("[data-sidebar-nav]");
  if (!mount) return;

  var ROLE_TEXT = { admin: "管理员", lead: "测试负责人", tester: "测试员" };
  var PAGE_KEYS = { "/index.html": "monitor", "/pair.html": "pair",
                    "/download": "download", "/download.html": "download",
                    "/help.html": "help", "/": "monitor" };

  function attrs(item) {
    var out = ' data-nav-key="' + item.key + '"';
    if (item.tab) out += ' data-tab="' + item.tab + '"';
    out += ' data-page="' + (item.href || "") + '"';
    if (item.perm) out += ' data-perm="' + item.perm + '"';
    if (item.roles) out += ' data-roles="' + item.roles.join(",") + '"';
    return out;
  }

  function linkHtml(item, sub) {
    return '<a class="tab side-link" id="nav-' + item.key + '" href="' +
      item.href + '"' + attrs(item) + '>' +
      (sub || !item.icon ? '' : '<span class="side-ico">' + item.icon +
        '</span>') + '<span>' + item.label + '</span></a>';
  }

  function navHtml() {
    return NAV.map(function (item) {
      if (item.divider) return '<span class="nav-divider"></span>';
      if (item.group) {
        return '<details class="nav-group" id="nav-task-group" data-nav-key="' +
          item.key + '"><summary class="nav-group-toggle">' +
          '<span class="side-ico">' + (item.icon || "") + '</span><span>' +
          item.label + '</span><span class="nav-caret">▶</span></summary>' +
          '<div class="nav-sub">' +
          item.group.map(function (child) { return linkHtml(child, true); }).join("") +
          '</div></details>';
      }
      return linkHtml(item, false);
    }).join("");
  }

  mount.innerHTML = navHtml();

  function leafItems() {
    var out = [];
    NAV.forEach(function (item) {
      if (item.group) out = out.concat(item.group);
      else if (!item.divider) out.push(item);
    });
    return out;
  }

  function allowed(item, me) {
    if (!me) return !item.perm && !item.roles;
    if (me.legacy) return true;
    if (item.roles && item.roles.indexOf(me.role) < 0) return false;
    if (item.perm && !((me.permissions || {})[item.perm])) return false;
    return true;
  }

  function setActive(key) {
    mount.querySelectorAll("[data-nav-key]").forEach(function (el) {
      el.classList.toggle("active", el.dataset.navKey === key);
    });
    mount.querySelectorAll("details.nav-group").forEach(function (group) {
      var active = group.querySelector(".side-link.active");
      group.classList.toggle("has-active", !!active);
      if (active) group.open = true;
    });
  }

  function currentKey() {
    var path = location.pathname.replace(/\/+$/, "") || "/";
    if (path === "/test.html" || path === "/test") {
      return (location.hash || "").replace(/^#/, "") || "home";
    }
    return PAGE_KEYS[path] || "";
  }

  setActive(currentKey());
  window.addEventListener("hashchange", function () {
    setActive(currentKey());
  });

  window.PerfBoxNav = {
    keys: leafItems().map(function (item) { return item.key; }),
    currentKey: currentKey,
    setActive: setActive
  };

  function cookieValue(name) {
    var m = document.cookie.match(new RegExp("(?:^|;\\s*)" + name + "=([^;]+)"));
    return m ? decodeURIComponent(m[1]) : "";
  }

  var status = document.querySelector("[data-sidebar-status]");
  if (status) {
    status.innerHTML = '<div class="side-user"><span id="side-user-name">—</span>' +
      '<button class="op-link" id="logout-btn" type="button" hidden>退出</button></div>';
  }

  function applyMe(me) {
    var perms = (me && me.permissions) || null;
    var person = (me && me.person) || {};
    var nameEl = status ? document.getElementById("side-user-name") : null;
    var logoutEl = status ? document.getElementById("logout-btn") : null;
    if (nameEl) {
      if (me && me.legacy) {
        nameEl.textContent = "兼容模式（共享 token）";
      } else if (me && (person.name || person.username)) {
        nameEl.textContent = (person.name || person.username) + " · " +
          (ROLE_TEXT[me.role] || me.role || "");
      } else {
        nameEl.textContent = "未登录";
      }
    }
    if (logoutEl) {
      logoutEl.hidden = !(me && !me.legacy && (person.name || person.username));
    }
    leafItems().forEach(function (item) {
      var el = mount.querySelector('[data-nav-key="' + item.key + '"]');
      if (el) el.hidden = !allowed(item, me);
    });
    mount.querySelectorAll("details.nav-group").forEach(function (group) {
      var any = Array.prototype.some.call(
        group.querySelectorAll(".side-link"),
        function (el) { return !el.hidden; });
      group.hidden = !any;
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

  var logoutBtn = status ? document.getElementById("logout-btn") : null;
  if (logoutBtn) {
    logoutBtn.addEventListener("click", function () { logout(); });
  }

  var token = "";
  try { token = new URLSearchParams(location.search).get("token") || ""; } catch (e) {}
  fetch("/api/auth/me" + (token ? "?token=" + encodeURIComponent(token) : ""),
        { credentials: "same-origin", cache: "no-store" })
    .then(function (resp) { return resp.ok ? resp.json() : null; })
    .catch(function () { return null; })
    .then(applyMe);
})();
