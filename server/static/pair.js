(function () {
  "use strict";

  var $ = function (id) { return document.getElementById(id); };
  var ACCT_STATUS = { active: "正常", revoked: "已吊销" };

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

  function tag(cls, text) { return el("span", "tag " + cls, text); }

  function setMsg(text, cls) {
    var node = $("list-msg");
    node.textContent = text || "";
    node.className = "msg" + (cls ? " " + cls : "");
  }

  function setAcctMsg(text, cls) {
    var node = $("acct-msg");
    node.textContent = text || "";
    node.className = "msg" + (cls ? " " + cls : "");
  }

  function loadStationPicker() {
    return api("GET", "/api/test/stations").then(function (data) {
      var select = $("acct-station");
      select.innerHTML = "";
      var auto = el("option", "", "（留空 = 自动新建同名工位）");
      auto.value = "0";
      select.appendChild(auto);
      (data.stations || []).forEach(function (s) {
        var opt = el("option", "", s.name + (s.device ? "（" + s.device + "）" : ""));
        opt.value = String(s.id);
        select.appendChild(opt);
      });
    });
  }

  function loadPersonPicker() {
    return api("GET", "/api/test/persons").then(function (data) {
      var select = $("acct-person");
      select.innerHTML = "";
      var none = el("option", "", "（不指定）");
      none.value = "0";
      select.appendChild(none);
      (data.persons || []).forEach(function (p) {
        if (!p.active) return;
        var opt = el("option", "", p.name + (p.code ? "（" + p.code + "）" : ""));
        opt.value = String(p.id);
        select.appendChild(opt);
      });
    });
  }

  function deviceChips(devices) {
    var wrap = el("div", "ops");
    (devices || []).forEach(function (dev) {
      var cls = "tag ";
      var text = (dev.purpose_label || dev.purpose) + "·";
      if (dev.revoked_at > 0) { cls += "revoked"; text += "已吊销"; }
      else if (dev.online) { cls += "online"; text += "在线"; }
      else { cls += "offline"; text += "离线"; }
      var span = el("span", cls, text);
      span.style.marginRight = "6px";
      wrap.appendChild(span);
    });
    if (!devices || !devices.length) {
      wrap.appendChild(el("span", "mono", "—"));
    }
    return wrap;
  }

  function loadAccounts() {
    return api("GET", "/api/test/device/accounts").then(function (data) {
      var body = $("accounts-body");
      body.innerHTML = "";
      var rows = data.accounts || [];
      if (!rows.length) {
        var tr = el("tr");
        var td = el("td", "empty", "还没有工位账号，先在上方建一个");
        td.colSpan = 7;
        tr.appendChild(td);
        body.appendChild(tr);
        return;
      }
      rows.forEach(function (row) {
        var tr = el("tr");
        tr.appendChild(el("td", "mono", row.username));
        tr.appendChild(el("td", "", row.station_name || ("#" + row.station_id)));
        tr.appendChild(el("td", "", row.default_person_name ||
          (row.default_person_id ? "#" + row.default_person_id : "—")));
        var tdState = el("td");
        tdState.appendChild(tag(row.status === "active" ? "active" : "revoked",
          ACCT_STATUS[row.status] || row.status));
        tr.appendChild(tdState);
        tr.appendChild(el("td", "", when(row.last_login_at)));
        var tdDev = el("td");
        tdDev.appendChild(deviceChips(row.devices));
        tr.appendChild(tdDev);
        var ops = el("td");
        var wrap = el("div", "ops");
        var pwd = el("button", "btn small", row.status === "active" ? "重置密码" : "改密恢复");
        pwd.addEventListener("click", function () { resetAccountPassword(row.id); });
        wrap.appendChild(pwd);
        if (row.status === "active") {
          var revoke = el("button", "btn small", "吊销");
          revoke.addEventListener("click", function () { revokeAccount(row.id); });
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
        var td = el("td", "empty", "还没有设备登录过");
        td.colSpan = 6;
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

  function createAccount() {
    var username = $("acct-user").value.trim();
    var password = $("acct-pass").value;
    var station = Number($("acct-station").value || 0);
    var person = Number($("acct-person").value || 0);
    if (!username) { setAcctMsg("请填写账号", "bad"); return; }
    if (!password || password.length < 8) { setAcctMsg("密码至少 8 位", "bad"); return; }
    var button = $("acct-create");
    button.disabled = true;
    setAcctMsg("创建中…");
    api("POST", "/api/test/device/accounts", {
      username: username,
      password: password,
      station_id: station || 0,
      person_id: person || 0,
      note: $("acct-note").value.trim(),
    }).then(function () {
      setAcctMsg("工位账号已创建，把账号密码发给工位操作人即可", "ok");
      $("acct-user").value = "";
      $("acct-pass").value = "";
      $("acct-note").value = "";
      loadAccounts();
    }).catch(function (err) {
      setAcctMsg("创建失败：" + err.message, "bad");
    }).then(function () { button.disabled = false; });
  }

  function resetAccountPassword(id) {
    var password = prompt("输入新的工位账号密码（至少 8 位）：");
    if (password === null) return;
    if (!password || password.length < 8) { setAcctMsg("密码至少 8 位", "bad"); return; }
    api("POST", "/api/test/device/accounts/" + id + "/password", { password: password })
      .then(function () {
        setAcctMsg("密码已重置，已签发的 token 全部失效，设备需要重新登录", "ok");
        loadAccounts();
      }).catch(function (err) { setAcctMsg("重置失败：" + err.message, "bad"); });
  }

  function revokeAccount(id) {
    if (!confirm("吊销后该账号下所有设备立即断开并失效，只能通过「改密恢复」重新启用，确定？")) return;
    api("POST", "/api/test/device/accounts/" + id + "/revoke", {}).then(function () {
      setAcctMsg("工位账号已吊销", "ok");
      loadAccounts();
    }).catch(function (err) { setAcctMsg("吊销失败：" + err.message, "bad"); });
  }

  function revokeDevice(id) {
    if (!confirm("吊销后该设备立即断开并失效，需要重新登录工位账号才能使用，确定？")) return;
    api("POST", "/api/test/pair/devices/" + id + "/revoke", {}).then(function () {
      setMsg("设备已吊销", "ok");
      loadDevices();
    }).catch(function (err) { setMsg("吊销失败：" + err.message, "bad"); });
  }

  function switchView(view) {
    $("tab-accounts").classList.toggle("active", view === "accounts");
    $("tab-devices").classList.toggle("active", view === "devices");
    $("accounts-view").hidden = view !== "accounts";
    $("devices-view").hidden = view !== "devices";
    if (view === "devices") loadDevices(); else loadAccounts();
  }

  $("acct-create").addEventListener("click", createAccount);
  $("tab-accounts").addEventListener("click", function () { switchView("accounts"); });
  $("tab-devices").addEventListener("click", function () { switchView("devices"); });

  api("GET", "/api/auth/me")
    .then(function (me) {
      var role = me.role || (me.person && me.person.role) || "tester";
      if (role !== "admin") {
        setMsg("只有管理员可以管理工位账号，当前账号仅可查看。", "bad");
        $("acct-create").disabled = true;
      }
      return loadStationPicker();
    })
    .then(loadPersonPicker)
    .then(loadAccounts)
    .catch(function (err) { setMsg(err.message, "bad"); });
})();
