(function () {
  "use strict";

  const SESSION_KEY = "perfbox_session";
  const params = new URLSearchParams(location.search);
  const NEXT = safeNext(params.get("next"));
  const $ = (id) => document.getElementById(id);

  function safeNext(raw) {
    // Only allow same-origin management pages, never an absolute URL.
    if (!raw) return "/test.html";
    try {
      const u = new URL(raw, location.origin);
      if (u.origin !== location.origin) return "/test.html";
      if (u.pathname.indexOf("/test.html") !== 0) return "/test.html";
      return u.pathname + u.search + u.hash;
    } catch (e) {
      return "/test.html";
    }
  }

  function show(panel) {
    $("login-panel").hidden = panel !== "login";
    $("change-panel").hidden = panel !== "change";
  }

  function message(id, text, ok) {
    const el = $(id);
    el.textContent = text || "";
    el.classList.toggle("ok", !!ok);
  }

  async function post(url, body, token) {
    const headers = { "Content-Type": "application/json" };
    if (token) headers.Authorization = "Bearer " + token;
    const resp = await fetch(url, { method: "POST", headers: headers,
                                    body: JSON.stringify(body || {}) });
    let data = {};
    try { data = await resp.json(); } catch (e) { data = {}; }
    if (!resp.ok) {
      const err = new Error(data.message || data.error || ("HTTP " + resp.status));
      err.code = data.error;
      err.status = resp.status;
      throw err;
    }
    return data;
  }

  function storeSession(data) {
    const payload = {
      token: data.token || "",
      person: data.person || null,
      role: data.role || (data.person && data.person.role) || "tester",
      must_change_password: !!data.must_change_password,
      expires_at: data.expires_at || 0,
      permissions: data.permissions || null,
    };
    sessionStorage.setItem(SESSION_KEY, JSON.stringify(payload));
    return payload;
  }

  function readSession() {
    try { return JSON.parse(sessionStorage.getItem(SESSION_KEY) || "null"); }
    catch (e) { return null; }
  }

  let pendingLogin = null; // kept to change the initial password right away

  $("login-form").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const button = $("login-submit");
    message("login-msg", "");
    button.disabled = true;
    try {
      const data = await post("/api/auth/login", {
        username: $("login-username").value.trim(),
        password: $("login-password").value,
        client: "web",
      });
      const session = storeSession(data);
      if (data.must_change_password) {
        pendingLogin = { oldPassword: $("login-password").value, session: session };
        show("change");
        $("change-new").focus();
        return;
      }
      location.replace(NEXT);
    } catch (err) {
      message("login-msg", err.message || "登录失败");
    } finally {
      button.disabled = false;
    }
  });

  $("change-form").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const button = $("change-submit");
    const next = $("change-new").value;
    const confirm = $("change-confirm").value;
    message("change-msg", "");
    if (next.length < 8) {
      message("change-msg", "密码至少 8 位");
      return;
    }
    if (next !== confirm) {
      message("change-msg", "两次输入的新密码不一致");
      return;
    }
    const current = readSession();
    if (!current || !current.token) {
      show("login");
      message("login-msg", "登录状态已失效，请重新登录");
      return;
    }
    button.disabled = true;
    try {
      const data = await post("/api/auth/password", {
        old_password: (pendingLogin && pendingLogin.oldPassword) || "",
        new_password: next,
      }, current.token);
      storeSession(data);
      message("change-msg", "密码已更新，正在进入…", true);
      location.replace(NEXT);
    } catch (err) {
      message("change-msg", err.message || "修改密码失败");
    } finally {
      button.disabled = false;
    }
  });

  // Already logged in? Skip the form. Expired tokens fall back to the form.
  (async function boot() {
    const current = readSession();
    if (!current || !current.token) {
      $("login-username").focus();
      return;
    }
    try {
      const resp = await fetch("/api/auth/me", {
        headers: { Authorization: "Bearer " + current.token } });
      if (!resp.ok) throw new Error("expired");
      const me = await resp.json();
      if (me.must_change_password) {
        show("change");
        $("change-new").focus();
        return;
      }
      location.replace(NEXT);
    } catch (e) {
      sessionStorage.removeItem(SESSION_KEY);
      $("login-username").focus();
    }
  })();
})();
