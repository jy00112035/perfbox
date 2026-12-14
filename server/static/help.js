/* 帮助中心：读 /help/index.json 渲染卡片，新增指导书只加 HTML + 一条 JSON。
   鉴权沿用管理页的做法：先问 /api/auth/me，401 就跳登录页并带回跳地址。 */
(function () {
  "use strict";

  var list = document.getElementById("guide-list");
  if (!list) return;

  var SAFE_FILE = /^[A-Za-z0-9][A-Za-z0-9._-]*\.html$/;

  function empty(text, bad) {
    list.textContent = "";
    var p = document.createElement("p");
    p.className = bad ? "empty bad" : "empty";
    p.textContent = text;
    list.appendChild(p);
  }

  function render(guides) {
    list.textContent = "";
    var shown = 0;
    guides.forEach(function (g) {
      if (!g || typeof g !== "object") return;
      var file = String(g.file || "");
      if (!SAFE_FILE.test(file)) return;
      var card = document.createElement("a");
      card.className = "guide-card";
      card.href = "/help/" + file;

      var title = document.createElement("h3");
      title.textContent = String(g.title || file);
      var summary = document.createElement("p");
      summary.textContent = String(g.summary || "");
      var foot = document.createElement("div");
      foot.className = "foot";
      var updated = document.createElement("span");
      updated.textContent = g.updated ? "更新于 " + String(g.updated) : "";
      var go = document.createElement("span");
      go.className = "go";
      go.textContent = "查看指导书 →";
      foot.appendChild(updated);
      foot.appendChild(go);

      card.appendChild(title);
      if (summary.textContent) card.appendChild(summary);
      card.appendChild(foot);
      list.appendChild(card);
      shown += 1;
    });
    if (!shown) empty("指导书还在整理中，发布后会出现在这里。");
  }

  function load() {
    fetch("/help/index.json", { cache: "no-store" })
      .then(function (resp) {
        if (!resp.ok) throw new Error("HTTP " + resp.status);
        return resp.json();
      })
      .then(function (data) {
        var guides = Array.isArray(data) ? data : ((data && data.guides) || []);
        render(guides);
      })
      .catch(function (err) {
        empty("指导书清单加载失败：" + (err && err.message ? err.message : err), true);
      });
  }

  fetch("/api/auth/me", { credentials: "same-origin", cache: "no-store" })
    .then(function (resp) {
      if (resp.status === 401) {
        location.replace("/login.html?next=" + encodeURIComponent("/help.html"));
        return null;
      }
      load();
    })
    .catch(function () { load(); });
})();
