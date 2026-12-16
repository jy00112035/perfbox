(function () {
  "use strict";

  const TOKEN = new URLSearchParams(location.search).get("token") || "";
  function authSuffix() {
    return TOKEN ? "&token=" + encodeURIComponent(TOKEN) : "";
  }
  function authQuery() {
    return TOKEN ? "?token=" + encodeURIComponent(TOKEN) : "";
  }
  function ensureLogin() {
    // With no legacy token the dashboard relies on the HttpOnly session cookie.
    if (TOKEN) return Promise.resolve();
    return fetch("/api/auth/me", { credentials: "same-origin" }).then((r) => {
      if (r.status === 401) {
        location.replace("/login.html?next=" + encodeURIComponent("/"));
      }
    }).catch(() => {});
  }
  function getJson(path) {
    return fetch(path + (path.includes("?") ? authSuffix() : authQuery()),
                 { credentials: "same-origin" }).then((r) => {
      if (r.status === 401 && !TOKEN) {
        location.replace("/login.html?next=" + encodeURIComponent("/"));
      }
      return r.json();
    });
  }
  const $ = (id) => document.getElementById(id);

  const CONFIG = {
    fps: { series: [{ key: "fps", color: "#2563eb", name: "FPS" }], min: 0, floorMax: 65,
           refs: [{ v: 60, label: "60" }] },
    jank: { series: [{ key: "jank", color: "#d97706", name: "Jank/s" }], min: 0, floorMax: 4 },
    frame: { series: [{ key: "frame_p95_ms", color: "#7c3aed", name: "p95 (ms)" },
                      { key: "frame_max_ms", color: "#c4b5fd", name: "max (ms)" }],
             min: 0, floorMax: 40, refs: [{ v: 33.3, label: "33.3ms" }] },
    cpu: { series: [{ key: "cpu_app", color: "#0d9488", name: "App (%)" },
                    { key: "cpu_total", color: "#94a3b8", name: "整机 (%)" }], min: 0, floorMax: 100 },
    mem: { series: [{ key: "mem_pss_mb", color: "#16a34a", name: "PSS (MB)" },
                    { key: "mem_avail_mb", color: "#94a3b8", name: "可用 (MB)" },
                    { key: "native_heap_mb", color: "#f59e0b", name: "Native (MB)" },
                    { key: "java_heap_mb", color: "#0284c7", name: "Java (MB)" }],
           min: 0, fitMin: true, fitSpan: 40, floorMax: 100 },
    sysmem: { series: [{ key: "sys_used_ram_mb", color: "#ea580c", name: "已用 (MB)" },
                       { key: "sys_lost_ram_mb", color: "#a1a1aa", name: "Lost (MB)" },
                       { key: "zram_used_mb", color: "#0891b2", name: "ZRAM (MB)" }],
              min: 0, fitMin: true, fitSpan: 200, floorMax: 300 },
    temp: { series: [{ key: "temp_c", color: "#dc2626", name: "温度 (°C)" }], min: 0, floorMax: 60 }
  };

  const state = {
    ws: null, samples: [], events: [], errors: [], session: "", running: true,
    device: "", pkg: "", labels: {}, agentOnline: false, connected: false,
    windowSec: 300, replay: false, archived: false, keepDays: 30,
    devices: [], deviceStats: {},
    tab: "perf", expandedErr: new Set(), errGroups: [], errSig: "", errFilter: "",
    replaySession: (/^#session=([^&]+)/.exec(location.hash || "") || [])[1] || "",
    deviceHint: (/[#&]device=([^&]+)/.exec(location.hash || "") || [])[1] || "",
    // 回放录像：videoReady 时所有曲线共用一条播放头竖线
    videoReady: false, playheadTs: null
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

  function fmtDateTime(ts) {
    const d = new Date(ts * 1000);
    const p = (n) => (n < 10 ? "0" : "") + n;
    return p(d.getMonth() + 1) + "-" + p(d.getDate()) + " " + d.toTimeString().slice(0, 8);
  }

  // 列表列：当天只显示时分秒，跨天必须带月-日，否则昨天的记录看起来像"未来时间"
  function fmtListTime(ts) {
    const d = new Date(ts * 1000);
    const now = new Date();
    if (d.toDateString() === now.toDateString()) return d.toTimeString().slice(0, 8);
    return fmtDateTime(ts).slice(0, 11);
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
  }

  function setPkg(pkg) {
    if (!pkg) return;
    state.pkg = pkg;
    $("pkg").value = pkg;
    renderAppLabel();
    updateErrBoardLink();
  }

  // 监控台「报错」Tab 右上入口：带上当前设备与包名、当天日期跳到报错看板。
  function updateErrBoardLink() {
    const el = $("err-board-link");
    if (!el) return;
    const d = new Date();
    const p = (n) => String(n).padStart(2, "0");
    const day = d.getFullYear() + "-" + p(d.getMonth() + 1) + "-" + p(d.getDate());
    const qs = ["from=" + day, "to=" + day];
    if (state.device) qs.push("device=" + encodeURIComponent(state.device));
    if (state.pkg) qs.push("pkg=" + encodeURIComponent(state.pkg));
    el.href = "/test.html" + (TOKEN ? "?token=" + encodeURIComponent(TOKEN) : "") +
      "#stats-errors?" + qs.join("&");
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

  // 曲线标签 / 读数统一口径：大数值取整，小数值保留一位
  function fmtMetric(v) {
    return v >= 100 ? v.toFixed(0) : v.toFixed(1);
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
      const hash = d.code_hash || "";
      const stale = hash && d.server_hash && hash !== d.server_hash;
      const hashTip = hash
        ? "agent " + hash + " / 服务端 " + (d.server_hash || "")
        : "agent 未上报版本（旧版）";
      return '<button type="button" class="device-card' + active +
        '" data-device="' + escapeHtml(d.device) + '">' +
        '<div class="dc-head"><span class="dc-dot' + dot + '"></span>' +
        '<span class="dc-name">' + escapeHtml(d.device) + '</span>' +
        '<span class="dc-ver' + (stale ? " stale" : "") + '" title="' + escapeHtml(hashTip) + '">' +
        (hash ? "v" + escapeHtml(hash.slice(0, 8)) : "v?") + '</span></div>' +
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
    state.archived = false;
    resetErrorView();
    $("sessions").value = "";
    const d = (state.devices || []).find((x) => x.device === device);
    if (d) {
      state.session = d.session_id || "";
      state.running = !!d.running;
      if (d.pkg) setPkg(d.pkg);
    }
    renderDevices(); refreshStatus(); render();
    updateErrBoardLink();
    send({ type: "command", cmd: "select", device: device });
  }

  function cmd(obj) {
    return Object.assign({ type: "command", device: state.device }, obj);
  }

  // 圆角矩形路径（悬停提示框用）
  function pathRound(ctx, x, y, rw, rh, r) {
    ctx.beginPath();
    ctx.moveTo(x + r, y);
    ctx.lineTo(x + rw - r, y);
    ctx.quadraticCurveTo(x + rw, y, x + rw, y + r);
    ctx.lineTo(x + rw, y + rh - r);
    ctx.quadraticCurveTo(x + rw, y + rh, x + rw - r, y + rh);
    ctx.lineTo(x + r, y + rh);
    ctx.quadraticCurveTo(x, y + rh, x, y + rh - r);
    ctx.lineTo(x, y + r);
    ctx.quadraticCurveTo(x, y, x + r, y);
    ctx.closePath();
  }

  class Chart {
    constructor(name, cfg) {
      this.el = document.querySelector('[data-chart="' + name + '"] canvas');
      this.ctx = this.el.getContext("2d");
      this.cfg = cfg;
      this.w = 0; this.h = 0;
      this.hoverX = null; this.hoverY = null;
      this._geo = null; this._last = null; this._hraf = 0;
    }
    enableHover() {
      this.el.addEventListener("mousemove", (e) => {
        const g = this._geo;
        if (!g) return;
        const rect = this.el.getBoundingClientRect();
        const x = e.clientX - rect.left;
        const y = e.clientY - rect.top;
        if (x < g.pad.l || x > this.w - g.pad.r) { this.clearHover(); return; }
        const nx = Math.round(x);
        if (nx === this.hoverX && this.hoverY !== null && Math.abs(y - this.hoverY) < 2) return;
        this.hoverX = nx;
        this.hoverY = y;
        if (this._hraf) return;
        this._hraf = requestAnimationFrame(() => {
          this._hraf = 0;
          if (this._last) this.draw(this._last.samples, this._last.events, this._last.t0, this._last.t1);
        });
      });
      this.el.addEventListener("mouseleave", () => this.clearHover());
    }
    clearHover() {
      if (this.hoverX === null) return;
      this.hoverX = null; this.hoverY = null;
      if (this._last) this.draw(this._last.samples, this._last.events, this._last.t0, this._last.t1);
    }
    // 回放录像时：在曲线上按下/拖动即可把播放头挪到该时间点，
    // 松开后恢复原有的播放/暂停状态（拖动过程中视频跟着走）
    enableSeek() {
      this.el.addEventListener("pointerdown", (e) => {
        if (!state.videoReady) return;
        const geo = this._geo;
        if (!geo) return;
        const rect = this.el.getBoundingClientRect();
        const x = e.clientX - rect.left;
        if (x < geo.pad.l || x > this.w - geo.pad.r) return;
        this.hoverX = null; this.hoverY = null;
        this._seeking = true;
        try { this.el.setPointerCapture(e.pointerId); } catch (err) { /* 旧浏览器 */ }
        beginScrub();
        this.seekAt(x, true);
        e.preventDefault();
      });
      this.el.addEventListener("pointermove", (e) => {
        if (!this._seeking) return;
        const rect = this.el.getBoundingClientRect();
        this.seekAt(e.clientX - rect.left, false);
      });
      const end = () => {
        if (!this._seeking) return;
        this._seeking = false;
        endScrub();
      };
      this.el.addEventListener("pointerup", end);
      this.el.addEventListener("pointercancel", end);
    }
    seekAt(x, snap) {
      const geo = this._geo;
      if (!geo) return;
      const px = Math.max(geo.pad.l, Math.min(this.w - geo.pad.r, x));
      let ts = geo.t0 + ((px - geo.pad.l) / geo.pw) * geo.span;
      if (snap) {
        // 点在打点标记附近时精确吸附到标记时间，而不是最近像素
        let hit = null, hd = Infinity;
        for (const ev of state.events) {
          const ets = Number(ev.ts);
          if (!Number.isFinite(ets) || ets < geo.t0 || ets > geo.t1) continue;
          const dx = Math.abs(x - (geo.pad.l + ((ets - geo.t0) / geo.span) * geo.pw));
          if (dx < 7 && dx < hd) { hd = dx; hit = ets; }
        }
        if (hit !== null) ts = hit;
      }
      movePlayhead(ts);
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
      this._last = { samples, events, t0, t1 };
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
      let min = cfg.min || 0;
      if (cfg.fitMin) {
        // 绝对量级大、波动小的指标（内存）：纵轴贴合当前数据，
        // 否则 0–1200 的刻度下几 MB 的变化在视觉上等于一条直线。
        let dmin = Infinity, dmax = -Infinity;
        for (const s of vis) {
          for (const se of cfg.series) {
            const v = getVal(s, se.key);
            if (v === null) continue;
            if (v < dmin) dmin = v;
            if (v > dmax) dmax = v;
          }
        }
        if (Number.isFinite(dmin)) {
          const spanNeed = Math.max(dmax - dmin, cfg.fitSpan || 20);
          const pad = spanNeed * 0.08;
          const center = (dmin + dmax) / 2;
          min = Math.floor(center - spanNeed / 2 - pad);
          max = Math.ceil(center + spanNeed / 2 + pad);
          const rnd = spanNeed >= 40 ? 5 : 1;  // 大区间刻度取整，标签更易读
          min = Math.floor(min / rnd) * rnd;
          max = Math.ceil(max / rnd) * rnd;
          if (min < 0) { max -= min; min = 0; }
        }
      } else if (cfg.intY) {
        const step = Math.max(1, Math.ceil(Math.ceil(max) / 4));
        max = step * 4;
      } else {
        max = Math.max(cfg.floorMax || 1, max * 1.12);
      }
      const yOf = (v) => pad.t + (1 - (v - min) / Math.max(1e-6, max - min)) * ph;
      const xOf = (ts) => pad.l + ((ts - t0) / span) * pw;
      const axisLabel = cfg.labelFmt === "day"
        ? (ts) => fmtDateTime(ts).slice(0, 11) : fmtTime;
      this._geo = { pad: pad, t0: t0, t1: t1, span: span, pw: pw, ph: ph, axisLabel: axisLabel };

      ctx.font = "11px -apple-system, BlinkMacSystemFont, sans-serif";
      ctx.lineWidth = 1;
      for (let i = 0; i <= 4; i++) {
        const y = pad.t + (ph * i) / 4;
        ctx.strokeStyle = i === 4 ? "#dbe3ec" : "#eef2f7";
        ctx.beginPath(); ctx.moveTo(pad.l, y); ctx.lineTo(w - pad.r, y); ctx.stroke();
        ctx.fillStyle = "#94a3b8";
        ctx.textAlign = "right";
        const val = min + ((max - min) * (4 - i)) / 4;
        ctx.fillText(cfg.intY ? String(Math.round(val))
          : (val >= 100 ? val.toFixed(0) : val.toFixed(1)), pad.l - 6, y + 4);
      }
      ctx.fillStyle = "#94a3b8";
      let xTicks = cfg.xTicks || 2;
      if (cfg.xTicks === "auto") xTicks = pw >= 700 ? 5 : (pw >= 420 ? 3 : 2);
      for (let i = 0; i < xTicks; i++) {
        const x = pad.l + (pw * i) / (xTicks - 1);
        ctx.textAlign = i === 0 ? "left" : (i === xTicks - 1 ? "right" : "center");
        ctx.fillText(axisLabel(t0 + (span * i) / (xTicks - 1)), x, h - 4);
      }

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
          if (!started || (lastTs !== null && s.ts - lastTs > (cfg.maxGap || 3))) ctx.moveTo(x, y);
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

      // 录像播放头：回放且录像可用时，所有曲线共用同一条竖线并标出当前取值
      if (state.videoReady && state.playheadTs !== null) {
        this.drawPlayhead(state.playheadTs, vis, xOf, yOf, pad, pw, ph, w);
      }

      if (this.hoverX !== null && vis.length) {
        const px = Math.max(pad.l, Math.min(w - pad.r, this.hoverX));
        const ts = t0 + ((px - pad.l) / pw) * span;
        // 竖线吸附到最近的样本点，悬停读数即该点的真实数值与时间
        let best = null, bd = Infinity;
        for (const s of vis) {
          const d = Math.abs(s.ts - ts);
          if (d < bd) { bd = d; best = s; }
        }
        if (best) {
          const hx = xOf(best.ts);
          // 录像播放头已经在曲线上，悬停不再画第二条竖线
          if (!state.videoReady) {
            ctx.strokeStyle = "#94a3b8";
            ctx.lineWidth = 1;
            ctx.beginPath(); ctx.moveTo(hx, pad.t); ctx.lineTo(hx, pad.t + ph); ctx.stroke();
          }

          const rows = [];
          for (const se of cfg.series) {
            const v = getVal(best, se.key);
            if (v === null) continue;
            rows.push({ color: se.color, name: se.name || se.tag || se.key, v: v, y: yOf(v) });
          }
          const label = axisLabel(best.ts);
          if (!state.videoReady) {
            // 高亮该时间点各条曲线上的落点
            ctx.lineWidth = 1.5;
            for (const rw of rows) {
              ctx.beginPath(); ctx.arc(hx, rw.y, 3.5, 0, Math.PI * 2);
              ctx.fillStyle = rw.color; ctx.fill();
              ctx.strokeStyle = "#ffffff"; ctx.stroke();
            }

            // 鼠标时间贴在横轴上，替代该位置的刻度文字
            ctx.font = "11px -apple-system, BlinkMacSystemFont, sans-serif";
            const tw = Math.ceil(ctx.measureText(label).width) + 10;
            const bx = Math.max(0, Math.min(w - tw, hx - tw / 2));
            const by = h - 16, bh = 15, r = 3;
            ctx.fillStyle = "#334155";
            pathRound(ctx, bx, by, tw, bh, r);
            ctx.fill();
            ctx.fillStyle = "#ffffff";
            ctx.textAlign = "center";
            ctx.fillText(label, bx + tw / 2, by + 11);
          }

          // 数值提示框：该时间点每条曲线的取值 + 时间
          if (rows.length) {
            const fmt = (v) => cfg.intY ? String(Math.round(v))
              : (v >= 100 ? v.toFixed(0) : v.toFixed(1));
            const lines = rows.map((rw) => ({ color: rw.color, text: rw.name + "  " + fmt(rw.v) }));
            let bw = ctx.measureText(label).width;
            for (const l of lines) bw = Math.max(bw, ctx.measureText(l.text).width + 18);
            bw = Math.ceil(bw) + 16;
            const lineH = 16, bpad = 7;
            const bhh = bpad * 2 + lineH * (lines.length + 1);
            let tx = hx + 10;
            if (tx + bw > w - 4) tx = hx - 10 - bw;
            let ty = this.hoverY === null ? pad.t + 6 : this.hoverY;
            ty = Math.max(pad.t + 2, Math.min(pad.t + ph - bhh - 2, ty - bhh / 2));
            if (ty < pad.t + 2) ty = pad.t + 2;
            ctx.fillStyle = "rgba(51,65,85,0.92)";
            pathRound(ctx, tx, ty, bw, bhh, 4);
            ctx.fill();
            ctx.textAlign = "left";
            ctx.fillStyle = "#e2e8f0";
            ctx.fillText(label, tx + 8, ty + bpad + 11);
            let ly = ty + bpad + lineH + 11;
            for (const l of lines) {
              ctx.fillStyle = l.color;
              ctx.fillRect(tx + 8, ly - 8, 8, 8);
              ctx.fillStyle = "#ffffff";
              ctx.fillText(l.text, tx + 20, ly);
              ly += lineH;
            }
          }
        }
      }

      if (!vis.length) {
        ctx.fillStyle = "#94a3b8";
        ctx.textAlign = "center";
        ctx.fillText(cfg.emptyText || "等待数据…", pad.l + pw / 2, pad.t + ph / 2);
      }
    }

    drawPlayhead(ts, vis, xOf, yOf, pad, pw, ph, w) {
      const geo = this._geo;
      if (!geo || !Number.isFinite(ts) || ts < geo.t0 || ts > geo.t1) return;
      const ctx = this.ctx;
      const px = xOf(ts);
      let best = null, bd = Infinity;
      for (const s of vis) {
        const d = Math.abs(s.ts - ts);
        if (d < bd) { bd = d; best = s; }
      }
      ctx.save();
      ctx.beginPath();
      ctx.rect(pad.l, pad.t, pw, ph);
      ctx.clip();
      ctx.strokeStyle = "#1d4ed8";
      ctx.lineWidth = 1.4;
      ctx.beginPath();
      ctx.moveTo(px, pad.t);
      ctx.lineTo(px, pad.t + ph);
      ctx.stroke();
      if (best) {
        const rows = [];
        for (const se of this.cfg.series) {
          const v = getVal(best, se.key);
          if (v === null) continue;
          rows.push({ v: v, y: yOf(v), color: se.color });
        }
        for (const r of rows) {
          ctx.beginPath();
          ctx.arc(px, r.y, 3, 0, Math.PI * 2);
          ctx.fillStyle = r.color;
          ctx.fill();
          ctx.strokeStyle = "#ffffff";
          ctx.lineWidth = 1.2;
          ctx.stroke();
        }
        // 数值小标签贴竖线排布：靠近右边界时翻到左侧，上下错开避免重叠
        ctx.font = "10.5px -apple-system, BlinkMacSystemFont, sans-serif";
        const dir = px + 60 > w - pad.r ? -1 : 1;
        rows.sort((a, b) => a.y - b.y);
        let lastY = -Infinity;
        for (const r of rows) {
          let y = r.y;
          if (y - lastY < 13) y = lastY + 13;
          y = Math.max(pad.t + 7, Math.min(pad.t + ph - 3, y));
          lastY = y;
          const text = fmtMetric(r.v);
          const tw = Math.ceil(ctx.measureText(text).width) + 8;
          let bx = dir > 0 ? px + 5 : px - 5 - tw;
          bx = Math.max(pad.l + 1, Math.min(w - pad.r - tw - 1, bx));
          pathRound(ctx, bx, y - 11, tw, 14, 3);
          ctx.fillStyle = r.color;
          ctx.fill();
          ctx.fillStyle = "#ffffff";
          ctx.textAlign = "center";
          ctx.fillText(text, bx + tw / 2, y);
        }
      }
      ctx.restore();
    }
  }

  const charts = Object.keys(CONFIG).map((k) => new Chart(k, CONFIG[k]));
  charts.forEach((c) => c.enableHover());
  charts.forEach((c) => c.enableSeek());

  // 报错趋势：每个 TAG 一条线，横轴覆盖整个会话（按跨度自动选聚合粒度）
  const TREND_COLORS = ["#2563eb", "#dc2626", "#0d9488", "#d97706", "#7c3aed", "#db2777"];
  const trendChart = new Chart("errtrend", {
    series: [], min: 0, floorMax: 1, intY: true,
    emptyText: "暂无错误", labelFmt: "day", maxGap: 15, xTicks: "auto"
  });
  trendChart.enableHover();

  function sessionStartTs() {
    const m = /^(\d{4})(\d{2})(\d{2})-(\d{2})(\d{2})(\d{2})/.exec(state.session || "");
    if (!m) return 0;
    return new Date(+m[1], +m[2] - 1, +m[3], +m[4], +m[5], +m[6]).getTime() / 1000;
  }

  function pickBucket(span) {
    const opts = [10, 30, 60, 120, 300, 600, 900, 1800, 3600, 7200];
    for (const b of opts) if (span / b <= 80) return b;
    return opts[opts.length - 1];
  }

  function fmtBucket(sec) {
    if (sec < 60) return sec + " 秒";
    if (sec < 3600) return (sec / 60) + " 分钟";
    return (sec / 3600) + " 小时";
  }

  function buildErrTrend(t0, t1) {
    const src = state.errors || [];
    if (!src.length) return { series: [], rows: [], bucket: 60, t0: t0 };
    const bucket = pickBucket(Math.max(1, t1 - t0));
    const start = Math.floor(t0 / bucket) * bucket;
    const totals = {};
    for (const e of src) {
      const tag = e.tag || "(无 tag)";
      totals[tag] = (totals[tag] || 0) + (Number(e.count) || 1);
    }
    const top = Object.keys(totals).sort((a, b) => totals[b] - totals[a]).slice(0, 6);
    const series = top.map((tag, i) => ({
      key: "t" + i, tag: tag, color: TREND_COLORS[i % TREND_COLORS.length]
    }));
    const keyOf = {};
    top.forEach((tag, i) => { keyOf[tag] = "t" + i; });
    const hasOther = Object.keys(totals).length > top.length;
    if (hasOther) series.push({ key: "other", tag: "其他", color: "#94a3b8" });

    const rows = [];
    const rowOf = {};
    for (let b = start; b <= t1; b += bucket) {
      const m = {};
      for (const s of series) m[s.key] = 0;
      const row = { ts: b, metrics: m };
      rows.push(row);
      rowOf[b] = row;
    }
    for (const e of src) {
      const ts = Number(e.ts);
      if (!Number.isFinite(ts) || ts < start || ts > t1 + bucket) continue;
      const row = rowOf[Math.floor(ts / bucket) * bucket];
      if (!row) continue;
      const tag = e.tag || "(无 tag)";
      const key = keyOf[tag] || (hasOther ? "other" : null);
      if (!key) continue;
      row.metrics[key] += Number(e.count) || 1;
    }
    return { series: series, rows: rows, bucket: bucket, t0: start };
  }

  function updateTrendLegend(tr) {
    const el = $("errtrend-legend");
    if (el) {
      const sig = tr.series.map((s) => s.tag + s.color).join("|");
      if (el.dataset.sig !== sig) {
        el.dataset.sig = sig;
        el.innerHTML = tr.series.map((s) =>
          '<span class="legend"><i style="background:' + s.color + '"></i>' +
          escapeHtml(s.tag) + "</span>").join("");
      }
    }
    const hint = $("errtrend-hint");
    if (hint) hint.textContent = "按 TAG 统计每 " + fmtBucket(tr.bucket) + "条数 · 覆盖整个会话 · 悬停查看时间与数值";
  }

  // Frames/continuation lines are parts of the exception above them, not
  // errors of their own. Historic rows (before the agent merged them) still
  // arrive as separate items, so the display folds them back too.
  const FRAME_MSG_RE = /^\s*(?:at\s|Caused by:|Suppressed:|\.\.\.\s+(?:\d+|<n>)\s+more\b)/;

  function isFrameError(e) {
    return FRAME_MSG_RE.test(String(e.msg || ""));
  }

  function errTotal() {
    let n = 0;
    for (const e of state.errors || []) {
      if (isFrameError(e)) continue;
      n += Number(e.count) || 1;
    }
    return n;
  }

  function errorKey(e) {
    return e.fp || ((e.tag || "") + "|" + (e.msg || ""));
  }

  // Display-only heuristic: system tags whose lines usually do not belong to
  // the app process. A FATAL crash is attributed by its Process: field, so a
  // crash in a system app is not mistaken for a game crash.
  const SYSTEM_TAGS = new Set([
    "ActivityManager", "am_anr", "lowmemorykiller", "tombstoned", "DEBUG",
    "libc", "AndroidRuntime"
  ]);

  function errorSource(tag, msg) {
    const text = String(msg || "");
    const crash = /FATAL EXCEPTION|Fatal signal/i.test(text);
    if (crash) {
      const m = /Process:\s*([A-Za-z0-9_.]+)/.exec(text);
      const own = state.pkg || "";
      return { crash: true, src: (m && own && m[1] !== own) ? "sys" : "app" };
    }
    return { crash: false, src: SYSTEM_TAGS.has(tag) ? "sys" : "app" };
  }

  function errorGroups() {
    const groups = {};
    const heads = [], frames = [];
    for (const e of state.errors || []) (isFrameError(e) ? frames : heads).push(e);

    for (const e of heads) {
      const key = errorKey(e);
      const g = groups[key] || (groups[key] = {
        key: key, level: e.level || "E", tag: e.tag || "", msg: e.msg || "",
        stack: "", count: 0, frames: 0, first: e.ts, last: e.ts
      });
      const info = errorSource(g.tag, e.msg);
      g.src = info.src;
      g.crash = info.crash;
      g.count += Number(e.count) || 1;
      const ts = Number(e.ts);
      if (Number.isFinite(ts)) {
        if (ts < g.first) g.first = ts;
        if (ts > g.last) g.last = ts;
      }
      if (e.stack && String(e.stack).length > g.stack.length) g.stack = String(e.stack);
      if (e.evidence && !g.evidence) g.evidence = String(e.evidence);
    }

    // Fold each frame into the latest head of the same TAG+PID within 3 s.
    const seq = heads.concat(frames).sort((a, b) => (Number(a.ts) || 0) - (Number(b.ts) || 0));
    const lastHead = {};
    for (const e of seq) {
      const tag = e.tag || "";
      const byPid = tag + "|" + (e.pid || "");
      if (!isFrameError(e)) {
        lastHead[byPid] = e;
        lastHead["#" + tag] = e;
        continue;
      }
      const h = lastHead[byPid] || lastHead["#" + tag];
      if (!h) continue;
      const dt = (Number(e.ts) || 0) - (Number(h.ts) || 0);
      if (dt < 0 || dt > 3) continue;
      const g = groups[errorKey(h)];
      if (g) g.frames += Number(e.count) || 1;
    }
    return Object.values(groups).sort((a, b) => b.count - a.count);
  }

  function renderRank(groups) {
    const box = $("err-rank");
    if (!box) return;
    if (!groups.length) {
      box.innerHTML = '<div class="rank-empty">暂无错误</div>';
      return;
    }
    const top = groups.slice(0, 8);
    const max = top[0].count || 1;
    box.innerHTML = top.map((g, i) => {
      const pct = Math.max(4, Math.round((g.count / max) * 100));
      const srcText = g.crash ? "崩溃" : (g.src === "sys" ? "系统" : "应用");
      return '<button type="button" class="rank-row ' + g.src +
        (state.errFilter === g.key ? " active" : "") +
        '" data-key="' + escapeHtml(g.key) + '" title="' + escapeHtml(g.tag + " · " + g.msg) + '">' +
        '<span class="rank-fill" style="width:' + pct + '%"></span>' +
        '<span class="rank-no">' + (i + 1) + '</span>' +
        '<span class="src-badge ' + (g.crash ? "crash" : g.src) + '">' + srcText + '</span>' +
        '<span class="rank-tag">' + escapeHtml(g.tag || "—") + '</span>' +
        '<span class="rank-msg">' + escapeHtml(g.msg || "—") + '</span>' +
        '<span class="rank-count">' + g.count + '</span>' +
        '</button>';
    }).join("");
  }

  function renderErrors() {
    const groups = errorGroups();
    const total = errTotal();
    const visible = state.errFilter
      ? groups.filter((g) => g.key === state.errFilter)
      : groups;
    state.errGroups = visible;

    const badge = $("tab-err-badge");
    if (badge) {
      badge.textContent = total > 9999 ? "9999+" : String(total);
      badge.hidden = !total;
    }
    const meta = $("err-meta");
    if (meta) meta.textContent = groups.length + " 个指纹 · " + total + " 条";
    const chip = $("err-filter-chip");
    if (chip) {
      const g = visible[0];
      chip.hidden = !state.errFilter;
      chip.textContent = state.errFilter && g ? "筛选：" + (g.tag || "—") + " ×" : "";
      chip.title = "点击清除筛选";
    }

    const ref = (state.replay && state.samples.length)
      ? state.samples[state.samples.length - 1].ts : Date.now() / 1000;
    let recent = 0;
    for (const e of state.errors) {
      if (isFrameError(e)) continue;
      const ts = Number(e.ts);
      if (Number.isFinite(ts) && ts <= ref + 5 && ref - ts <= 300) {
        recent += Number(e.count) || 1;
      }
    }
    $("e-total").textContent = String(total);
    $("e-fp").textContent = String(groups.length);
    $("e-rate").textContent = (recent / 5).toFixed(1);

    const tagTotals = {};
    for (const g of groups) {
      const tag = g.tag || "(无 tag)";
      tagTotals[tag] = (tagTotals[tag] || 0) + g.count;
    }
    const topTag = Object.keys(tagTotals).sort((a, b) => tagTotals[b] - tagTotals[a])[0] || "";
    $("e-tag").textContent = topTag || "—";
    $("e-tag-count").textContent = topTag ? tagTotals[topTag] + " 条" : "—";

    const sig = [state.session, state.errFilter, groups.length, total,
                 groups.slice(0, 8).map((g) => g.key + ":" + g.count + ":" + g.frames).join(","),
                 groups.length ? groups[0].key + groups[0].last : ""].join("|");
    if (sig === state.errSig) return;
    state.errSig = sig;
    renderRank(groups);

    const body = $("err-table-body");
    if (!body) return;
    if (!visible.length) {
      body.innerHTML = '<tr><td colspan="6" class="err-empty">暂无错误</td></tr>';
      return;
    }
    body.innerHTML = visible.slice(0, 200).map((g, i) => {
      const open = state.expandedErr.has(g.key);
      const level = g.level || "E";
      const srcLabel = g.crash ? "崩溃" : (g.src === "sys" ? "系统" : "应用");
      const detail = g.stack
        ? '<pre class="err-stack">' + escapeHtml(g.stack) + '</pre>'
        : '<div class="err-nostack">单行' + srcLabel + '日志，没有堆栈</div>';
      const frameNote = g.frames
        ? '<div class="err-frames">另归并 ' + g.frames + ' 行栈帧（未计入错误数）</div>'
        : "";
      return '<tr class="err-row' + (open ? " open" : "") + '" data-idx="' + i + '">' +
        '<td><span class="err-badge' + (level === "W" ? " warn" : "") + '">' +
        escapeHtml(level) + '</span></td>' +
        '<td><span class="src-badge ' + (g.crash ? "crash" : g.src) + '">' + srcLabel + '</span></td>' +
        '<td class="err-tag" title="' + escapeHtml(g.tag) + '">' +
        escapeHtml(g.tag || "—") + '</td>' +
        '<td class="err-msg-cell" title="' + escapeHtml(g.msg) + '">' +
        escapeHtml(g.msg || "—") + '</td>' +
        '<td class="num">' + g.count + '</td>' +
        '<td class="num" title="' + fmtDateTime(g.last) + '">' + fmtListTime(g.last) + '</td></tr>' +
        '<tr class="err-detail" data-detail="' + i + '"' + (open ? "" : " hidden") + '>' +
        '<td colspan="6"><div class="err-detail-head">首次 ' + fmtDateTime(g.first) +
        ' · 最近 ' + fmtDateTime(g.last) + ' · 共 ' + g.count + ' 条</div>' +
        (g.evidence
          ? '<div class="err-evidence">证据包：crashlogs/' + escapeHtml(g.evidence) +
            '（执行机 agent 目录，含全量 logcat / meminfo / ANR traces / tombstone）</div>'
          : "") +
        detail + frameNote + '</td></tr>';
    }).join("");
  }

  function resetErrorView() {
    state.expandedErr.clear();
    state.errFilter = "";
    state.errSig = "";
  }

  // ---- memory analysis: scene-interval deltas + session slope -------------
  const MEM_WIN = 10;        // 区间两端取均值的时间窗（秒）
  const MEM_WARMUP = 60;     // 跳过启动预热，否则冷启动爬升会被算成斜率
  const MEM_MIN_POINTS = 20;
  const MEM_MIN_SPAN = 300;  // 至少 5 分钟才给趋势结论
  let memSig = "";

  function memPoints() {
    const pts = [];
    for (const s of state.samples) {
      const v = getVal(s, "mem_pss_mb"), ts = Number(s.ts);
      if (v !== null && v > 0 && Number.isFinite(ts)) pts.push({ ts: ts, v: v });
    }
    pts.sort((a, b) => a.ts - b.ts);
    return pts;
  }

  function meanPss(pts, t0, t1) {
    let sum = 0, n = 0;
    for (const p of pts) {
      if (p.ts >= t0 && p.ts <= t1) { sum += p.v; n++; }
    }
    return n ? sum / n : null;
  }

  function memSlope(pts) {
    if (pts.length < MEM_MIN_POINTS) return null;
    const cut = pts[0].ts + MEM_WARMUP;
    const use = pts.filter((p) => p.ts >= cut);
    if (use.length < MEM_MIN_POINTS) return null;
    const span = use[use.length - 1].ts - use[0].ts;
    if (span < MEM_MIN_SPAN) return null;
    let sx = 0, sy = 0, sxx = 0, sxy = 0, syy = 0;
    for (const p of use) {
      const x = (p.ts - use[0].ts) / 3600;
      sx += x; sy += p.v; sxx += x * x; sxy += x * p.v; syy += p.v * p.v;
    }
    const n = use.length, den = n * sxx - sx * sx;
    if (!den) return null;
    const num = n * sxy - sx * sy;
    const r2den = den * (n * syy - sy * sy);
    // 首末都用 10 秒均值，避免端点的单点抖动被当成"全程净变化"
    const first = meanPss(use, use[0].ts, use[0].ts + MEM_WIN);
    const last = meanPss(use, use[n - 1].ts - MEM_WIN, use[n - 1].ts);
    return {
      slope: num / den,
      r2: r2den > 0 ? (num * num) / r2den : 0,
      net: (first !== null && last !== null) ? last - first : use[n - 1].v - use[0].v,
      span: span, n: n
    };
  }

  function fmtSpan(sec) {
    sec = Math.round(sec);
    if (sec < 60) return sec + " 秒";
    const m = Math.floor(sec / 60);
    if (m < 60) return m + " 分" + (sec % 60 ? " " + (sec % 60) + " 秒" : "");
    return Math.floor(m / 60) + " 小时 " + (m % 60) + " 分";
  }

  function fmtMb(v, signed) {
    const sign = v > 0 ? "+" : (v < 0 ? "-" : "±");
    return (signed ? sign : "") + Math.abs(v).toFixed(1) + " MB";
  }

  function memLabel(ev) {
    return (ev && ev.label) || "标记";
  }

  function updateMemAnalysis() {
    const pts = memPoints();
    // 录制起止自动作为首尾标记：开始点取会话首个内存样本；
    // 结束点放在最后样本之后 5 秒，让收尾样本仍落在末区间的均值窗内。
    // 仅在会话已结束（回放或已停止）时补结束点，录制中不预判。
    const manual = state.events.filter((e) => Number.isFinite(Number(e.ts)))
      .slice().sort((a, b) => a.ts - b.ts);
    const evs = manual.slice();
    if (pts.length) {
      evs.push({ ts: pts[0].ts, label: "开始" });
      if (state.replay || !state.running) {
        evs.push({ ts: pts[pts.length - 1].ts + 5, label: "结束" });
      }
      evs.sort((a, b) => a.ts - b.ts);
    }
    const lastTs = pts.length ? pts[pts.length - 1].ts : 0;
    const sig = [state.session, manual.length, pts.length, lastTs,
                 pts.length ? pts[0].ts : 0, state.running ? 1 : 0,
                 manual.length ? manual[manual.length - 1].ts : 0].join("|");
    if (sig === memSig) return;
    memSig = sig;

    const badge = $("mem-slope"), hint = $("mem-slope-hint");
    const sl = memSlope(pts);
    if (!sl) {
      badge.textContent = "样本不足";
      badge.className = "mem-slope";
      hint.textContent = "开始采集 5 分钟后给出会话内存趋势（已跳过前 60 秒预热）";
    } else {
      const label = (sl.slope >= 10 && sl.r2 >= 0.5 && sl.net >= 10) ? "疑似缓慢泄漏"
        : (sl.slope <= -5 ? "整体回落" : "无明显趋势");
      badge.textContent = label + " · " + fmtMb(sl.slope, true) + "/小时";
      badge.className = "mem-slope" +
        (label === "疑似缓慢泄漏" ? " warn" : label === "整体回落" ? " ok" : "");
      hint.textContent = "全程 " + fmtMb(sl.net, true) + " · R² " + sl.r2.toFixed(2) + " · " +
        fmtSpan(sl.span) + " · " + sl.n + " 点 · 趋势仅为提示，不代表确认泄漏";
    }

    const body = $("mem-delta-body"), rep = $("mem-repeat-hint");
    if (!body) return;
    if (evs.length < 2) {
      body.innerHTML = '<tr class="empty"><td colspan="5">' +
        '录制起止会自动作为首尾标记；手动打点后即可看到相邻标记之间的内存阶差（如「进入战斗」「退出战斗」）</td></tr>';
      rep.textContent = "";
      return;
    }
    const rows = [];
    const lastEnd = {};    // 场景 label -> 上一次到达时的终点 PSS
    const arrivals = {};   // 场景 label -> 到达次数
    for (let i = 1; i < evs.length; i++) {
      const a = evs[i - 1], b = evs[i];
      const span = b.ts - a.ts;
      if (span > 0) {
        const w = Math.min(MEM_WIN, span / 2);
        const s0 = meanPss(pts, a.ts, a.ts + w);
        const s1 = meanPss(pts, b.ts - w, b.ts);
        if (s0 !== null && s1 !== null) {
          // 同一场景再次到达应回到上次水准；比上次高说明上一轮没释放干净
          const dest = memLabel(b);
          const visit = (arrivals[dest] || 0) + 1;
          arrivals[dest] = visit;
          const ref = (visit > 1 && lastEnd[dest] !== undefined)
            ? s1 - lastEnd[dest] : null;
          lastEnd[dest] = s1;
          rows.push({
            a: a, b: b, span: span, s0: s0, s1: s1, d: s1 - s0,
            visit: visit, ref: ref, noDrop: ref !== null && ref > 5
          });
        }
      }
    }
    if (!rows.length) {
      body.innerHTML = '<tr class="empty"><td colspan="5">打点区间内没有内存样本</td></tr>';
      rep.textContent = "";
      return;
    }
    body.innerHTML = rows.slice(-40).reverse().map((r) => {
      const cls = r.d > 2 ? "d-up" : (r.d < -2 ? "d-down" : "d-flat");
      return "<tr><td>" + escapeHtml(memLabel(r.a)) + " → " + escapeHtml(memLabel(r.b)) +
        ' <span class="mem-time">' + fmtListTime(r.a.ts) + " – " + fmtListTime(r.b.ts) +
        "</span></td>" +
        '<td class="num">' + fmtSpan(r.span) + "</td>" +
        '<td class="num">' + r.s0.toFixed(0) + "</td>" +
        '<td class="num">' + r.s1.toFixed(0) + "</td>" +
        '<td class="num ' + cls + '" title="' +
        (r.noDrop
          ? "第 " + r.visit + " 次到达「" + escapeHtml(memLabel(r.b)) + "」，" +
            "PSS 比上次高 " + fmtMb(r.ref, true) + "；应回到上次水准"
          : "区间内存变化") + '">' +
        fmtMb(r.d, true) + (r.noDrop ? ' <span class="mem-flag">未回落</span>' : "") +
        "</td></tr>";
    }).join("");

    const pairs = {};
    for (const r of rows) {
      const k = memLabel(r.a) + "→" + memLabel(r.b);
      (pairs[k] = pairs[k] || []).push(r);
    }
    const reps = Object.keys(pairs).filter((k) => {
      const arr = pairs[k];
      return arr.length >= 2 && arr.every((r) => Math.abs(r.d) >= 5) &&
        (arr.every((r) => r.d > 0) || arr.every((r) => r.d < 0));
    });
    rep.textContent = reps.length
      ? "重复区间同向变化：" + reps.slice(0, 3).map((k) => {
          const arr = pairs[k];
          const avg = arr.reduce((s, r) => s + r.d, 0) / arr.length;
          return k + " " + arr.length + " 次，每次 " + fmtMb(avg, true);
        }).join("；") + " · 进入场景持续抬升时重点看退出后是否回落"
      : "";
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

    const views = last("views"), acts = last("activities");
    const mo = $("mem-objects");
    if (mo) {
      mo.textContent = "Views " + (views === null ? "—" : Math.round(views)) +
        " · Activities " + (acts === null ? "—" : Math.round(acts));
    }
    const psiSome = last("psi_some_avg10"), psiFull = last("psi_full_avg10");
    const sp = $("sys-psi");
    if (sp) {
      sp.textContent = "PSI some " + (psiSome === null ? "N/A" : psiSome.toFixed(2)) +
        " · full " + (psiFull === null ? "N/A" : psiFull.toFixed(2));
    }

    const list = $("event-list");
    if (!state.events.length) {
      list.innerHTML = '<li class="empty">暂无标记</li>';
    } else {
      list.innerHTML = state.events.slice(-20).reverse().map((ev) =>
        "<li><time>" + fmtTime(ev.ts) + "</time>" + escapeHtml(ev.label || "标记") + "</li>"
      ).join("");
    }

    renderErrors();
    const newest = state.samples.length ? state.samples[state.samples.length - 1].ts : 0;
    $("latency").textContent = state.archived
      ? "该会话数据已超出 " + state.keepDays + " 天保留期，仅保留会话记录"
      : (newest
        ? "最新样本 " + fmtTime(newest) + " · 共 " + state.samples.length + " 点 · " +
          (state.replay ? "历史回放" : "实时")
        : "尚未收到样本");
  }

  function escapeHtml(s) {
    return String(s).replace(/[&<>"']/g, (c) =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  }

  function perfRange() {
    const now = state.replay && state.samples.length
      ? state.samples[state.samples.length - 1].ts
      : Date.now() / 1000;
    let t1 = now + 1, t0 = t1 - state.windowSec;
    if (state.replay && state.samples.length) {
      // 回放时横轴贴合整段时长：短测试不再被固定的 5 分钟窗口挤成一团；
      // 会话比时间窗口长时仍按窗口截取最近一段
      const first = state.samples[0].ts;
      const dur = now - first;
      if (dur < state.windowSec) {
        const span = Math.max(10, dur) * 1.04;  // 两侧各留 2%，避免端点贴边
        t0 = first - (span - dur) / 2;
        t1 = t0 + span;
      }
    }
    return { t0: t0, t1: t1, now: now };
  }

  // 只重绘性能曲线：录像播放时按约 20fps 跟随播放头，
  // 不能顺带重建报错趋势 / 内存分析，否则一路掉帧
  function drawPerf() {
    const r = perfRange();
    for (const c of charts) {
      c.draw(state.samples, state.events, r.t0, r.t1);
    }
    return r;
  }

  function drawAll() {
    const r = drawPerf();
    const now = r.now;

    let trendT0 = sessionStartTs();
    if (!trendT0) {
      for (const e of state.errors) {
        const ts = Number(e.ts);
        if (Number.isFinite(ts) && (!trendT0 || ts < trendT0)) trendT0 = ts;
      }
    }
    if (!trendT0) trendT0 = now - 3600;
    const trend = buildErrTrend(trendT0, now);
    trendChart.cfg = {
      series: trend.series, min: 0, floorMax: 1, intY: true,
      emptyText: "暂无错误", labelFmt: "day", maxGap: trend.bucket * 1.5, xTicks: "auto"
    };
    trendChart.draw(trend.rows, [], trend.t0, now);
    updateTrendLegend(trend);

    updateKpis();
    updateMemAnalysis();
  }

  let pending = false;
  function render() {
    if (pending) return;
    pending = true;
    requestAnimationFrame(() => { pending = false; drawAll(); });
  }

  // ---- 回放录像：视频时间与性能曲线共用一条时间轴 --------------------------
  // 映射关系：曲线时间 = anchor_ts + offset + 录像全局时间
  // anchor_ts 由服务端给出（录制第一帧的墙钟时间），offset 是手工微调（±5 秒）
  const video = {
    el: null, runId: "", anchor: 0, offset: 0, estimated: false,
    segs: [], starts: [], durations: [], total: 0, idx: -1,
    ready: false, dragging: false, resumeWasPlaying: false,
    suppressUntil: 0, pendingSeek: null, pendingPlay: false,
    rows: [], redrawTimer: 0, loadToken: 0
  };

  let tickRaf = 0, tickLast = 0;

  function fmtMmss(sec) {
    sec = Math.max(0, Math.round(sec));
    const m = Math.floor(sec / 60), s = sec % 60;
    return (m < 10 ? "0" : "") + m + ":" + (s < 10 ? "0" : "") + s;
  }

  // 录像接口同样校验身份；旧 ?token= 链接仍显式拼接，cookie 会话则自动带上
  function mediaUrl(url) {
    if (!TOKEN) return url;
    return url + (url.indexOf("?") >= 0 ? "&" : "?") +
      "token=" + encodeURIComponent(TOKEN);
  }

  function loadVideoInfo(sid, info) {
    teardownVideo();
    if (!state.replay || !sid || state.session !== sid) return;
    if (!info || info.state !== "ready" || !(info.segments || []).length) return;
    if (!(Number(info.anchor_ts) > 0)) return;
    setupVideo(sid, info);
  }

  // 旧版服务端不在 WebSocket 的 history 消息里带 video 时，单独查一次接口
  function fetchVideoInfo(sid) {
    if (!sid) return;
    getJson("/api/history?session=" + encodeURIComponent(sid))
      .then((data) => {
        if (!state.replay || state.session !== sid) return;
        loadVideoInfo(sid, data && data.video);
      })
      .catch(() => {});
  }

  function setupVideo(sid, info) {
    const el = $("rv-video");
    if (!el) return;
    video.el = el;
    video.runId = info.run_id || "";
    video.anchor = Number(info.anchor_ts) || 0;
    video.estimated = !!info.estimated;
    video.offset = loadOffset(video.runId);
    video.segs = (info.segments || []).slice().sort((a, b) => a.seg - b.seg);
    video.starts = video.segs.map(() => 0);
    video.durations = video.segs.map(() => 0);
    video.total = 0;
    video.idx = -1;
    video.ready = true;
    video.pendingSeek = 0;
    video.pendingPlay = false;
    state.videoReady = true;
    state.playheadTs = video.anchor + video.offset;
    const token = ++video.loadToken;

    $("replay-video").hidden = false;
    document.body.classList.add("video-sync");
    const note = $("rv-note");
    if (note) {
      note.hidden = !video.estimated;
      note.textContent = video.estimated
        ? "录像开始时间按测试记录估算；若画面与曲线略有错位，可用右侧 −0.1s / +0.1s 微调"
        : "";
    }
    renderOffset();
    buildReadout();
    bindVideoElement();
    loadSegment(0, 0, false);

    // 逐段探时长，拼出总进度与跨段跳转所需的起点
    let left = video.segs.length;
    video.segs.forEach((seg, i) => {
      probeDuration(seg.url, (dur) => {
        if (token !== video.loadToken) return;
        video.durations[i] = dur;
        if (--left === 0) afterDurations();
      });
    });

    updateReadout();
    updatePlayBtn();
    drawPerf();
  }

  function probeDuration(url, cb) {
    const probe = document.createElement("video");
    probe.preload = "metadata";
    probe.muted = true;
    let done = false;
    const finish = (dur) => {
      if (done) return;
      done = true;
      probe.removeAttribute("src");
      try { probe.load(); } catch (err) { /* 忽略 */ }
      cb(dur);
    };
    probe.onloadedmetadata = () => finish(Number(probe.duration) || 0);
    probe.onerror = () => finish(0);
    setTimeout(() => finish(0), 8000);
    probe.src = mediaUrl(url);
  }

  function afterDurations() {
    let sum = 0;
    video.starts = video.durations.map((d) => {
      const s = sum;
      sum += d;
      return s;
    });
    video.total = sum;
    updateReadout();
  }

  function bindVideoElement() {
    const el = video.el;
    el.onloadedmetadata = () => {
      // 单段录像探时长失败时，用播放器自己报的时长兜底
      if (!video.total && el.duration > 0) {
        video.durations[video.idx] = el.duration;
        afterDurations();
      }
      if (video.pendingSeek !== null) {
        const want = video.pendingSeek;
        video.pendingSeek = null;
        video.suppressUntil = performance.now() + 180;
        try {
          el.currentTime = Math.max(0, Math.min(want, el.duration || want));
        } catch (err) { /* 元数据异常 */ }
      }
      if (video.pendingPlay) {
        video.pendingPlay = false;
        el.play().catch(() => {});
      }
      updateReadout();
    };
    el.ontimeupdate = () => {
      if (!video.ready || video.dragging) return;
      if (performance.now() < video.suppressUntil) return;
      syncFromVideo();
    };
    el.onplay = () => { updatePlayBtn(); startTick(); };
    el.onpause = () => { updatePlayBtn(); };
    el.onended = () => {
      if (video.dragging) return;
      if (video.idx + 1 < video.segs.length) {
        loadSegment(video.idx + 1, 0, true);
      } else {
        updatePlayBtn();
        if (video.total) {
          state.playheadTs = video.anchor + video.offset + video.total;
          updateReadout();
          scheduleDraw();
        }
      }
    };
    el.onerror = () => {
      const note = $("rv-note");
      if (note && video.segs[video.idx]) {
        note.hidden = false;
        note.textContent = "录像片段加载失败：" + video.segs[video.idx].file;
      }
    };
  }

  function loadSegment(i, local, autoplay) {
    const el = video.el;
    if (!el || !video.segs[i]) return;
    video.idx = i;
    video.pendingSeek = Math.max(0, local || 0);
    video.pendingPlay = !!autoplay;
    video.suppressUntil = performance.now() + 400;
    el.src = mediaUrl(video.segs[i].url);
    el.load();
    updateSegmentLabel();
  }

  // 曲线播放头 -> 视频：跨段时自动切换到对应片段
  function seekVideoTo(ts) {
    if (!video.ready || !video.el || !video.total) return;
    const g = Math.max(0, Math.min(video.total - 0.02, ts - video.anchor - video.offset));
    let i = 0;
    while (i < video.starts.length - 1 && g >= video.starts[i + 1]) i++;
    const local = g - video.starts[i];
    video.suppressUntil = performance.now() + 160;
    if (i !== video.idx || !video.el.src) {
      loadSegment(i, local, video.el && !video.el.paused && !video.el.ended);
    } else {
      try { video.el.currentTime = local; } catch (err) { /* 元数据未就绪 */ }
    }
    updateSegmentLabel();
  }

  function syncFromVideo() {
    if (!video.ready || !video.total || !video.el || video.idx < 0) return;
    const g = video.starts[video.idx] + (video.el.currentTime || 0);
    state.playheadTs = video.anchor + video.offset + g;
    updateReadout();
    scheduleDraw();
  }

  function startTick() {
    if (tickRaf) return;
    tickLast = 0;
    tickRaf = requestAnimationFrame(tickStep);
  }

  // 播放时约 20fps 推进播放头，比 timeupdate 的 4Hz 顺滑，又不至于每帧重绘
  function tickStep(now) {
    tickRaf = 0;
    if (!video.ready || !video.el) return;
    if (video.el.paused || video.el.ended || video.dragging) return;
    if (!tickLast || now - tickLast >= 50) {
      tickLast = now;
      syncFromVideo();
    }
    tickRaf = requestAnimationFrame(tickStep);
  }

  function scheduleDraw() {
    if (video.redrawTimer) return;
    video.redrawTimer = setTimeout(() => {
      video.redrawTimer = 0;
      if (state.videoReady) drawPerf();
    }, 50);
  }

  // 统一的播放头入口：移动竖线、同步视频、刷新读数
  function movePlayhead(ts) {
    if (!video.ready) return;
    state.playheadTs = ts;
    seekVideoTo(ts);
    updateReadout();
    scheduleDraw();
  }

  function nearestSample(ts) {
    let best = null, bd = Infinity;
    for (const s of state.samples) {
      const d = Math.abs(s.ts - ts);
      if (d < bd) { bd = d; best = s; }
    }
    return bd <= 3 ? best : null;
  }

  function buildReadout() {
    const box = $("rv-values");
    if (!box) return;
    const rows = [], html = [];
    for (const key of Object.keys(CONFIG)) {
      for (const se of CONFIG[key].series) {
        const id = "rvv-" + key + "-" + se.key;
        rows.push({ key: se.key, id: id });
        html.push('<li><i style="background:' + se.color + '"></i>' +
          "<span>" + escapeHtml(se.name) + "</span>" +
          '<b id="' + id + '">—</b></li>');
      }
    }
    box.innerHTML = html.join("");
    video.rows = rows.map((r) => ({ key: r.key, el: $(r.id) }));
  }

  function updateReadout() {
    if (!video.ready) return;
    const ts = state.playheadTs || 0;
    const clock = $("rv-clock");
    if (clock) clock.textContent = ts ? fmtDateTime(ts) : "—";
    const sample = ts ? nearestSample(ts) : null;
    for (const r of video.rows) {
      const v = sample ? getVal(sample, r.key) : null;
      if (r.el) r.el.textContent = v === null ? "—" : fmtMetric(v);
    }
    updateSegmentLabel();
    updateProgress();
  }

  function updateSegmentLabel() {
    const el = $("rv-seg");
    if (!el) return;
    el.textContent = video.segs.length > 1
      ? "第 " + (video.idx + 1) + "/" + video.segs.length + " 段"
      : (video.segs.length ? "单段录像" : "");
  }

  function updateProgress() {
    const fill = $("rv-progress-fill"), time = $("rv-time");
    if (!video.total) {
      if (fill) fill.style.width = "0%";
      if (time) time.textContent = "00:00 / 00:00";
      return;
    }
    const g = Math.max(0, Math.min(video.total,
      (state.playheadTs || 0) - video.anchor - video.offset));
    if (fill) fill.style.width = ((g / video.total) * 100).toFixed(2) + "%";
    if (time) time.textContent = fmtMmss(g) + " / " + fmtMmss(video.total);
  }

  function bindProgress() {
    const bar = $("rv-progress");
    if (!bar) return;
    let dragging = false;
    const ratioOf = (e) => {
      const r = bar.getBoundingClientRect();
      return Math.max(0, Math.min(1, (e.clientX - r.left) / Math.max(1, r.width)));
    };
    bar.addEventListener("pointerdown", (e) => {
      if (!video.ready || !video.total) return;
      dragging = true;
      try { bar.setPointerCapture(e.pointerId); } catch (err) { /* 旧浏览器 */ }
      beginScrub();
      movePlayhead(video.anchor + video.offset + ratioOf(e) * video.total);
      e.preventDefault();
    });
    bar.addEventListener("pointermove", (e) => {
      if (!dragging || !video.total) return;
      movePlayhead(video.anchor + video.offset + ratioOf(e) * video.total);
    });
    const end = () => {
      if (!dragging) return;
      dragging = false;
      endScrub();
    };
    bar.addEventListener("pointerup", end);
    bar.addEventListener("pointercancel", end);
  }

  function beginScrub() {
    if (!video.ready || video.dragging) return;
    video.dragging = true;
    video.resumeWasPlaying = !!(video.el && !video.el.paused && !video.el.ended);
    if (video.resumeWasPlaying) video.el.pause();
  }

  function endScrub() {
    if (!video.dragging) return;
    video.dragging = false;
    if (video.resumeWasPlaying && video.el) video.el.play().catch(() => {});
    video.resumeWasPlaying = false;
    updatePlayBtn();
    scheduleDraw();
  }

  function toggleVideoPlay() {
    if (!video.ready || !video.el) return;
    const el = video.el;
    if (el.paused || el.ended) {
      if (video.total) {
        const g = video.starts[video.idx] + (el.currentTime || 0);
        if (el.ended || g >= video.total - 0.15) {
          state.playheadTs = video.anchor + video.offset;
          seekVideoTo(state.playheadTs);
        }
      }
      el.play().catch(() => {});
    } else {
      el.pause();
    }
  }

  function updatePlayBtn() {
    const b = $("rv-play");
    if (!b || !video.el) return;
    const playing = !video.el.paused && !video.el.ended;
    b.textContent = playing ? "❚❚" : "▶";
    b.setAttribute("aria-label", playing ? "暂停" : "播放");
  }

  function loadOffset(runId) {
    if (!runId) return 0;
    try {
      const v = Number(localStorage.getItem("perfbox.videoOffset." + runId));
      return Number.isFinite(v) ? Math.max(-5, Math.min(5, v)) : 0;
    } catch (err) { return 0; }
  }

  function saveOffset() {
    if (!video.runId) return;
    try {
      localStorage.setItem("perfbox.videoOffset." + video.runId, String(video.offset));
    } catch (err) { /* 隐私模式不可写 */ }
  }

  function renderOffset() {
    const el = $("rv-offset");
    if (el) el.textContent = (video.offset > 0 ? "+" : "") + video.offset.toFixed(1) + "s";
  }

  function applyOffset(delta) {
    if (!video.ready) return;
    video.offset = Math.round(Math.max(-5, Math.min(5, video.offset + delta)) * 10) / 10;
    saveOffset();
    renderOffset();
    if (video.total && video.el) {
      const g = Math.max(0, Math.min(video.total,
        video.starts[video.idx] + (video.el.currentTime || 0)));
      state.playheadTs = video.anchor + video.offset + g;
    }
    updateReadout();
    drawPerf();
  }

  function teardownVideo() {
    video.loadToken++;
    video.ready = false;
    state.videoReady = false;
    state.playheadTs = null;
    const box = $("replay-video");
    if (box) box.hidden = true;
    document.body.classList.remove("video-sync");
    const el = video.el || $("rv-video");
    if (el) {
      el.onloadedmetadata = null;
      el.ontimeupdate = null;
      el.onplay = null;
      el.onpause = null;
      el.onended = null;
      el.onerror = null;
      try { el.pause(); } catch (err) { /* 未播放 */ }
      el.removeAttribute("src");
      try { el.load(); } catch (err) { /* 忽略 */ }
    }
    video.el = null;
    video.segs = [];
    video.starts = [];
    video.durations = [];
    video.total = 0;
    video.idx = -1;
    video.dragging = false;
    video.resumeWasPlaying = false;
    video.rows = [];
    if (video.redrawTimer) { clearTimeout(video.redrawTimer); video.redrawTimer = 0; }
  }

  function setPill(id, text, cls) {
    const el = $(id);
    if (!el) return;
    el.className = "pill" + (cls ? " " + cls : "") + (id === "pill-session" ? " neutral" : "");
    el.innerHTML = "<i></i>" + escapeHtml(text);
  }

  function refreshStatus() {
    setPill("pill-conn", state.connected ? "服务已连接" : "连接断开", state.connected ? "ok" : "bad");
    setPill("pill-agent", state.agentOnline ? "Agent 在线" : "Agent 离线", state.agentOnline ? "ok" : "bad");
    setPill("pill-session", (state.replay ? "回放 " : "") + (state.session || "—") +
            (state.running ? " · 采集中" : " · 已停止"), "neutral");
    const devEl = $("ctl-device");
    if (devEl) devEl.textContent = state.device || "—";
    renderAppLabel();
    // 回放时要一直看得见"现在看的不是实时数据"；设备只作为文字说明，
    // 不放可点击的设备卡片，避免误点切走后回不到这次回放
    const bar = $("replay-bar");
    if (bar) {
      bar.hidden = !state.replay;
      if (state.replay) {
        const dev = state.device ||
          ((state.samples || []).find((s) => s.device) || {}).device || "—";
        $("replay-text").textContent = "正在回放 " + (state.session || "历史会话") +
          " · 设备 " + dev +
          (state.archived ? "（已归档）" : "") + " · 曲线与报错不会更新";
      }
    }
    // 回放是纯查看：藏掉只对实时采集有意义的"采集控制"行，
    // 避免在回放里点了开始/停止/打点却作用到当前真机
    document.body.classList.toggle("replay", state.replay);
    // 离开回放（切设备 / 回到实时）时彻底卸掉录像，避免继续占用解码资源
    if (!state.replay && video.ready) teardownVideo();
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
        state.archived = false;
        for (const s of state.samples) noteSample(s);
        for (const d of state.devices) {
          const st = devStat(d.device);
          if (d.pkg) st.pkg = d.pkg;
        }
        $("pkg").value = state.pkg;
        updateErrBoardLink();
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
          state.archived = false;
          resetErrorView();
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
        state.archived = false;
        $("sessions").value = "";
        resetErrorView();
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
        state.archived = !!msg.archived;
        if (msg.keep_days) state.keepDays = msg.keep_days;
        if (msg.device) state.device = msg.device;
        if (msg.pkg) setPkg(msg.pkg);
        // 下拉框要跟状态条说的是同一个会话，否则"回放中"却显示"实时数据"
        if (msg.session_id) $("sessions").value = msg.session_id;
        resetErrorView();
        renderDevices(); refreshStatus(); render();
        // 有录像就挂上视频同步；旧服务端不带 video 时再单独查一次
        if (msg.video !== undefined) loadVideoInfo(msg.session_id, msg.video);
        else fetchVideoInfo(msg.session_id);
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

  function setTab(name, remember) {
    state.tab = name === "errors" ? "errors" : "perf";
    Array.prototype.forEach.call(document.querySelectorAll(".tab"), (b) => {
      const on = b.getAttribute("data-tab") === state.tab;
      b.classList.toggle("active", on);
      b.setAttribute("aria-selected", on ? "true" : "false");
    });
    $("sheet-perf").classList.toggle("active", state.tab === "perf");
    $("sheet-errors").classList.toggle("active", state.tab === "errors");
    if (remember) {
      try {
        history.replaceState(null, "", state.tab === "errors" ? "#errors"
          : (state.replaySession ? "#session=" + encodeURIComponent(state.replaySession)
                                 : "#perf"));
      } catch (err) { /* file:// or old browsers */ }
    }
    render();
  }

  function connect() {
    const proto = location.protocol === "https:" ? "wss:" : "ws:";
    const url = proto + "//" + location.host + "/ws?role=viewer" + authSuffix();
    const ws = new WebSocket(url);
    state.ws = ws;
    ws.onopen = () => {
      state.connected = true;
      // Re-pin the device chosen before a reconnect; the server otherwise
      // resets this viewer to the default device.
      if (state.device) send({ type: "command", cmd: "select", device: state.device });
      // 首页工位抽屉带过来的设备：/?token=..#device=<addr>
      if (state.deviceHint) {
        send({ type: "command", cmd: "select", device: decodeURIComponent(state.deviceHint) });
        state.deviceHint = "";
      }
      // Deep link from the test results page: /?token=..#session=<id>
      if (state.replaySession) {
        send({ type: "command", cmd: "load", session: state.replaySession });
        state.replaySession = "";
      }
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
    getJson("/api/sessions").then((data) => {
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
      sel.value = current || (state.replay ? state.session : "") || "";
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
    window.open("/api/csv?session=" + encodeURIComponent(sid) + authSuffix(), "_blank");
  };
  // 回放页只做展示：唯一出口是回到测试结果页（回放通常是从那里新标签打开的）
  $("btn-back-results").onclick = () => {
    location.href = "/test.html" + (TOKEN ? "?token=" + encodeURIComponent(TOKEN) : "") + "#results";
  };

  // 录像控制：播放/暂停、±0.1 秒对齐微调、进度条拖动
  $("rv-play").onclick = toggleVideoPlay;
  $("rv-off-minus").onclick = () => applyOffset(-0.1);
  $("rv-off-plus").onclick = () => applyOffset(0.1);
  $("rv-offset").ondblclick = () => applyOffset(-video.offset);
  bindProgress();

  window.addEventListener("resize", () => { drawAll(); });
  setInterval(() => {
    if (!state.replay) drawAll();
    refreshDeviceMetrics();
  }, 1000);

  Array.prototype.forEach.call(document.querySelectorAll(".tab"), (b) => {
    b.onclick = () => setTab(b.getAttribute("data-tab"), true);
  });
  const errBody = $("err-table-body");
  if (errBody) {
    errBody.addEventListener("click", (ev) => {
      const row = ev.target.closest("tr.err-row");
      if (!row) return;
      const idx = Number(row.getAttribute("data-idx"));
      const g = (state.errGroups || [])[idx];
      if (!g) return;
      const open = !state.expandedErr.has(g.key);
      if (open) state.expandedErr.add(g.key);
      else state.expandedErr.delete(g.key);
      row.classList.toggle("open", open);
      const detail = errBody.querySelector('tr[data-detail="' + idx + '"]');
      if (detail) detail.hidden = !open;
    });
  }

  const rank = $("err-rank");
  if (rank) {
    rank.addEventListener("click", (ev) => {
      const row = ev.target.closest(".rank-row");
      if (!row) return;
      const key = row.getAttribute("data-key") || "";
      state.errFilter = state.errFilter === key ? "" : key;
      state.errSig = "";
      renderErrors();
    });
  }
  const errChip = $("err-filter-chip");
  if (errChip) {
    errChip.addEventListener("click", () => {
      state.errFilter = "";
      state.errSig = "";
      renderErrors();
    });
  }

  setTab(location.hash === "#errors" ? "errors" : "perf", false);
  const sysBase = "/test.html" + (TOKEN ? "?token=" + encodeURIComponent(TOKEN) : "");
  // 导航已收敛到 sidebar.js（元素由 sidebar.js 生成，键名 nav-cases 等），
  // 逐项判空：任一 nav-* 不存在时不能抛 TypeError，否则下面的
  // ensureLogin()/connect() 永不执行，监控台会一直停在「等待 Agent 连接…」。
  (function () {
    var navMap = { "nav-home": sysBase, "nav-tests": sysBase + "#cases",
                   "nav-assign": sysBase + "#assign", "nav-results": sysBase + "#results",
                   "nav-stations": sysBase + "#stations" };
    Object.keys(navMap).forEach(function (id) {
      var el = $(id);
      if (el) el.href = navMap[id];
    });
  })();
  refreshStatus();
  renderDevices();
  updateErrBoardLink();
  ensureLogin().finally(() => {
    loadSessions();
    connect();
  });
})();
