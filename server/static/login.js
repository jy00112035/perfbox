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
      const okPage = u.pathname === "/" || u.pathname === "/index.html"
        || u.pathname.indexOf("/test.html") === 0
        || u.pathname.indexOf("/pair.html") === 0;
      if (!okPage) return "/test.html";
      return u.pathname + u.search + u.hash;
    } catch (e) {
      return "/test.html";
    }
  }

  function csrfToken() {
    const m = document.cookie.match(/(?:^|;\s*)perfbox_csrf=([^;]+)/);
    return m ? decodeURIComponent(m[1]) : "";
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

  async function post(url, body) {
    const headers = { "Content-Type": "application/json" };
    const csrf = csrfToken();
    if (csrf) headers["X-CSRF-Token"] = csrf;
    const resp = await fetch(url, { method: "POST", headers: headers,
                                    credentials: "same-origin",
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
    // The session itself lives in an HttpOnly cookie; only non-sensitive UI
    // hints are kept here so the page can paint before /api/auth/me answers.
    const payload = {
      person: data.person || null,
      role: data.role || (data.person && data.person.role) || "tester",
      must_change_password: !!data.must_change_password,
      expires_at: data.expires_at || 0,
      permissions: data.permissions || null,
    };
    sessionStorage.setItem(SESSION_KEY, JSON.stringify(payload));
    return payload;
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
    button.disabled = true;
    try {
      const data = await post("/api/auth/password", {
        old_password: (pendingLogin && pendingLogin.oldPassword) || "",
        new_password: next,
      });
      storeSession(data);
      message("change-msg", "密码已更新，正在进入…", true);
      location.replace(NEXT);
    } catch (err) {
      if (err.status === 401) {
        show("login");
        message("login-msg", "登录状态已失效，请重新登录");
      } else {
        message("change-msg", err.message || "修改密码失败");
      }
    } finally {
      button.disabled = false;
    }
  });

  // Already logged in (HttpOnly cookie)? Skip the form. A stale cookie falls
  // back to the form because /api/auth/me answers 401.
  (async function boot() {
    try {
      const resp = await fetch("/api/auth/me", { credentials: "same-origin" });
      if (!resp.ok) throw new Error("expired");
      const me = await resp.json();
      storeSession(me);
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
