(function () {
  "use strict";

  const TOKEN = new URLSearchParams(location.search).get("token") || "perfbox";
  const $ = (id) => document.getElementById(id);

  const CONFIG = {
    fps: { series: [{ key: "fps", color: "#2563eb" }], min: 0, floorMax: 65,
           refs: [{ v: 60, label: "60" }] },
    jank: { series: [{ key: "jank", color: "#d97706" }], min: 0, floorMax: 4 },
    frame: { series: [{ key: "frame_p95_ms", color: "#7c3aed" },
                      { key: "frame_max_ms", color: "#c4b5fd" }],
             min: 0, floorMax: 40, refs: [{ v: 33.3, label: "33.3ms" }] },
    cpu: { series: [{ key: "cpu_app", color: "#0d9488" },
                    { key: "cpu_total", color: "#94a3b8" }], min: 0, floorMax: 100 },
    mem: { series: [{ key: "mem_pss_mb", color: "#16a34a" },
                    { key: "mem_avail_mb", color: "#94a3b8" }], min: 0, floorMax: 100 },
    temp: { series: [{ key: "temp_c", color: "#dc2626" }], min: 0, floorMax: 60 },
    errors: { series: [{ key: "err_rate", color: "#dc2626" }], min: 0, floorMax: 5 }
  };

  const state = {
    ws: null, samples: [], events: [], errors: [], session: "", running: true,
    device: "", pkg: "", labels: {}, agentOnline: false, connected: false,
    windowSec: 300, replay: false,
    devices: [], deviceStats: {}
  };

  function getVal(sample, key) {
    let v;
    if (sample.metrics && sample.metrics[key] !== undefined) v = sample.metrics[key];
    else v = sample[key];
    if (v === null || v === undefined || v === "") return null;
    const n = Number(v);
    return Number.isFinite(n) ? n : null;
  }

  function fmtTime(ts) {
    const d = new Date(ts * 1000);
    return d.toTimeString().slice(0, 8);
  }

  function appName(pkg) {
    return (pkg && state.labels[pkg]) || "";
  }

  function renderAppLabel() {
    const name = appName(state.pkg);
    const el = $("app-label");
    if (el) {
      el.textContent = name ? "· " + name : "";
      el.title = name ? state.pkg + "（来自 APK 的 application label）" : "";
    }
    const pill = $("pill-app");
    if (pill) {
      pill.textContent = "应用 " + (name || state.pkg || "—");
      pill.title = state.pkg || "";
      pill.classList.toggle("ok", !!name);
    }
  }

  function setPkg(pkg) {
    if (!pkg) return;
    state.pkg = pkg;
    $("pkg").value = pkg;
    renderAppLabel();
  }

  function devStat(device) {
    if (!device) return null;
    if (!state.deviceStats[device]) state.deviceStats[device] = {};
    return state.deviceStats[device];
  }

  function noteSample(s) {
    const d = s.device || "";
    if (!d) return;
    const st = devStat(d);
    for (const pair of [["fps", "fps"], ["cpu", "cpu_app"], ["temp", "temp_c"]]) {
      const v = getVal(s, pair[1]);
      if (v !== null) st[pair[0]] = v;
    }
    if (s.pkg) st.pkg = s.pkg;
  }

  function num(v, digits) {
    return (v === null || v === undefined) ? "—" : Number(v).toFixed(digits);
  }

  function renderDevices() {
    const box = $("device-cards");
    if (!box) return;
    const list = state.devices || [];
    const online = list.filter((d) => d.agent_online).length;
    $("device-count").textContent = online + " / " + list.length + " 台在线";
    if (!list.length) {
      box.innerHTML = '<span class="strip-empty">等待 Agent 连接…</span>';
      return;
    }
    box.innerHTML = list.map((d) => {
      const st = state.deviceStats[d.device] || {};
      const app = (d.pkg && (state.labels[d.pkg] || d.pkg)) || "—";
      const active = d.device === state.device ? " active" : "";
      const dot = d.agent_online ? " on" : "";
      return '<button type="button" class="device-card' + active +
        '" data-device="' + escapeHtml(d.device) + '">' +
        '<div class="dc-head"><span class="dc-dot' + dot + '"></span>' +
        '<span class="dc-name">' + escapeHtml(d.device) + '</span></div>' +
        '<div class="dc-app">' + escapeHtml(app) + '</div>' +
        '<div class="dc-metrics"><span>FPS <b class="m-fps">' + num(st.fps, 1) + '</b></span>' +
        '<span>CPU <b class="m-cpu">' + num(st.cpu, 0) + '</b></span>' +
        '<span>温度 <b class="m-temp">' + num(st.temp, 1) + '</b></span></div></button>';
    }).join("");
    Array.prototype.forEach.call(box.querySelectorAll(".device-card"), (el) => {
      el.onclick = () => selectDevice(el.getAttribute("data-device"));
    });
  }

  function refreshDeviceMetrics() {
    const box = $("device-cards");
    if (!box) return;
    Array.prototype.forEach.call(box.querySelectorAll(".device-card"), (el) => {
      const st = state.deviceStats[el.getAttribute("data-device")] || {};
      const put = (sel, v, digits) => {
        const node = el.querySelector(sel);
        if (node) node.textContent = num(v, digits);
      };
      put(".m-fps", st.fps, 1);
      put(".m-cpu", st.cpu, 0);
      put(".m-temp", st.temp, 1);
    });
  }

  function selectDevice(device) {
    if (!device || device === state.device) return;
    state.device = device;
    state.samples = []; state.events = []; state.errors = []; state.replay = false;
    $("sessions").value = "";
    const d = (state.devices || []).find((x) => x.device === device);
    if (d) {
      state.session = d.session_id || "";
      state.running = !!d.running;
      if (d.pkg) setPkg(d.pkg);
    }
    renderDevices(); refreshStatus(); render();
    send({ type: "command", cmd: "select", device: device });
  }

  function cmd(obj) {
    return Object.assign({ type: "command", device: state.device }, obj);
  }

  class Chart {
    constructor(name, cfg) {
      this.el = document.querySelector('[data-chart="' + name + '"] canvas');
      this.ctx = this.el.getContext("2d");
      this.cfg = cfg;
      this.w = 0; this.h = 0;
    }
    resize() {
      const dpr = window.devicePixelRatio || 1;
      const w = this.el.clientWidth, h = this.el.clientHeight;
      if (!w || !h) return false;
      const nw = Math.round(w * dpr), nh = Math.round(h * dpr);
      if (this.el.width !== nw || this.el.height !== nh) {
        this.el.width = nw; this.el.height = nh;
      }
      this.ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      this.w = w; this.h = h;
      return true;
    }
    draw(samples, events, t0, t1) {
      if (!this.resize()) return;
      const ctx = this.ctx, w = this.w, h = this.h, cfg = this.cfg;
      const pad = { l: 42, r: 10, t: 10, b: 20 };
      const pw = w - pad.l - pad.r, ph = h - pad.t - pad.b;
      const span = Math.max(1, t1 - t0);
      ctx.clearRect(0, 0, w, h);
      ctx.fillStyle = "#ffffff";
      ctx.fillRect(0, 0, w, h);

      const vis = samples.filter((s) => s.ts >= t0 - 2 && s.ts <= t1 + 2);
      let max = cfg.floorMax || 1;
      for (const s of vis) {
        for (const se of cfg.series) {
          const v = getVal(s, se.key);
          if (v !== null && v > max) max = v;
        }
      }
      max = Math.max(cfg.floorMax || 1, max * 1.12);
      const min = cfg.min || 0;
      const yOf = (v) => pad.t + (1 - (v - min) / Math.max(1e-6, max - min)) * ph;
      const xOf = (ts) => pad.l + ((ts - t0) / span) * pw;

      ctx.font = "11px -apple-system, BlinkMacSystemFont, sans-serif";
      ctx.lineWidth = 1;
      for (let i = 0; i <= 4; i++) {
        const y = pad.t + (ph * i) / 4;
        ctx.strokeStyle = i === 4 ? "#dbe3ec" : "#eef2f7";
        ctx.beginPath(); ctx.moveTo(pad.l, y); ctx.lineTo(w - pad.r, y); ctx.stroke();
        ctx.fillStyle = "#94a3b8";
        ctx.textAlign = "right";
        const val = min + ((max - min) * (4 - i)) / 4;
        ctx.fillText(val >= 100 ? val.toFixed(0) : val.toFixed(1), pad.l - 6, y + 4);
      }
      ctx.fillStyle = "#94a3b8";
      ctx.textAlign = "left";
      ctx.fillText(fmtTime(t0), pad.l, h - 4);
      ctx.textAlign = "right";
      ctx.fillText(fmtTime(t1), w - pad.r, h - 4);

      if (cfg.refs) {
        ctx.setLineDash([4, 4]);
        ctx.strokeStyle = "#cbd5e1";
        for (const ref of cfg.refs) {
          if (ref.v > max || ref.v < min) continue;
          const y = yOf(ref.v);
          ctx.beginPath(); ctx.moveTo(pad.l, y); ctx.lineTo(w - pad.r, y); ctx.stroke();
          ctx.fillStyle = "#94a3b8";
          ctx.textAlign = "right";
          ctx.fillText(ref.label, w - pad.r - 2, y - 4);
        }
        ctx.setLineDash([]);
      }

      ctx.save();
      ctx.beginPath();
      ctx.rect(pad.l, pad.t, pw, ph);
      ctx.clip();

      ctx.setLineDash([3, 3]);
      ctx.strokeStyle = "#f0b429";
      for (const ev of events) {
        if (ev.ts < t0 || ev.ts > t1) continue;
        const x = xOf(ev.ts);
        ctx.beginPath(); ctx.moveTo(x, pad.t); ctx.lineTo(x, pad.t + ph); ctx.stroke();
        if (ev.label) {
          ctx.setLineDash([]);
          ctx.fillStyle = "#b45309";
          ctx.textAlign = "left";
          ctx.fillText(String(ev.label).slice(0, 10), x + 3, pad.t + 11);
          ctx.setLineDash([3, 3]);
        }
      }
      ctx.setLineDash([]);

      for (const se of cfg.series) {
        let started = false, lastTs = null, lastX = 0, lastY = 0;
        ctx.beginPath();
        for (const s of vis) {
          const v = getVal(s, se.key);
          if (v === null) { started = false; continue; }
          const x = xOf(s.ts), y = yOf(v);
          if (!started || (lastTs !== null && s.ts - lastTs > 3)) ctx.moveTo(x, y);
          else ctx.lineTo(x, y);
          started = true; lastTs = s.ts; lastX = x; lastY = y;
        }
        ctx.strokeStyle = se.color;
        ctx.lineWidth = 1.8;
        ctx.lineJoin = "round";
        ctx.stroke();
        if (started) {
          ctx.beginPath(); ctx.arc(lastX, lastY, 2.8, 0, Math.PI * 2);
          ctx.fillStyle = se.color; ctx.fill();
        }
      }
      ctx.restore();

      if (!vis.length) {
        ctx.fillStyle = "#94a3b8";
        ctx.textAlign = "center";
        ctx.fillText("等待数据…", pad.l + pw / 2, pad.t + ph / 2);
      }
    }
  }

  const charts = Object.keys(CONFIG).map((k) => new Chart(k, CONFIG[k]));

  // Error-rate curve: logcat errors are sparse events, so they are bucketed
  // into pseudo-samples (per-minute rate over 5 s buckets) and fed through the
  // same chart machinery as the metric curves.
  const ERR_BUCKET = 5;
  function errSamples(t0, t1) {
    const buckets = {};
    for (const e of state.errors) {
      const ts = Number(e.ts);
      if (!Number.isFinite(ts) || ts < t0 - ERR_BUCKET || ts > t1 + ERR_BUCKET) continue;
      const b = Math.floor(ts / ERR_BUCKET) * ERR_BUCKET;
      buckets[b] = (buckets[b] || 0) + (Number(e.count) || 1);
    }
    return Object.keys(buckets).map((b) => ({
      ts: Number(b),
      metrics: { err_rate: +(buckets[b] * (60 / ERR_BUCKET)).toFixed(1) }
    })).sort((a, b) => a.ts - b.ts);
  }

  function errTotal() {
    let n = 0;
    for (const e of state.errors) n += Number(e.count) || 1;
    return n;
  }

  function updateKpis() {
    const last = (key) => {
      for (let i = state.samples.length - 1; i >= 0; i--) {
        const v = getVal(state.samples[i], key);
        if (v !== null) return v;
      }
      return null;
    };
    const set = (id, v, digits) => { $(id).textContent = v === null ? "N/A" : v.toFixed(digits); };
    set("k-fps", last("fps"), 1);
    set("k-jank", last("jank"), 0);
    set("k-frame", last("frame_p95_ms"), 1);
    set("k-cpu", last("cpu_app"), 1);
    set("k-mem", last("mem_pss_mb"), 0);
    set("k-temp", last("temp_c"), 1);

    const list = $("event-list");
    if (!state.events.length) {
      list.innerHTML = '<li class="empty">暂无标记</li>';
    } else {
      list.innerHTML = state.events.slice(-20).reverse().map((ev) =>
        "<li><time>" + fmtTime(ev.ts) + "</time>" + escapeHtml(ev.label || "标记") + "</li>"
      ).join("");
    }

    $("k-err").textContent = errTotal() || "0";
    const errList = $("error-list");
    if (!state.errors.length) {
      errList.innerHTML = '<li class="empty">暂无错误</li>';
    } else {
      const groups = {};
      for (const e of state.errors) {
        const g = groups[e.fp] || (groups[e.fp] = {
          count: 0, level: e.level || "E", tag: e.tag || "",
          msg: e.msg || "", first: e.ts, last: e.ts
        });
        g.count += Number(e.count) || 1;
        if (e.ts < g.first) g.first = e.ts;
        if (e.ts > g.last) g.last = e.ts;
      }
      const top = Object.values(groups).sort((a, b) => b.count - a.count).slice(0, 12);
      errList.innerHTML = top.map((g) =>
        '<li><span class="err-badge' + (g.level === "W" ? " warn" : "") + '">' +
        escapeHtml(g.level) + '</span><span class="err-msg" title="' +
        escapeHtml(g.msg) + '">' + escapeHtml(g.msg.slice(0, 64)) +
        '</span><span class="err-count">× ' + g.count + "</span></li>"
      ).join("");
    }
    const newest = state.samples.length ? state.samples[state.samples.length - 1].ts : 0;
    $("latency").textContent = newest
      ? "最新样本 " + fmtTime(newest) + " · 共 " + state.samples.length + " 点 · " +
        (state.replay ? "历史回放" : "实时")
      : "尚未收到样本";
  }

  function escapeHtml(s) {
    return String(s).replace(/[&<>"']/g, (c) =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  }

  function drawAll() {
    const now = state.replay && state.samples.length
      ? state.samples[state.samples.length - 1].ts
      : Date.now() / 1000;
    const t1 = now + 1, t0 = t1 - state.windowSec;
    for (const c of charts) {
      const data = c.cfg === CONFIG.errors ? errSamples(t0, t1) : state.samples;
      c.draw(data, state.events, t0, t1);
    }
    updateKpis();
  }

  let pending = false;
  function render() {
    if (pending) return;
    pending = true;
    requestAnimationFrame(() => { pending = false; drawAll(); });
  }

  function setPill(id, text, cls) {
    const el = $(id);
    el.className = "pill" + (cls ? " " + cls : "") + (id === "pill-session" ? " neutral" : "");
    el.innerHTML = "<i></i>" + escapeHtml(text);
  }

  function refreshStatus() {
    setPill("pill-conn", state.connected ? "服务已连接" : "连接断开", state.connected ? "ok" : "bad");
    setPill("pill-agent", state.agentOnline ? "Agent 在线" : "Agent 离线", state.agentOnline ? "ok" : "bad");
    const count = (state.devices || []).length;
    setPill("pill-device", (state.device || "等待设备") +
            (count > 1 ? " · 共 " + count + " 台" : ""), state.device ? "ok" : "");
    setPill("pill-session", (state.replay ? "回放 " : "") + (state.session || "—") +
            (state.running ? " · 采集中" : " · 已停止"), "neutral");
    renderAppLabel();
  }

  function pushSample(s) {
    const key = [s.session, s.device, s.seq].join("|");
    if (state.samples.some((x) => [x.session, x.device, x.seq].join("|") === key)) return;
    state.samples.push(s);
    state.samples.sort((a, b) => a.ts - b.ts);
    if (state.samples.length > 3600) state.samples.splice(0, state.samples.length - 3600);
  }

  function matches(msg) {
    return !msg.device || !state.device || msg.device === state.device;
  }

  function handle(msg) {
    switch (msg.type) {
      case "snapshot":
        state.devices = msg.devices || [];
        state.labels = msg.labels || state.labels;
        if (!state.device) state.device = msg.device || "";
        state.session = msg.session_id || "";
        state.running = !!msg.running;
        if (msg.device === state.device) state.pkg = msg.pkg || "";
        state.samples = matches(msg) ? (msg.samples || []).slice() : [];
        state.events = matches(msg) ? (msg.events || []).slice() : [];
        state.errors = matches(msg) ? (msg.errors || []).slice() : [];
        state.replay = false;
        for (const s of state.samples) noteSample(s);
        for (const d of state.devices) {
          const st = devStat(d.device);
          if (d.pkg) st.pkg = d.pkg;
        }
        $("pkg").value = state.pkg;
        renderDevices(); refreshStatus(); render();
        break;
      case "sample":
        noteSample(msg);
        if (state.replay) break;
        if (msg.device && !state.device) state.device = msg.device;
        if (!matches(msg)) break;
        pushSample(msg);
        if (msg.pkg && msg.pkg !== state.pkg) setPkg(msg.pkg);
        render();
        break;
      case "session":
        if (!matches(msg)) break;
        if (msg.session_id && msg.session_id !== state.session) {
          state.samples = []; state.events = []; state.errors = [];
          state.session = msg.session_id;
          state.replay = false;
          $("sessions").value = "";
          loadSessions();
        }
        state.running = !!msg.running;
        if (msg.pkg) setPkg(msg.pkg);
        refreshStatus(); render();
        break;
      case "status":
        state.agentOnline = !!msg.agent_online;
        state.devices = msg.devices || state.devices;
        if (!state.device && msg.device) state.device = msg.device;
        for (const d of state.devices) {
          const st = devStat(d.device);
          if (d.pkg) st.pkg = d.pkg;
          if (d.app_label && d.pkg) state.labels[d.pkg] = d.app_label;
        }
        if (matches(msg)) {
          if (msg.pkg) setPkg(msg.pkg);
          if (msg.session_id) state.session = msg.session_id;
          state.running = !!msg.running;
        }
        renderDevices(); refreshStatus();
        break;
      case "focus":
        state.device = msg.device || state.device;
        state.session = msg.session_id || "";
        state.running = !!msg.running;
        state.labels = msg.labels || state.labels;
        if (msg.pkg) setPkg(msg.pkg);
        state.samples = (msg.samples || []).slice();
        state.events = (msg.events || []).slice();
        state.errors = (msg.errors || []).slice();
        state.replay = false;
        for (const s of state.samples) noteSample(s);
        renderDevices(); refreshStatus(); render();
        break;
      case "labels":
        state.labels = msg.labels || {};
        renderAppLabel(); renderDevices(); loadSessions();
        break;
      case "label":
        state.labels[msg.pkg] = msg.label || "";
        renderAppLabel(); renderDevices(); refreshStatus(); loadSessions();
        break;
      case "event":
        if (!matches(msg)) break;
        state.events.push(msg);
        render();
        break;
      case "history":
        state.replay = true;
        state.samples = (msg.samples || []).slice();
        state.events = (msg.events || []).slice();
        state.errors = (msg.errors || []).slice();
        state.session = msg.session_id || state.session;
        if (msg.device) state.device = msg.device;
        renderDevices(); refreshStatus(); render();
        break;
      case "errors":
        if (state.replay || !matches(msg)) break;
        for (const it of (msg.items || [])) {
          state.errors.push(it);
        }
        if (state.errors.length > 4000) state.errors.splice(0, state.errors.length - 4000);
        render();
        break;
      case "command":
        if (matches(msg) && msg.cmd === "pkg" && msg.pkg) setPkg(msg.pkg);
        break;
      default:
        break;
    }
  }

  function connect() {
    const proto = location.protocol === "https:" ? "wss:" : "ws:";
    const url = proto + "//" + location.host + "/ws?role=viewer&token=" + encodeURIComponent(TOKEN);
    const ws = new WebSocket(url);
    state.ws = ws;
    ws.onopen = () => {
      state.connected = true;
      // Re-pin the device chosen before a reconnect; the server otherwise
      // resets this viewer to the default device.
      if (state.device) send({ type: "command", cmd: "select", device: state.device });
      refreshStatus();
    };
    ws.onmessage = (ev) => {
      try { handle(JSON.parse(ev.data)); } catch (err) { /* ignore malformed frame */ }
    };
    ws.onclose = () => {
      state.connected = false; state.agentOnline = false;
      refreshStatus();
      setTimeout(connect, 1500);
    };
    ws.onerror = () => {};
  }

  function send(obj) {
    if (state.ws && state.ws.readyState === WebSocket.OPEN) {
      state.ws.send(JSON.stringify(obj));
      return true;
    }
    return false;
  }

  function loadSessions() {
    fetch("/api/sessions").then((r) => r.json()).then((data) => {
      const sel = $("sessions");
      const current = sel.value;
      sel.innerHTML = '<option value="">实时数据</option>';
      for (const s of data.sessions || []) {
        const opt = document.createElement("option");
        opt.value = s.id;
        const appPart = s.pkg ? " · " + (appName(s.pkg) || s.pkg) : "";
        const devPart = s.device ? " · " + s.device : "";
        opt.textContent = s.id + " (" + (s.n || 0) + " 点" + devPart + appPart + ")";
        sel.appendChild(opt);
      }
      sel.value = current;
    }).catch(() => {});
  }

  $("btn-start").onclick = () => send(cmd({ cmd: "start", pkg: $("pkg").value.trim() }));
  $("btn-stop").onclick = () => send(cmd({ cmd: "stop" }));
  $("btn-tag").onclick = () => send(cmd({
    cmd: "tag", label: $("tag-label").value.trim() || "标记"
  }));
  $("pkg").onchange = () => send(cmd({ cmd: "pkg", pkg: $("pkg").value.trim() }));
  $("window").onchange = (e) => { state.windowSec = Number(e.target.value); drawAll(); };
  $("sessions").onchange = (e) => {
    if (e.target.value) send(cmd({ cmd: "load", session: e.target.value }));
    else location.reload();
  };
  $("btn-csv").onclick = () => {
    const sid = state.session || "";
    window.open("/api/csv?session=" + encodeURIComponent(sid), "_blank");
  };

  window.addEventListener("resize", () => { drawAll(); });
  setInterval(() => {
    if (!state.replay) drawAll();
    refreshDeviceMetrics();
  }, 1000);

  refreshStatus();
  renderDevices();
  loadSessions();
  connect();
})();
