(function () {
  "use strict";

  var $ = function (id) { return document.getElementById(id); };
  var STATUS = { unused: "未使用", used: "已使用", expired: "已过期", revoked: "已吊销" };

  function csrfToken() {
    var m = document.cookie.match(/(?:^|;\s*)perfbox_csrf=([^;]+)/);
    return m ? decodeURIComponent(m[1]) : "";
  }

  function api(method, url, body) {
    var headers = {};
    var opts = { method: method, credentials: "same-origin", cache: "no-store" };
    if (body !== undefined) {
      headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(body);
    }
    if (method !== "GET" && method !== "HEAD") {
      var csrf = csrfToken();
      if (csrf) headers["X-CSRF-Token"] = csrf;
    }
    opts.headers = headers;
    return fetch(url, opts).then(function (resp) {
      return resp.json().catch(function () { return {}; }).then(function (data) {
        if (resp.status === 401) {
          location.replace("/login.html?next=" + encodeURIComponent("/pair.html"));
          throw new Error("请先登录");
        }
        if (!resp.ok) {
          var err = new Error(data.message || data.error || ("HTTP " + resp.status));
          err.code = data.error;
          throw err;
        }
        return data;
      });
    });
  }

  function el(tag, cls, text) {
    var node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined && text !== null) node.textContent = text;
    return node;
  }

  function pad(v) { return (v < 10 ? "0" : "") + v; }

  function when(sec) {
    sec = Number(sec) || 0;
    if (sec <= 0) return "—";
    var d = new Date(sec * 1000);
    return d.getFullYear() + "-" + pad(d.getMonth() + 1) + "-" + pad(d.getDate()) +
      " " + pad(d.getHours()) + ":" + pad(d.getMinutes());
  }

  function left(sec) {
    sec = Number(sec) || 0;
    if (sec <= 0) return "—";
    var days = Math.floor(sec / 86400);
    if (days >= 1) return days + " 天";
    var hours = Math.floor(sec / 3600);
    if (hours >= 1) return hours + " 小时";
    return Math.max(1, Math.floor(sec / 60)) + " 分钟";
  }

  function tag(cls, text) { return el("span", "tag " + cls, text); }

  function setMsg(text, cls) {
    var node = $("list-msg");
    node.textContent = text || "";
    node.className = "msg" + (cls ? " " + cls : "");
  }

  function loadStations() {
    return api("GET", "/api/test/stations").then(function (data) {
      var select = $("station");
      select.innerHTML = "";
      var list = data.stations || [];
      if (!list.length) {
        select.appendChild(el("option", "", "（先在「工位配置」里新建工位）"));
        select.disabled = true;
        $("generate").disabled = true;
        return;
      }
      list.forEach(function (s) {
        var opt = el("option", "", s.name + (s.device ? "（" + s.device + "）" : ""));
        opt.value = String(s.id);
        select.appendChild(opt);
      });
    });
  }

  function loadCodes() {
    return api("GET", "/api/test/pair/codes").then(function (data) {
      var body = $("codes-body");
      body.innerHTML = "";
      var rows = data.codes || [];
      if (!rows.length) {
        var tr = el("tr");
        var td = el("td", "empty", "还没有配对码，先在上方生成一个");
        td.colSpan = 7;
        tr.appendChild(td);
        body.appendChild(tr);
        return;
      }
      rows.forEach(function (row) {
        var tr = el("tr");
        tr.appendChild(el("td", "mono", row.code));
        tr.appendChild(el("td", "", row.station_name || ("#" + row.station_id)));
        tr.appendChild(el("td", "", row.purpose_label || row.purpose));
        var tdState = el("td");
        tdState.appendChild(tag(row.status, STATUS[row.status] || row.status));
        tr.appendChild(tdState);
        tr.appendChild(el("td", "", row.status === "unused" ? left(row.remaining_seconds) : "—"));
        tr.appendChild(el("td", "", when(row.created_at)));
        var ops = el("td");
        var wrap = el("div", "ops");
        var regen = el("button", "btn small", "重新生成");
        regen.addEventListener("click", function () { regenerate(row.id); });
        wrap.appendChild(regen);
        if (row.status === "unused") {
          var revoke = el("button", "btn small", "吊销");
          revoke.addEventListener("click", function () { revokeCode(row.id); });
          wrap.appendChild(revoke);
        }
        ops.appendChild(wrap);
        tr.appendChild(ops);
        body.appendChild(tr);
      });
    });
  }

  function loadDevices() {
    return api("GET", "/api/test/pair/devices").then(function (data) {
      var body = $("devices-body");
      body.innerHTML = "";
      var rows = data.devices || [];
      if (!rows.length) {
        var tr = el("tr");
        var td = el("td", "empty", "还没有设备完成配对");
        td.colSpan = 7;
        tr.appendChild(td);
        body.appendChild(tr);
        return;
      }
      rows.forEach(function (row) {
        var tr = el("tr");
        var name = el("td");
        name.appendChild(el("div", "", row.name || "未命名设备"));
        name.appendChild(el("div", "mono", row.device_key || ""));
        tr.appendChild(name);
        tr.appendChild(el("td", "", row.station_name || ("#" + row.station_id)));
        tr.appendChild(el("td", "", row.purpose_label || row.purpose));
        var state = el("td");
        if (row.revoked_at > 0) {
          state.appendChild(tag("revoked", "已吊销"));
        } else {
          state.appendChild(tag(row.online ? "online" : "offline",
            row.online ? "在线" : "离线"));
        }
        tr.appendChild(state);
        tr.appendChild(el("td", "", when(row.last_seen_at)));
        tr.appendChild(el("td", "mono", row.pair_code || "—"));
        var ops = el("td");
        if (row.revoked_at <= 0) {
          var revoke = el("button", "btn small", "吊销");
          revoke.addEventListener("click", function () { revokeDevice(row.id); });
          ops.appendChild(revoke);
        }
        tr.appendChild(ops);
        body.appendChild(tr);
      });
    });
  }

  function generate() {
    var station = Number($("station").value || 0);
    if (!station) { setMsg("请先选择工位", "bad"); return; }
    var button = $("generate");
    button.disabled = true;
    setMsg("生成中…");
    api("POST", "/api/test/pair/codes", {
      station_id: station,
      purpose: $("purpose").value,
      note: $("note").value.trim(),
    }).then(function (data) {
      var code = data.code || {};
      $("fresh").hidden = false;
      $("fresh-code").textContent = code.code || "----";
      $("fresh-expire").textContent = "有效期至 " + when(code.expires_at) +
        "（" + left(code.remaining_seconds) + "）";
      setMsg("已生成配对码", "ok");
      $("note").value = "";
      loadCodes();
    }).catch(function (err) {
      setMsg("生成失败：" + err.message, "bad");
    }).then(function () { button.disabled = false; });
  }

  function regenerate(id) {
    if (!confirm("重新生成会让旧配对码立即失效（已配对的设备不受影响），继续？")) return;
    api("POST", "/api/test/pair/codes/" + id + "/regenerate", {}).then(function (data) {
      $("fresh").hidden = false;
      $("fresh-code").textContent = (data.code || {}).code || "----";
      $("fresh-expire").textContent = "有效期至 " + when((data.code || {}).expires_at) +
        "（" + left((data.code || {}).remaining_seconds) + "）";
      setMsg("已重新生成", "ok");
      loadCodes();
    }).catch(function (err) { setMsg("重新生成失败：" + err.message, "bad"); });
  }

  function revokeCode(id) {
    if (!confirm("吊销后这个配对码立即失效，确定？")) return;
    api("POST", "/api/test/pair/codes/" + id + "/revoke", {}).then(function () {
      setMsg("配对码已吊销", "ok");
      loadCodes();
    }).catch(function (err) { setMsg("吊销失败：" + err.message, "bad"); });
  }

  function revokeDevice(id) {
    if (!confirm("吊销后该设备立即断开并失效，需要重新配对才能使用，确定？")) return;
    api("POST", "/api/test/pair/devices/" + id + "/revoke", {}).then(function () {
      setMsg("设备已吊销", "ok");
      loadDevices();
    }).catch(function (err) { setMsg("吊销失败：" + err.message, "bad"); });
  }

  function switchView(view) {
    $("tab-codes").classList.toggle("active", view === "codes");
    $("tab-devices").classList.toggle("active", view === "devices");
    $("codes-view").hidden = view !== "codes";
    $("devices-view").hidden = view !== "devices";
    if (view === "devices") loadDevices(); else loadCodes();
  }

  $("generate").addEventListener("click", generate);
  $("tab-codes").addEventListener("click", function () { switchView("codes"); });
  $("tab-devices").addEventListener("click", function () { switchView("devices"); });

  api("GET", "/api/auth/me")
    .then(function (me) {
      var role = me.role || (me.person && me.person.role) || "tester";
      if (role !== "admin") {
        setMsg("只有管理员可以生成或吊销配对码，当前账号仅可查看。", "bad");
        $("generate").disabled = true;
      }
      return loadStations();
    })
    .then(loadCodes)
    .catch(function (err) { setMsg(err.message, "bad"); });
})();
