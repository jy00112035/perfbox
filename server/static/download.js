(function () {
  "use strict";

  var $ = function (id) { return document.getElementById(id); };

  function bytes(n) {
    n = Number(n) || 0;
    if (n <= 0) return "—";
    var units = ["B", "KB", "MB", "GB"];
    var i = 0;
    while (n >= 1024 && i < units.length - 1) { n /= 1024; i += 1; }
    return (i === 0 ? n : n.toFixed(1)) + " " + units[i];
  }

  function when(sec) {
    sec = Number(sec) || 0;
    if (sec <= 0) return "—";
    var d = new Date(sec * 1000);
    var p = function (v) { return (v < 10 ? "0" : "") + v; };
    return d.getFullYear() + "-" + p(d.getMonth() + 1) + "-" + p(d.getDate()) +
      " " + p(d.getHours()) + ":" + p(d.getMinutes());
  }

  function el(tag, cls, text) {
    var node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined && text !== null) node.textContent = text;
    return node;
  }

  function card(item) {
    var article = el("article", "card");
    article.appendChild(el("span", "kind",
      item.kind === "collector" ? "Windows 采集端" :
        (item.kind === "executor" ? "Android 执行端" : "Android 录制端")));
    article.appendChild(el("h2", "", item.label || item.kind));

    if (item.notes) article.appendChild(el("p", "notes", item.notes));

    var meta = el("div", "meta");
    var rows = [
      ["版本", item.available ? (item.version || "—") : "未发布"],
      ["大小", item.available ? bytes(item.size) : "—"],
      ["更新时间", item.available ? when(item.updated_at) : "—"],
    ];
    rows.forEach(function (row) {
      var line = el("div");
      line.appendChild(el("span", "", row[0]));
      line.appendChild(el("span", "", row[1]));
      meta.appendChild(line);
    });
    article.appendChild(meta);

    var a = el("a", "btn", item.available ? "下载" : "暂未发布");
    if (item.available) {
      a.href = item.url;
      a.setAttribute("download", "");
    } else {
      a.className = "btn disabled";
    }
    article.appendChild(a);

    var state = el("div", "state");
    if (item.kind === "collector" && item.available) {
      state.textContent = "包内已写入当前服务端地址；首次启动用工位账号登录即可。";
      state.className = "state ok";
    } else if (!item.available) {
      state.textContent = item.policy === "degraded"
        ? "安装包校验失败（大小或清单不一致），请联系管理员重新发布。"
        : "管理员还没有发布该安装包。";
      state.className = "state warn";
    }
    article.appendChild(state);
    return article;
  }

  function render(data) {
    var server = $("server-origin");
    if (server) server.textContent = data.server || location.origin;
    var wrap = $("cards");
    wrap.innerHTML = "";
    (data.packages || []).forEach(function (item) {
      wrap.appendChild(card(item));
    });
    if (!(data.packages || []).length) {
      wrap.appendChild(el("article", "card", "暂时没有可下载的安装包"));
    }
  }

  fetch("/api/public/packages", { credentials: "omit", cache: "no-store" })
    .then(function (resp) {
      if (!resp.ok) throw new Error("HTTP " + resp.status);
      return resp.json();
    })
    .then(render)
    .catch(function (err) {
      var wrap = $("cards");
      wrap.innerHTML = "";
      var article = el("article", "card");
      article.appendChild(el("h2", "", "读取安装包失败"));
      article.appendChild(el("div", "state warn", err.message || String(err)));
      wrap.appendChild(article);
    });
})();
