/* M-Agent v1 Lab UI: v3 2D stage + dynamic bar chart + tabbed inspector + timeline, backed by Python trace SSE */
(() => {
  "use strict";

  const { createMirror, DEFAULT_PARAMS, DAY_MS, HOUR_MS, MIN_MS, truncate } = globalThis.MAgentMirror;
  const P_MIN = DEFAULT_PARAMS.p_min;
  const THETA_MAX = DEFAULT_PARAMS.theta_max;

  const SUBSYSTEMS = [
    { key: "sensory",       label: "感官",     shortLabel: "感官", dark: "#22D3EE", light: "#0891B2" },
    { key: "memory",        label: "记忆",     shortLabel: "记忆", dark: "#34D399", light: "#059669" },
    { key: "consciousness", label: "意识流",   shortLabel: "意识", dark: "#A78BFA", light: "#7C3AED" },
    { key: "intention",     label: "临时意图", shortLabel: "意图", dark: "#60A5FA", light: "#2563EB" },
    { key: "drive",         label: "长期倾向", shortLabel: "倾向", dark: "#FBBF24", light: "#D97706" },
    { key: "action",        label: "动作",     shortLabel: "动作", dark: "#FB7185", light: "#E11D48" },
  ];
  const SYS_MAP = Object.fromEntries(SUBSYSTEMS.map((s) => [s.key, s]));

  function isLightTheme() {
    return document.documentElement.classList.contains("light");
  }
  function sysColor(key) {
    const s = SYS_MAP[key];
    if (!s) return "#94A3B8";
    return isLightTheme() ? s.light : s.dark;
  }
  function hexToRgba(hex, alpha) {
    const clean = hex.replace("#", "");
    const num = parseInt(clean, 16);
    const r = (num >> 16) & 255;
    const g = (num >> 8) & 255;
    const b = num & 255;
    return `rgba(${r}, ${g}, ${b}, ${Math.max(0, Math.min(1, alpha)).toFixed(3)})`;
  }
  function escapeHtml(s) {
    return String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  }
  function formatSimClock(ms, withDay = true) {
    const day = Math.floor(ms / DAY_MS) + 1;
    const rem = ((ms % DAY_MS) + DAY_MS) % DAY_MS;
    const hh = String(Math.floor(rem / HOUR_MS)).padStart(2, "0");
    const mm = String(Math.floor((rem % HOUR_MS) / MIN_MS)).padStart(2, "0");
    const ss = String(Math.floor((rem % MIN_MS) / 1000)).padStart(2, "0");
    return withDay ? `Day ${day} ${hh}:${mm}:${ss}` : `${hh}:${mm}:${ss}`;
  }
  function formatDur(ms) {
    const s = Math.max(0, Math.round(ms / 1000));
    if (s < 60) return `${s}s`;
    const m = Math.floor(s / 60);
    if (m < 60) return `${m}m${s % 60 ? `${s % 60}s` : ""}`;
    const h = Math.floor(m / 60);
    return `${h}h${m % 60}m`;
  }

  // ---- 应用状态（严格区分 server head 与 client viewTime）----
  let mirror = null;
  let eventSource = null;
  let isLive = true;
  let viewTime = 0;
  let speed = 1;
  let tlWindow = 120000;
  let tlShowP = false;
  let isScrubbing = false;
  let userPausedAutoScroll = false;
  let activeTab = "logs";
  let suppressRipples = false;
  let isReplayingBacklog = false;

  // 真实时间动画层
  let cardDispPos = new Map();
  let barDisp = {};
  SUBSYSTEMS.forEach((s) => { barDisp[s.key] = { u: 0, p: 0 }; });
  let barCurveCache = null;
  let lastBarCurveRefreshReal = 0;
  let barLayout = null;
  let spotDisp = { x: 0, y: 0, intensity: 0.12, initialized: false };
  let ripples = [];
  let emitRipples = [];
  let nodeFlash = {};
  let lastStageDrawReal = performance.now();
  let lastTimelineDrawReal = 0;
  let lastRightRefreshReal = 0;
  let bannerExpireReal = 0;
  let logDomMap = new Map();
  let lastViewLogId = null;
  let inspectorExpanded = false;
  let activeLogEl = null;
  let selectedLogId = null;
  let selectedLogT = null;
  let pendingLogAutoScroll = false;

  // ---- DOM 引用 ----
  const modeBadge = document.getElementById("mode-badge");
  const connBadge = document.getElementById("conn-badge");
  const simClockEl = document.getElementById("sim-clock");
  const lagReadoutEl = document.getElementById("lag-readout");
  const btnLiveTop = document.getElementById("btn-live-top");
  const tcrossReadoutEl = document.getElementById("tcross-readout");
  const thetaReadoutEl = document.getElementById("theta-readout");
  const bcastCountEl = document.getElementById("bcast-count");
  const statusBannerEl = document.getElementById("status-banner");
  const stageSubtitleEl = document.getElementById("stage-subtitle");
  const focusCardEl = document.getElementById("focus-card");
  const snapshotAgeEl = document.getElementById("snapshot-age");
  const mindScrollEl = document.getElementById("mind-scroll");
  const autoScrollHintEl = document.getElementById("autoscroll-hint");
  const btnScrollBottomEl = document.getElementById("btn-scroll-bottom");
  const poolListEl = document.getElementById("pool-list");
  const underListEl = document.getElementById("undercurrent-list");
  const underCountEl = document.getElementById("under-count");
  const tabBadgeLogsEl = document.getElementById("tab-badge-logs");
  const tabBadgePoolEl = document.getElementById("tab-badge-pool");
  const tlPlayBtn = document.getElementById("tl-play-toggle");
  const tlTooltipEl = document.getElementById("tl-tooltip");
  const barTooltipEl = document.getElementById("bar-tooltip");
  const lblBackendEl = document.getElementById("lbl-backend");
  const lblMemoryEl = document.getElementById("lbl-memory");
  const profileBadgeEl = document.getElementById("profile-badge");
  const builtinTracksBar = document.getElementById("builtin-tracks-bar");
  const userTracksBar = document.getElementById("user-tracks-bar");
  const labAsideEl = document.getElementById("lab-aside");
  const btnExpandInspector = document.getElementById("btn-expand-inspector");

  const stageWrap = document.getElementById("stage-wrap");
  const stageCanvas = document.getElementById("stage-canvas");
  const sctx = stageCanvas.getContext("2d");
  let sw = 640, sh = 640;

  const barWrap = document.getElementById("bar-wrap");
  const barCanvas = document.getElementById("barchart-canvas");
  const bctx = barCanvas.getContext("2d");
  let bw = 480, bh = 300;

  const tlWrap = document.getElementById("timeline-wrap");
  const tlCanvas = document.getElementById("timeline-canvas");
  const tctx = tlCanvas.getContext("2d");
  let tw = 960, th = 220;

  function resizeCanvases() {
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    const sr = stageWrap.getBoundingClientRect();
    if (sr.width > 0 && sr.height > 0) {
      sw = Math.max(280, Math.floor(sr.width));
      sh = Math.max(300, Math.floor(sr.height));
      stageCanvas.width = Math.floor(sw * dpr);
      stageCanvas.height = Math.floor(sh * dpr);
      stageCanvas.style.width = sw + "px";
      stageCanvas.style.height = sh + "px";
      sctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    }

    if (!inspectorExpanded) {
      const br = barWrap.getBoundingClientRect();
      if (br.width > 0 && br.height > 0) {
        bw = Math.max(240, Math.floor(br.width));
        bh = Math.max(220, Math.floor(br.height));
        barCanvas.width = Math.floor(bw * dpr);
        barCanvas.height = Math.floor(bh * dpr);
        barCanvas.style.width = bw + "px";
        barCanvas.style.height = bh + "px";
        bctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      }
    }

    const tr = tlWrap.getBoundingClientRect();
    if (tr.width > 0 && tr.height > 0) {
      tw = Math.max(280, Math.floor(tr.width));
      th = Math.max(160, Math.floor(tr.height));
      tlCanvas.width = Math.floor(tw * dpr);
      tlCanvas.height = Math.floor(th * dpr);
      tlCanvas.style.width = tw + "px";
      tlCanvas.style.height = th + "px";
      tctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    }
  }

  const ro = new ResizeObserver(() => {
    resizeCanvases();
    invalidateBarCurveCache();
    if (!mirror) return;
    drawTimeline();
    drawBarChart(subsystemStats(viewTime), 0, performance.now());
  });
  ro.observe(stageWrap);
  ro.observe(barWrap);
  ro.observe(tlWrap);
  resizeCanvases();

  // ---- 后端命令 API ----
  async function sendCommand(payload) {
    try {
      const resp = await fetch("/api/command", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      const data = await resp.json();
      if (!data.ok && data.error) {
        setBanner(`操作失败：${data.error}`, 3500);
      }
      return data;
    } catch (err) {
      setBanner("无法连接内核服务", 3500);
      return { ok: false, error: String(err) };
    }
  }

  function applyStateMeta(state) {
    if (!state) return;
    if (lblBackendEl && state.backend_label) lblBackendEl.textContent = state.backend_label;
    if (lblMemoryEl && state.memory_label) lblMemoryEl.textContent = state.memory_label;
    if (profileBadgeEl) {
      if (state.profile_name) {
        profileBadgeEl.textContent = `env: ${state.profile_name}`;
        profileBadgeEl.classList.remove("hidden");
      } else {
        profileBadgeEl.textContent = "";
        profileBadgeEl.classList.add("hidden");
      }
    }
    if (Number.isFinite(Number(state.speed))) {
      speed = Number(state.speed);
      updateSpeedButtons();
    }
    if (state.params) {
      const uf = document.getElementById("slider-ufloor");
      const bt = document.getElementById("slider-beta");
      if (uf && Number.isFinite(Number(state.params.u_floor))) {
        uf.value = String(state.params.u_floor);
        document.getElementById("val-ufloor").textContent = Number(state.params.u_floor).toFixed(2);
      }
      if (bt && Number.isFinite(Number(state.params.beta))) {
        bt.value = String(state.params.beta);
        document.getElementById("val-beta").textContent = Number(state.params.beta).toFixed(2);
      }
    }
    const envChk = document.getElementById("toggle-env");
    if (envChk && typeof state.env_random_enabled === "boolean") {
      envChk.checked = state.env_random_enabled;
    }
    if (Array.isArray(state.builtin_tracks) && builtinTracksBar) {
      builtinTracksBar.innerHTML = "";
      state.builtin_tracks.forEach((tr) => {
        const btn = document.createElement("button");
        btn.className = "px-2.5 py-1 rounded-md text-xs font-medium bg-[var(--secondary)] text-[var(--secondary-foreground)] border border-[var(--border)] hover:opacity-85 whitespace-nowrap";
        btn.textContent = `▶ ${tr.name}`;
        btn.title = tr.description || tr.name;
        btn.addEventListener("click", () => loadBuiltinTrack(tr.id, tr.name));
        builtinTracksBar.appendChild(btn);
      });
    }
  }

  function loadBuiltinTrack(id, label) {
    ensureLiveForMutation("加载轨道");
    sendCommand({ cmd: "load_builtin_track", name: id }).then((res) => {
      if (res && res.ok) setBanner(`已加载轨道：${res.name || label}`, 2800);
    });
  }

  async function refreshUserTracks() {
    if (!userTracksBar) return;
    try {
      const resp = await fetch("/api/tracks");
      const data = await resp.json();
      userTracksBar.innerHTML = "";
      if (!Array.isArray(data.user) || data.user.length === 0) return;
      const lbl = document.createElement("span");
      lbl.className = "text-[var(--muted-foreground)] whitespace-nowrap";
      lbl.textContent = "我的轨道：";
      userTracksBar.appendChild(lbl);
      data.user.forEach((tr) => {
        const btn = document.createElement("button");
        btn.className = "px-2 py-0.5 rounded-md text-xs border border-[var(--border)] bg-[var(--content)] text-[var(--foreground)] hover:opacity-85 whitespace-nowrap";
        btn.textContent = `▶ ${tr.name}`;
        btn.title = tr.description || tr.name;
        btn.addEventListener("click", async () => {
          ensureLiveForMutation("加载用户轨道");
          const tResp = await fetch(`/api/tracks/user/${encodeURIComponent(tr.id)}`);
          if (!tResp.ok) { setBanner("读取用户轨道失败", 2800); return; }
          const tData = await tResp.json();
          const res = await sendCommand({ cmd: "load_track", track: tData });
          if (res && res.ok) setBanner(`已加载轨道：${res.name || tr.name}`, 2800);
        });
        userTracksBar.appendChild(btn);
      });
    } catch {}
  }

  function openTrackEditor() {
    window.open("/editor", "m-agent-track-editor", "width=1360,height=880");
  }

  // ---- 子系统聚合统计（严格按 viewTime 求值）----
  function subsystemStats(t) {
    const bySys = {};
    SUBSYSTEMS.forEach((s) => {
      bySys[s.key] = { uMax: 0, pMax: 0, n: 0, sumPShort: 0, topSig: null };
    });
    const params = mirror.paramsAt(t);
    const theta = mirror.calcTheta(t);
    let totalSumPShort = 0;

    for (let i = 0; i < mirror.allSignals.length; i++) {
      const s = mirror.allSignals[i];
      if (!mirror.aliveAt(s, t)) continue;
      const p = mirror.calcP(s, t);
      const u = mirror.calcU(s, t);
      const st = bySys[s.sys];
      if (!st) continue;
      st.n += 1;
      if (p > st.pMax) st.pMax = p;
      if (p > params.p_min) {
        st.sumPShort += p;
        totalSumPShort += p;
      }
      if (u > st.uMax || (u === st.uMax && (!st.topSig || p > mirror.calcP(st.topSig, t)))) {
        st.uMax = u;
        st.topSig = s;
      }
    }

    const thetaRaw = params.u_floor + params.beta * totalSumPShort;
    return { theta, thetaRaw, params, totalSumPShort, bySys };
  }

  function invalidateBarCurveCache() {
    barCurveCache = null;
  }

  function ensureBarCurveCache(vt, nowReal) {
    const winMs = 30000;
    if (
      barCurveCache &&
      barCurveCache.vt === vt &&
      barCurveCache.head === mirror.head &&
      nowReal - lastBarCurveRefreshReal < 100
    ) {
      return barCurveCache;
    }
    if (barCurveCache && nowReal - lastBarCurveRefreshReal < 100 && Math.abs(vt - barCurveCache.vt) < 250) {
      return barCurveCache;
    }

    const N = 90;
    const ws = vt - winMs;
    const s0 = mirror.sessionStart;
    const dt = winMs / (N - 1);
    const ts = new Array(N);
    const thetaArr = new Array(N);
    const bySys = {};
    SUBSYSTEMS.forEach((s) => { bySys[s.key] = new Array(N).fill(null); });

    const overlapAll = [];
    for (let i = 0; i < mirror.allSignals.length; i++) {
      const s = mirror.allSignals[i];
      const endT = s.removedAt !== null ? s.removedAt : mirror.head;
      if (endT < Math.max(ws, s0) || s.createdAt > vt) continue;
      overlapAll.push(s);
    }

    for (let k = 0; k < N; k++) {
      const tk = ws + k * dt;
      ts[k] = tk;
      if (tk < s0) {
        thetaArr[k] = null;
        continue;
      }
      const pr = mirror.paramsAt(tk);
      let sumP = 0;
      SUBSYSTEMS.forEach((sub) => { bySys[sub.key][k] = 0; });
      for (let i = 0; i < overlapAll.length; i++) {
        const s = overlapAll[i];
        if (!mirror.rawAliveAt(s, tk)) continue;
        const ver = mirror.stateAt(s, tk);
        if (!ver) continue;
        const p = mirror.evalPresence(ver, tk);
        if (p > pr.p_min) sumP += p;
        const u = mirror.evalUrgency(ver, tk);
        if (bySys[s.sys] && u > bySys[s.sys][k]) bySys[s.sys][k] = u;
      }
      thetaArr[k] = Math.min(pr.theta_max, pr.u_floor + pr.beta * sumP);
    }

    barCurveCache = { vt, head: mirror.head, ws, we: vt, ts, theta: thetaArr, bySys };
    lastBarCurveRefreshReal = nowReal;
    return barCurveCache;
  }

  // ---- 几何辅助 ----
  function getStageGeo() {
    const cx = sw / 2;
    const cy = sh / 2 + 8;
    const m = Math.min(sw, sh - 24);
    const R_node = 0.43 * m;
    const R_out = 0.35 * m;
    const R_in = 0.06 * m;
    const radiusOf = (u) => R_out - Math.max(0, Math.min(1, u)) * (R_out - R_in);
    const nodes = {};
    SUBSYSTEMS.forEach((s, idx) => {
      const ang = -Math.PI / 2 + (idx * Math.PI * 2) / 6;
      nodes[s.key] = {
        x: cx + Math.cos(ang) * R_node,
        y: cy + Math.sin(ang) * R_node,
        ang,
        color: sysColor(s.key),
        label: s.label,
      };
    });
    return { cx, cy, m, R_node, R_out, R_in, radiusOf, nodes, lampX: cx, lampY: 18 };
  }

  function spawnBroadcastRipple(bRec) {
    const geo = getStageGeo();
    const originR = geo.radiusOf(bRec.theta);
    const ox = geo.cx + Math.cos(bRec.originAngle) * originR;
    const oy = geo.cy + Math.sin(bRec.originAngle) * originR;
    let maxDist = 0;
    SUBSYSTEMS.forEach((s) => {
      const n = geo.nodes[s.key];
      const d = Math.hypot(n.x - ox, n.y - oy);
      if (d > maxDist) maxDist = d;
    });
    const nowReal = performance.now();
    ripples.push({
      bNum: bRec.n,
      startReal: nowReal,
      ox,
      oy,
      color: sysColor(bRec.sys),
      maxR: maxDist + 40,
      hitNodes: new Set(),
    });
    if (ripples.length > 16) ripples.shift();
    nodeFlash[bRec.sys] = { startReal: nowReal, type: "fire" };
  }

  function spawnEmitRipple(sig) {
    const geo = getStageGeo();
    const n = geo.nodes[sig.sys];
    if (!n) return;
    emitRipples.push({ startReal: performance.now(), x: n.x, y: n.y, color: sysColor(sig.sys) });
    if (emitRipples.length > 24) emitRipples.shift();
  }

  // ---- 初始化 / 重置镜像 ----
  function resetView(newStartMs) {
    cardDispPos.clear();
    SUBSYSTEMS.forEach((s) => { barDisp[s.key] = { u: 0, p: 0 }; });
    invalidateBarCurveCache();
    spotDisp = { x: 0, y: 0, intensity: 0.12, initialized: false };
    ripples = [];
    emitRipples = [];
    nodeFlash = {};
    logDomMap.clear();
    mindScrollEl.innerHTML = "";
    activeLogEl = null;
    selectedLogId = null;
    selectedLogT = null;
    pendingLogAutoScroll = false;
    setAutoScrollPaused(false);
    isLive = true;
    lastViewLogId = null;

    if (!mirror) {
      mirror = createMirror({
        startMs: newStartMs,
        onLog: (rec) => appendLogDom(rec),
        onBroadcast: (bRec) => {
          if (!isReplayingBacklog && !suppressRipples && isLive) spawnBroadcastRipple(bRec);
        },
        onSignal: (sig) => {
          if (!isReplayingBacklog && !suppressRipples && isLive) spawnEmitRipple(sig);
        },
      });
    } else {
      mirror.reset(newStartMs);
    }
    viewTime = mirror.head;
    if (tabBadgeLogsEl) tabBadgeLogsEl.textContent = "0";
    updateSpeedButtons();
    updateTimelineWinButtons();
    updateTabButtons();
    syncAllPanels();
    drawTimeline();
    drawBarChart(subsystemStats(viewTime), 0, performance.now());
  }

  function connectSSE() {
    if (eventSource) {
      eventSource.close();
      eventSource = null;
    }
    connBadge.textContent = "连接中…";
    connBadge.className = "inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-xs font-medium border border-[var(--warning)] text-[var(--warning)] bg-[var(--content)]";

    eventSource = new EventSource("/api/events");
    eventSource.onopen = () => {
      connBadge.textContent = "已连接内核";
      connBadge.className = "inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-xs font-medium border border-[var(--success)] text-[var(--success)] bg-[var(--content)]";
    };
    eventSource.onerror = () => {
      connBadge.textContent = "连接断开·重连中";
      connBadge.className = "inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-xs font-medium border border-[var(--error)] text-[var(--error)] bg-[var(--content)]";
    };
    eventSource.onmessage = (ev) => {
      let msg;
      try { msg = JSON.parse(ev.data); } catch { return; }
      if (!msg || typeof msg !== "object") return;

      if (msg.type === "hello") {
        isReplayingBacklog = true;
        resetView(msg.state ? msg.state.start_ms : undefined);
        applyStateMeta(msg.state);
        if (msg.state && Number.isFinite(Number(msg.state.now_ms))) {
          mirror.updateClock(msg.state);
          viewTime = mirror.head;
        }
        isReplayingBacklog = false;
      } else if (msg.type === "session_reset") {
        isReplayingBacklog = true;
        resetView(msg.state ? msg.state.start_ms : undefined);
        applyStateMeta(msg.state);
        isReplayingBacklog = false;
        setBanner("会话已重置", 2500);
      } else if (msg.type === "trace" && msg.record) {
        mirror.ingest(msg.record);
        if (isLive) {
          viewTime = mirror.head;
        }
        invalidateBarCurveCache();
      } else if (msg.type === "clock") {
        mirror.updateClock(msg);
        speed = mirror.speed;
        updateSpeedButtons();
        if (isLive) {
          viewTime = mirror.head;
        }
      }
    };
  }

  function setBanner(msg, durMs = 4000) {
    if (!msg) {
      statusBannerEl.classList.add("hidden");
      statusBannerEl.textContent = "";
      bannerExpireReal = 0;
    } else {
      statusBannerEl.textContent = msg;
      statusBannerEl.classList.remove("hidden");
      bannerExpireReal = performance.now() + durMs;
    }
  }

  function enterReplay(targetT, triggerRippleFor = null) {
    const clamped = Math.max(mirror.sessionStart, Math.min(mirror.head, targetT));
    isLive = false;
    viewTime = clamped;
    if (triggerRippleFor) {
      ripples = ripples.filter((r) => r.bNum !== triggerRippleFor.n);
      spawnBroadcastRipple(triggerRippleFor);
    }
    invalidateBarCurveCache();
    syncAllPanels();
    drawTimeline();
    drawBarChart(subsystemStats(viewTime), 0, performance.now());
  }

  function goLive() {
    isLive = true;
    viewTime = mirror.head;
    lastViewLogId = null;
    selectedLogId = null;
    selectedLogT = null;
    setAutoScrollPaused(false);
    invalidateBarCurveCache();
    syncAllPanels();
    drawTimeline();
    drawBarChart(subsystemStats(viewTime), 0, performance.now());
  }

  // ---- 心智长卷 DOM ----
  function setAutoScrollPaused(paused) {
    userPausedAutoScroll = Boolean(paused);
    autoScrollHintEl.classList.toggle("hidden", userPausedAutoScroll);
    btnScrollBottomEl.classList.toggle("hidden", !userPausedAutoScroll);
  }
  function scrollMindToBottom() {
    mindScrollEl.scrollTop = mindScrollEl.scrollHeight;
  }

  function appendLogDom(rec) {
    const div = document.createElement("div");
    div.dataset.t = String(rec.t);
    div.dataset.id = rec.id;
    if (rec.sigId) div.dataset.sigId = rec.sigId;
    div.dataset.type = rec.type;
    div.className = "rounded-lg px-2 py-1 border border-transparent cursor-pointer hover:border-[var(--border)] transition-colors";
    const ts = `<span class="font-mono text-[var(--muted-foreground)] tabular-nums mr-1.5">${formatSimClock(rec.t, false)}</span>`;
    const col = rec.sys ? sysColor(rec.sys) : "var(--muted-foreground)";

    if (rec.type === "external") {
      div.className += " bg-[var(--content)] border-[var(--border)]";
      div.innerHTML = `${ts}<span class="font-semibold" style="color:${col}">外部 · ${escapeHtml(rec.meta || "输入")}</span> <span class="text-[var(--foreground)]">${escapeHtml(rec.text)}</span>`;
    } else if (rec.type === "broadcast") {
      div.className += " border-y border-[var(--border)] text-[var(--muted-foreground)]";
      div.innerHTML = `${ts}<span class="font-medium" style="color:${col}">⟡ 广播 #${rec.meta.n}</span> · ${escapeHtml(SYS_MAP[rec.sys]?.label || rec.sys)} · <span class="font-mono tabular-nums">U=${rec.meta.u.toFixed(2)} · Θ=${rec.meta.theta.toFixed(2)}</span>`;
    } else if (rec.type === "thought") {
      div.className += " text-[var(--muted-foreground)] italic pl-2.5 border-l-2";
      div.style.borderLeftColor = hexToRgba(sysColor("consciousness"), 0.55);
      div.innerHTML = `${ts}<span class="not-italic font-medium mr-1" style="color:${sysColor("consciousness")}">&lt;thought&gt;</span><span class="log-body">${escapeHtml(rec.text)}</span><span class="faded-tag hidden ml-1.5 not-italic px-1.5 py-0.5 rounded bg-[var(--content)] border border-[var(--border)] text-[var(--muted-foreground)]">已滑出意识视野</span>`;
    } else if (rec.type === "volition") {
      div.className += " font-semibold text-[var(--foreground)] pl-2.5 bg-[var(--content)] border-l-4";
      div.style.borderLeftColor = sysColor("consciousness");
      div.innerHTML = `${ts}<span class="font-mono mr-1" style="color:${sysColor("consciousness")}">&lt;volition&gt;</span><span class="log-body">${escapeHtml(rec.text)}</span><span class="faded-tag hidden ml-1.5 font-normal px-1.5 py-0.5 rounded bg-[var(--card)] border border-[var(--border)] text-[var(--muted-foreground)]">已滑出意识视野</span>`;
    } else if (rec.type === "memory") {
      div.className += " pl-2.5 border-l-2";
      div.style.borderLeftColor = sysColor("memory");
      div.innerHTML = `${ts}<span class="font-medium mr-1" style="color:${sysColor("memory")}">记忆回声</span><span class="log-body text-[var(--foreground)]">${escapeHtml(rec.text)}</span><span class="faded-tag hidden ml-1.5 px-1.5 py-0.5 rounded bg-[var(--content)] border border-[var(--border)] text-[var(--muted-foreground)]">已滑出意识视野</span>`;
    } else if (rec.type === "action") {
      div.className += " pl-2.5 border-l-2 bg-[var(--content)]";
      div.style.borderLeftColor = sysColor("action");
      div.innerHTML = `${ts}<span class="font-medium" style="color:${sysColor("action")}">${escapeHtml(rec.text)}</span>`;
    } else if (rec.type === "meta") {
      div.className += " pl-2.5 border-l-2";
      div.style.borderLeftColor = col;
      div.innerHTML = `${ts}<span class="font-medium mr-1" style="color:${col}">${escapeHtml(rec.meta || "状态")}</span><span class="text-[var(--foreground)]">${escapeHtml(rec.text)}</span>`;
    } else {
      div.className += " text-[var(--muted-foreground)]";
      div.innerHTML = `${ts}${escapeHtml(rec.text)}`;
    }

    div._bodyEl = div.querySelector(".log-body");
    div._tagEl = div.querySelector(".faded-tag");
    div._faded = false;
    div._future = false;

    div.addEventListener("click", () => {
      selectedLogId = rec.id;
      selectedLogT = rec.t;
      const bMatch = rec.type === "broadcast" ? mirror.broadcasts.find((b) => b.n === rec.meta?.n) : null;
      enterReplay(rec.t, bMatch);
    });

    logDomMap.set(rec.id, div);
    if (!isLive && rec.t > viewTime) {
      div._future = true;
      div.classList.add("log-future");
    }
    mindScrollEl.appendChild(div);
    if (tabBadgeLogsEl) tabBadgeLogsEl.textContent = String(logDomMap.size);
    if (isLive && !userPausedAutoScroll && activeTab === "logs") {
      pendingLogAutoScroll = true;
    }
  }

  function scrollLogElIntoContainer(el) {
    if (!el || activeTab !== "logs") return;
    const top = el.offsetTop;
    const bottom = top + el.offsetHeight;
    const viewTop = mindScrollEl.scrollTop;
    const viewBot = viewTop + mindScrollEl.clientHeight;
    if (top < viewTop + 4) {
      mindScrollEl.scrollTop = Math.max(0, top - 8);
    } else if (bottom > viewBot - 4) {
      mindScrollEl.scrollTop = Math.max(0, bottom - mindScrollEl.clientHeight + 8);
    }
  }

  function syncLogView() {
    const vt = viewTime;
    if (isLive || (selectedLogT !== null && selectedLogT !== vt)) {
      selectedLogId = null;
      selectedLogT = null;
    }

    let nearestEl = null;
    let nearestId = null;

    for (let i = 0; i < mirror.logs.length; i++) {
      const rec = mirror.logs[i];
      const el = logDomMap.get(rec.id);
      if (!el) continue;
      const isFuture = !isLive && rec.t > vt;
      if (el._future !== isFuture) {
        el._future = isFuture;
        el.classList.toggle("log-future", isFuture);
      }
      if (!isFuture) {
        nearestEl = el;
        nearestId = rec.id;
      }
      if (rec.sigId && (rec.type === "thought" || rec.type === "volition" || rec.type === "memory")) {
        const sig = mirror.getSignalById(rec.sigId);
        const gone = Boolean(sig && ((sig.removedAt !== null && sig.removedAt <= vt) || !mirror.inStageAt(sig, vt)));
        if (el._faded !== gone) {
          el._faded = gone;
          if (el._bodyEl) el._bodyEl.classList.toggle("stage-faded", gone);
          if (el._tagEl) el._tagEl.classList.toggle("hidden", !gone);
        }
      }
    }

    if (!isLive && selectedLogId && selectedLogT === vt && logDomMap.has(selectedLogId)) {
      nearestEl = logDomMap.get(selectedLogId);
      nearestId = selectedLogId;
    }

    if (tabBadgeLogsEl) tabBadgeLogsEl.textContent = String(logDomMap.size);

    const nextActiveEl = !isLive && nearestEl ? nearestEl : null;
    if (activeLogEl !== nextActiveEl) {
      if (activeLogEl) activeLogEl.classList.remove("log-active");
      activeLogEl = nextActiveEl;
      if (activeLogEl) activeLogEl.classList.add("log-active");
    }

    if (activeTab !== "logs") return;

    if (!isLive && nearestEl) {
      if (nearestId !== lastViewLogId) {
        lastViewLogId = nearestId;
        scrollLogElIntoContainer(nearestEl);
      }
    } else if (isLive && !userPausedAutoScroll) {
      pendingLogAutoScroll = false;
      scrollMindToBottom();
    }
  }

  mindScrollEl.addEventListener("wheel", (e) => {
    if (isLive && e.deltaY < 0) {
      setAutoScrollPaused(true);
    }
  }, { passive: true });

  mindScrollEl.addEventListener("scroll", () => {
    if (!isLive) return;
    const dist = mindScrollEl.scrollHeight - mindScrollEl.scrollTop - mindScrollEl.clientHeight;
    if (dist <= 24) {
      setAutoScrollPaused(false);
    } else if (!pendingLogAutoScroll && dist > 48) {
      setAutoScrollPaused(true);
    }
  });
  btnScrollBottomEl.addEventListener("click", () => {
    scrollMindToBottom();
    setAutoScrollPaused(false);
  });

  // ---- 右侧面板（全部按 viewTime 求值）----
  function syncHeader() {
    simClockEl.textContent = formatSimClock(viewTime);
    if (isLive) {
      modeBadge.textContent = "● 实时";
      modeBadge.className = "inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-xs font-medium border border-[var(--success)] text-[var(--success)] bg-[var(--content)]";
      lagReadoutEl.classList.add("hidden");
      btnLiveTop.classList.add("hidden");
    } else {
      modeBadge.textContent = "◉ 回看";
      modeBadge.className = "inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-xs font-medium border border-[var(--warning)] text-[var(--warning)] bg-[var(--content)]";
      lagReadoutEl.textContent = `落后实时 ${formatDur(mirror.head - viewTime)}`;
      lagReadoutEl.classList.remove("hidden");
      btnLiveTop.classList.remove("hidden");
    }
    thetaReadoutEl.textContent = mirror.calcTheta(viewTime).toFixed(3);
    bcastCountEl.textContent = String(mirror.broadcasts.length);
    const aliveCount = mirror.allSignals.reduce((acc, s) => acc + (mirror.inStageAt(s, viewTime) ? 1 : 0), 0);
    stageSubtitleEl.textContent = `在场 ${aliveCount} · 外圈 U=0 → 内圈 U=1`;
    tlPlayBtn.textContent = speed === 0 ? "▶ 播放" : "⏸ 暂停";

    if (!isLive) {
      tcrossReadoutEl.textContent = "回看中（回到实时查看）";
    } else if (mirror.nextWakeMs !== null) {
      tcrossReadoutEl.textContent = `${formatSimClock(mirror.nextWakeMs, false)}（越线唤醒）`;
    } else if (mirror.nextEventMs !== null) {
      tcrossReadoutEl.textContent = `${formatSimClock(mirror.nextEventMs, false)}（排期任务）`;
    } else {
      tcrossReadoutEl.textContent = "无（IDLE_SLEEP）";
    }
  }

  function syncFocusSnapshot() {
    const vt = viewTime;
    const b = mirror.lastBroadcastAt(vt);
    if (!b) {
      snapshotAgeEl.textContent = "—";
      focusCardEl.innerHTML = `<p class="text-[var(--muted-foreground)]">尚无广播（发送对话或加载演示轨道试试）</p>`;
      return;
    }
    snapshotAgeEl.textContent = `距今 ${formatDur(vt - b.t)}`;
    const col = sysColor(b.sys);
    const itemsHtml = b.stageIds
      .map((id) => {
        const s = mirror.getSignalById(id);
        if (!s) return "";
        const pAtB = mirror.calcP(s, b.t);
        const stillAlive = mirror.inStageAt(s, vt);
        return `
          <div class="flex items-center justify-between gap-2 text-xs py-0.5">
            <span class="flex items-center gap-1.5 min-w-0">
              <span class="w-2 h-2 rounded-full shrink-0" style="background:${sysColor(s.sys)}"></span>
              <span class="truncate text-[var(--foreground)] ${stillAlive ? "" : "opacity-45 line-through"}">${escapeHtml(s.text)}</span>
            </span>
            <span class="font-mono tabular-nums text-[var(--muted-foreground)] whitespace-nowrap">
              P=${pAtB.toFixed(2)}${stillAlive ? " · 在场" : ""}
            </span>
          </div>`;
      })
      .join("");

    focusCardEl.innerHTML = `
      <div class="rounded-lg border border-[var(--border)] bg-[var(--content)] p-2 space-y-1">
        <div class="flex items-center justify-between gap-2">
          <span class="flex items-center gap-1.5 font-semibold text-[var(--foreground)] min-w-0">
            <span class="w-2.5 h-2.5 rounded-full shrink-0" style="background:${col}"></span>
            <span class="truncate">#${b.n} · ${escapeHtml(SYS_MAP[b.sys]?.label || b.sys)}</span>
          </span>
          <span class="font-mono tabular-nums text-[var(--muted-foreground)] whitespace-nowrap">U=${b.u.toFixed(2)} · Θ=${b.theta.toFixed(2)}</span>
        </div>
        <div class="text-[var(--foreground)]">${escapeHtml(b.text)}</div>
      </div>
      <div class="space-y-0.5 pr-1">
        ${itemsHtml || `<p class="text-[var(--muted-foreground)]">快照为空</p>`}
      </div>`;
  }

  function syncInspector() {
    const vt = viewTime;
    const theta = mirror.calcTheta(vt);

    const pool = mirror.allSignals.filter(
      (s) => (s.kind === "intention" || s.kind === "drive") && mirror.aliveAt(s, vt)
    );
    if (pool.length === 0) {
      poolListEl.innerHTML = `<p class="text-[var(--muted-foreground)]">此时刻无活跃临时意图或长期倾向</p>`;
    } else {
      poolListEl.innerHTML = "";
      for (const s of pool) {
        const kap = mirror.calcKappa(s, vt);
        const p = mirror.calcP(s, vt);
        const u = mirror.calcU(s, vt);
        const ratio = Math.min(100, Math.round((u / Math.max(0.001, theta)) * 100));
        const col = sysColor(s.sys);
        const row = document.createElement("div");
        row.className = "border border-[var(--border)] rounded-lg p-2 bg-[var(--content)] space-y-1";
        row.innerHTML = `
          <div class="flex items-center justify-between gap-2">
            <span class="flex items-center gap-1.5 min-w-0">
              <span class="w-2.5 h-2.5 rounded-full shrink-0" style="background:${col}"></span>
              <span class="font-medium text-[var(--foreground)] truncate">${escapeHtml(s.text)}</span>
            </span>
            <span class="text-[var(--muted-foreground)] whitespace-nowrap">${s.kind === "drive" ? "长期" : "临时"}</span>
          </div>
          <div class="flex items-center justify-between font-mono tabular-nums text-[var(--muted-foreground)]">
            <span>κ=${kap.toFixed(2)} · P=${p.toFixed(2)} · U=${u.toFixed(3)}</span>
            <span>${ratio}% Θ</span>
          </div>
          <div class="w-full h-1.5 rounded-full bg-[var(--card)] overflow-hidden">
            <div class="h-full rounded-full" style="width:${ratio}%;background:${col}"></div>
          </div>`;

        const btns = document.createElement("div");
        btns.className = "flex justify-end gap-1.5 pt-0.5";
        if (s.kind === "intention") {
          const bProg = document.createElement("button");
          bProg.className = "px-2 py-0.5 rounded border border-[var(--border)] bg-[var(--card)] text-[var(--foreground)] hover:opacity-85";
          bProg.textContent = "推进";
          bProg.addEventListener("click", () => {
            ensureLiveForMutation("推进任务");
            sendCommand({ cmd: "refresh_intention", signal_id: s.id });
          });
          btns.appendChild(bProg);
        }
        const bDone = document.createElement("button");
        bDone.className = "px-2 py-0.5 rounded border border-[var(--success)] text-[var(--success)] bg-[var(--card)] hover:opacity-85";
        bDone.textContent = "闭合";
        bDone.addEventListener("click", () => {
          ensureLiveForMutation("闭合信号");
          sendCommand({ cmd: "close_signal", signal_id: s.id });
        });
        btns.appendChild(bDone);
        row.appendChild(btns);
        poolListEl.appendChild(row);
      }
    }

    const under = mirror.allSignals
      .filter((s) => mirror.aliveAt(s, vt))
      .map((s) => ({ s, u: mirror.calcU(s, vt) }))
      .filter((x) => x.u > 0.5 * theta && x.u <= theta)
      .sort((a, b) => b.u - a.u);

    underCountEl.textContent = String(under.length);
    if (tabBadgePoolEl) tabBadgePoolEl.textContent = String(under.length);
    underListEl.innerHTML =
      under.length === 0
        ? `<p class="text-[var(--muted-foreground)]">此刻无接近门槛的被压制信号</p>`
        : under
            .map(
              ({ s, u }) => `
            <div class="flex items-center justify-between gap-2 px-2 py-1 rounded bg-[var(--content)] border border-[var(--border)]">
              <span class="flex items-center gap-1.5 min-w-0">
                <span class="w-2 h-2 rounded-full shrink-0" style="background:${sysColor(s.sys)}"></span>
                <span class="truncate text-[var(--foreground)]">${escapeHtml(s.text)}</span>
              </span>
              <span class="font-mono tabular-nums text-[var(--muted-foreground)] whitespace-nowrap">U=${u.toFixed(3)}</span>
            </div>`
            )
            .join("");
  }

  function syncAllPanels() {
    syncHeader();
    syncFocusSnapshot();
    syncLogView();
    syncInspector();
  }

  // ---- 2D 舞台渲染（v3：移动聚光灯 + 点火点涟漪 + 内容卡片 + 节点 U/P 徽章）----
  function roundRect(c, x, y, w, h, r) {
    const rr = Math.min(r, w / 2, h / 2);
    c.beginPath();
    c.moveTo(x + rr, y);
    c.arcTo(x + w, y, x + w, y + h, rr);
    c.arcTo(x + w, y + h, x, y + h, rr);
    c.arcTo(x, y + h, x, y, rr);
    c.arcTo(x, y, x + w, y, rr);
    c.closePath();
  }

  function drawWaveBand(ox, oy, rad, bandW, color, alpha) {
    if (rad <= 1 || alpha <= 0.005) return;
    const rIn = Math.max(0.5, rad - bandW);
    const rOut = rad + bandW * 0.45;
    const g = sctx.createRadialGradient(ox, oy, rIn, ox, oy, rOut);
    g.addColorStop(0, hexToRgba(color, 0));
    g.addColorStop(0.68, hexToRgba(color, alpha * 0.85));
    g.addColorStop(0.82, hexToRgba(color, alpha));
    g.addColorStop(1, hexToRgba(color, 0));
    sctx.save();
    sctx.fillStyle = g;
    sctx.beginPath();
    sctx.arc(ox, oy, rOut, 0, Math.PI * 2);
    sctx.arc(ox, oy, rIn, 0, Math.PI * 2, true);
    sctx.fill();
    sctx.restore();
  }

  function drawStage(nowReal, dtRealSec, stats) {
    const light = isLightTheme();
    const geo = getStageGeo();
    const { cx, cy, R_out, R_in, radiusOf, nodes, lampX, lampY } = geo;
    const vt = viewTime;
    const theta = stats ? stats.theta : mirror.calcTheta(vt);

    const bg = sctx.createRadialGradient(cx, cy, R_in, cx, cy, Math.max(sw, sh) * 0.72);
    if (light) {
      bg.addColorStop(0, "#FFFFFF");
      bg.addColorStop(0.55, "#F1F5F9");
      bg.addColorStop(1, "#E2E8F0");
    } else {
      bg.addColorStop(0, "#10172A");
      bg.addColorStop(0.6, "#080C18");
      bg.addColorStop(1, "#04060E");
    }
    sctx.fillStyle = bg;
    sctx.fillRect(0, 0, sw, sh);

    sctx.save();
    const floorGrad = sctx.createRadialGradient(cx, cy, 4, cx, cy, R_out * 1.15);
    floorGrad.addColorStop(0, light ? "rgba(15,23,42,0.03)" : "rgba(148,163,184,0.06)");
    floorGrad.addColorStop(1, "rgba(0,0,0,0)");
    sctx.fillStyle = floorGrad;
    sctx.beginPath();
    sctx.arc(cx, cy, R_out * 1.15, 0, Math.PI * 2);
    sctx.fill();

    sctx.strokeStyle = light ? "rgba(15,23,42,0.07)" : "rgba(148,163,184,0.09)";
    sctx.lineWidth = 1;
    for (const uTick of [0, 0.25, 0.5, 0.75]) {
      sctx.beginPath();
      sctx.arc(cx, cy, radiusOf(uTick), 0, Math.PI * 2);
      sctx.stroke();
    }
    sctx.restore();

    const activeList = mirror.allSignals
      .filter((s) => mirror.aliveAt(s, vt))
      .map((s) => ({ s, p: mirror.calcP(s, vt), u: mirror.calcU(s, vt) }))
      .sort((a, b) => b.p - a.p)
      .slice(0, 14);

    let zeroIdx = 0;
    const targetMap = new Map();
    const kSmooth = 1 - Math.exp(-Math.max(0.001, dtRealSec) / 0.18);

    activeList.forEach(({ s, p, u }) => {
      let rr = radiusOf(u);
      if (u < 0.03) {
        rr = Math.min(geo.R_node - 24, rr + (zeroIdx % 3) * 14);
        zeroIdx++;
      }
      const tx = cx + Math.cos(s.angle) * rr;
      const ty = cy + Math.sin(s.angle) * rr;
      targetMap.set(s.id, { tx, ty, p, u, s });

      let disp = cardDispPos.get(s.id);
      if (!disp) {
        const parentNode = nodes[s.sys];
        disp = { x: parentNode ? parentNode.x : cx, y: parentNode ? parentNode.y : cy, hitBright: 0 };
        cardDispPos.set(s.id, disp);
      }
      disp.x += (tx - disp.x) * kSmooth;
      disp.y += (ty - disp.y) * kSmooth;
      disp.hitBright = Math.max(0, disp.hitBright - dtRealSec * 2.2);
    });

    for (const id of cardDispPos.keys()) {
      if (!targetMap.has(id)) cardDispPos.delete(id);
    }

    // 门槛环 Θ
    const R_theta = radiusOf(theta);
    const breathe = 0.5 + 0.5 * Math.sin(nowReal * 0.0024);
    const thetaCol = light ? "#0F172A" : "#E2E8F0";

    sctx.save();
    sctx.setLineDash([7, 6]);
    sctx.strokeStyle = hexToRgba(thetaCol, 0.42 + 0.24 * breathe);
    sctx.lineWidth = 1.5 + 0.65 * breathe;
    sctx.shadowColor = hexToRgba(light ? "#0284C7" : "#38BDF8", 0.22 + 0.18 * breathe);
    sctx.shadowBlur = 9 + 5 * breathe;
    sctx.beginPath();
    sctx.arc(cx, cy, R_theta, 0, Math.PI * 2);
    sctx.stroke();
    sctx.setLineDash([]);
    sctx.restore();

    sctx.save();
    sctx.font = "600 12px ui-monospace, SFMono-Regular, Menlo, monospace";
    const tLabel = `Θ = ${theta.toFixed(2)}`;
    const tlw = sctx.measureText(tLabel).width;
    const tlx = cx + Math.cos(Math.PI * 0.26) * R_theta;
    const tly = cy + Math.sin(Math.PI * 0.26) * R_theta;
    sctx.fillStyle = light ? "rgba(255,255,255,0.88)" : "rgba(10,14,28,0.85)";
    sctx.fillRect(tlx - 4, tly - 9, tlw + 8, 18);
    sctx.fillStyle = thetaCol;
    sctx.textAlign = "left";
    sctx.textBaseline = "middle";
    sctx.fillText(tLabel, tlx, tly);
    sctx.restore();

    for (let i = emitRipples.length - 1; i >= 0; i--) {
      const er = emitRipples[i];
      const age = (nowReal - er.startReal) / 1000;
      if (age > 0.8) { emitRipples.splice(i, 1); continue; }
      const prog = age / 0.8;
      drawWaveBand(er.x, er.y, 6 + prog * 28, 7 * (1 - prog) + 2, er.color, (1 - prog) * 0.65);
    }

    const activeRippleNums = new Set();
    for (let i = ripples.length - 1; i >= 0; i--) {
      const rp = ripples[i];
      const age = (nowReal - rp.startReal) / 1000;
      if (age > 1.6 + 0.32) { ripples.splice(i, 1); continue; }
      activeRippleNums.add(rp.bNum);

      if (age < 0.25) {
        const fa = 1 - age / 0.25;
        const fg = sctx.createRadialGradient(rp.ox, rp.oy, 1, rp.ox, rp.oy, 26 * (0.6 + 0.4 * (1 - fa)));
        fg.addColorStop(0, hexToRgba("#FFFFFF", fa * 0.9));
        fg.addColorStop(0.45, hexToRgba(rp.color, fa * 0.65));
        fg.addColorStop(1, hexToRgba(rp.color, 0));
        sctx.save();
        sctx.fillStyle = fg;
        sctx.beginPath();
        sctx.arc(rp.ox, rp.oy, 26, 0, Math.PI * 2);
        sctx.fill();
        sctx.restore();
      }

      for (let k = 0; k < 3; k++) {
        const wAge = age - k * 0.15;
        if (wAge < 0 || wAge > 1.6) continue;
        const prog = wAge / 1.6;
        const ease = 1 - Math.pow(1 - prog, 2.3);
        const rad = 6 + ease * (rp.maxR - 6);
        const bandW = 22 - 16 * prog;
        const alpha = (1 - prog) * (k === 0 ? 0.65 : k === 1 ? 0.40 : 0.22);
        drawWaveBand(rp.ox, rp.oy, rad, bandW, rp.color, alpha);

        if (k === 0) {
          SUBSYSTEMS.forEach((s) => {
            const nd = nodes[s.key];
            const d = Math.hypot(nd.x - rp.ox, nd.y - rp.oy);
            if (d <= rad && !rp.hitNodes.has(s.key)) {
              rp.hitNodes.add(s.key);
              const prev = nodeFlash[s.key];
              if (!prev || prev.type !== "fire" || nowReal - prev.startReal > 400) {
                nodeFlash[s.key] = { startReal: nowReal, type: "echo" };
              }
            }
          });
          activeList.forEach(({ s }) => {
            const disp = cardDispPos.get(s.id);
            if (!disp) return;
            const d = Math.hypot(disp.x - rp.ox, disp.y - rp.oy);
            if (Math.abs(d - rad) < 16) disp.hitBright = 1.0;
          });
        }
      }
    }

    if (speed === 0 || isScrubbing) {
      for (let i = mirror.broadcasts.length - 1; i >= 0; i--) {
        const b = mirror.broadcasts[i];
        if (b.t > vt) continue;
        if (vt - b.t > 2000) break;
        if (activeRippleNums.has(b.n)) continue;
        const ox = cx + Math.cos(b.originAngle) * radiusOf(b.theta);
        const oy = cy + Math.sin(b.originAngle) * radiusOf(b.theta);
        let maxD = 0;
        SUBSYSTEMS.forEach((s) => {
          maxD = Math.max(maxD, Math.hypot(nodes[s.key].x - ox, nodes[s.key].y - oy));
        });
        const maxR = maxD + 40;
        const baseProg = (vt - b.t) / 2000;
        const col = sysColor(b.sys);
        for (let k = 0; k < 3; k++) {
          const prog = baseProg - k * 0.11;
          if (prog < 0 || prog > 1) continue;
          const ease = 1 - Math.pow(1 - prog, 2.3);
          drawWaveBand(ox, oy, 6 + ease * (maxR - 6), 22 - 16 * prog, col, (1 - prog) * (k === 0 ? 0.62 : k === 1 ? 0.36 : 0.2));
        }
      }
    }

    // 移动聚光灯
    const lastB = mirror.lastBroadcastAt(vt);
    let spotTx = cx, spotTy = cy, spotTi = 0.12, spotColor = light ? "#0F172A" : "#E2E8F0", focusText = "";
    let focusId = null;

    if (lastB) {
      const fSig = mirror.getSignalById(lastB.focusId);
      if (fSig && mirror.aliveAt(fSig, vt)) {
        const tgt = targetMap.get(fSig.id);
        if (tgt) {
          spotTx = tgt.tx;
          spotTy = tgt.ty;
        } else {
          const rr = radiusOf(mirror.calcU(fSig, vt));
          spotTx = cx + Math.cos(fSig.angle) * rr;
          spotTy = cy + Math.sin(fSig.angle) * rr;
        }
        const ageB = Math.max(0, vt - lastB.t);
        const pRatio = Math.max(0, Math.min(1, mirror.calcP(fSig, vt) / Math.max(0.01, fSig.p0)));
        spotTi = (0.35 + 0.65 * Math.exp(-ageB / 1500)) * pRatio;
        spotColor = sysColor(lastB.sys);
        focusText = truncate(lastB.text.replace(/^（[^）]+）/, ""), 14);
        focusId = lastB.focusId;
      }
    }

    const kSpot = 1 - Math.exp(-Math.max(0.001, dtRealSec) / 0.16);
    if (!spotDisp.initialized) {
      spotDisp = { x: spotTx, y: spotTy, intensity: spotTi, initialized: true };
    } else {
      spotDisp.x += (spotTx - spotDisp.x) * kSpot;
      spotDisp.y += (spotTy - spotDisp.y) * kSpot;
      spotDisp.intensity += (spotTi - spotDisp.intensity) * kSpot;
    }

    const dx = spotDisp.x - lampX;
    const dy = spotDisp.y - lampY;
    const distL = Math.max(1, Math.hypot(dx, dy));
    const perpX = -dy / distL;
    const perpY = dx / distL;
    const topHalf = 7;
    const botHalf = 54 * (0.7 + 0.45 * spotDisp.intensity);

    sctx.save();
    if (!light) sctx.globalCompositeOperation = "lighter";
    const beamGrad = sctx.createLinearGradient(lampX, lampY, spotDisp.x, spotDisp.y);
    const beamAlpha = (light ? 0.14 : 0.24) * spotDisp.intensity + 0.03;
    beamGrad.addColorStop(0, hexToRgba(spotColor, beamAlpha * 1.15));
    beamGrad.addColorStop(0.6, hexToRgba(spotColor, beamAlpha * 0.48));
    beamGrad.addColorStop(1, hexToRgba(spotColor, beamAlpha * 0.18));
    sctx.fillStyle = beamGrad;
    sctx.beginPath();
    sctx.moveTo(lampX - perpX * topHalf, lampY - perpY * topHalf);
    sctx.lineTo(lampX + perpX * topHalf, lampY + perpY * topHalf);
    sctx.lineTo(spotDisp.x + perpX * botHalf, spotDisp.y + perpY * botHalf);
    sctx.lineTo(spotDisp.x - perpX * botHalf, spotDisp.y - perpY * botHalf);
    sctx.closePath();
    sctx.fill();

    const poolRx = 62 * (0.72 + 0.4 * spotDisp.intensity);
    const poolRy = 42 * (0.72 + 0.4 * spotDisp.intensity);
    sctx.save();
    sctx.translate(spotDisp.x, spotDisp.y);
    sctx.scale(1, poolRy / poolRx);
    const poolGrad = sctx.createRadialGradient(0, 0, 2, 0, 0, poolRx);
    poolGrad.addColorStop(0, hexToRgba(spotColor, (light ? 0.22 : 0.36) * spotDisp.intensity));
    poolGrad.addColorStop(0.55, hexToRgba(spotColor, (light ? 0.09 : 0.15) * spotDisp.intensity));
    poolGrad.addColorStop(1, hexToRgba(spotColor, 0));
    sctx.fillStyle = poolGrad;
    sctx.beginPath();
    sctx.arc(0, 0, poolRx, 0, Math.PI * 2);
    sctx.fill();
    sctx.restore();
    sctx.restore();

    sctx.save();
    sctx.fillStyle = light ? "#334155" : "#E2E8F0";
    sctx.beginPath();
    sctx.arc(lampX, lampY, 5, 0, Math.PI * 2);
    sctx.fill();
    sctx.fillStyle = spotColor;
    sctx.shadowColor = spotColor;
    sctx.shadowBlur = 12 * spotDisp.intensity;
    sctx.beginPath();
    sctx.arc(lampX, lampY + 3, 3.2, 0, Math.PI * 2);
    sctx.fill();
    sctx.restore();

    // 信号内容卡片
    sctx.save();
    sctx.font = "500 12px -apple-system, BlinkMacSystemFont, 'Segoe UI', 'Microsoft YaHei', sans-serif";
    activeList.forEach(({ s, p }) => {
      const disp = cardDispPos.get(s.id);
      if (!disp) return;
      const col = sysColor(s.sys);
      const isFocused = s.id === focusId && spotDisp.intensity > 0.25;
      const clean = truncate(s.text.replace(/^（[^）]+）/, ""), 8);
      const scale = 0.90 + 0.14 * p + (isFocused ? 0.06 : 0);
      const w = (sctx.measureText(clean).width + 16) * scale;
      const h = 24 * scale;
      const alpha = Math.max(0.18, Math.min(1, p + disp.hitBright * 0.35 + (isFocused ? 0.25 : 0)));

      sctx.save();
      sctx.globalAlpha = alpha;
      if (isFocused || disp.hitBright > 0.2) {
        sctx.shadowColor = col;
        sctx.shadowBlur = isFocused ? 16 : 10 * disp.hitBright;
      }
      sctx.fillStyle = light
        ? (isFocused ? "#FFFFFF" : "rgba(255,255,255,0.88)")
        : (isFocused ? "rgba(30,41,59,0.96)" : "rgba(15,23,42,0.84)");
      sctx.strokeStyle = isFocused ? col : hexToRgba(col, 0.65);
      sctx.lineWidth = isFocused ? 2.0 : 1.05;
      roundRect(sctx, disp.x - w / 2, disp.y - h / 2, w, h, h / 2);
      sctx.fill();
      sctx.stroke();

      sctx.shadowBlur = 0;
      sctx.fillStyle = light ? "#0F172A" : (isFocused ? "#FFFFFF" : "#E2E8F0");
      sctx.textAlign = "center";
      sctx.textBaseline = "middle";
      sctx.fillText(clean, disp.x, disp.y + 0.5);
      sctx.restore();
    });
    sctx.restore();

    if (focusText && spotDisp.intensity > 0.18) {
      sctx.save();
      sctx.globalAlpha = Math.min(1, spotDisp.intensity * 1.15);
      sctx.font = "600 12px -apple-system, BlinkMacSystemFont, 'Segoe UI', 'Microsoft YaHei', sans-serif";
      const fw = sctx.measureText(focusText).width + 16;
      const fy = Math.min(sh - 56, spotDisp.y + 30);
      sctx.fillStyle = light ? "rgba(255,255,255,0.94)" : "rgba(10,14,28,0.92)";
      sctx.strokeStyle = spotColor;
      sctx.lineWidth = 1.25;
      roundRect(sctx, spotDisp.x - fw / 2, fy - 12, fw, 24, 12);
      sctx.fill();
      sctx.stroke();
      sctx.fillStyle = light ? "#0F172A" : "#F8FAFC";
      sctx.textAlign = "center";
      sctx.textBaseline = "middle";
      sctx.fillText(focusText, spotDisp.x, fy + 0.5);
      sctx.restore();
    }

    // 六个子系统星轨节点 + 实时 U/P 徽章
    SUBSYSTEMS.forEach((s) => {
      const nd = nodes[s.key];
      const fl = nodeFlash[s.key];
      let nScale = 1, alpha = 1, whiteFlash = 0, halo = 0.25;
      if (fl) {
        const age = (nowReal - fl.startReal) / 1000;
        if (fl.type === "fire") {
          if (age < 0.14) {
            whiteFlash = 1 - age / 0.14;
            nScale = 1.38;
            halo = 0.9;
          } else if (age < 0.94) {
            const rec = (age - 0.14) / 0.8;
            alpha = 0.35 + 0.65 * rec;
            halo = 0.08 + 0.17 * rec;
          }
        } else if (fl.type === "echo" && age < 0.55) {
          nScale = 1 + 0.28 * Math.sin((age / 0.55) * Math.PI);
          halo = 0.25 + 0.6 * (1 - age / 0.55);
        }
      }
      sctx.save();
      sctx.globalAlpha = alpha;
      sctx.shadowColor = nd.color;
      sctx.shadowBlur = 16 * halo + 4;
      sctx.fillStyle = whiteFlash > 0.3 ? "#FFFFFF" : nd.color;
      sctx.beginPath();
      sctx.arc(nd.x, nd.y, 9.5 * nScale, 0, Math.PI * 2);
      sctx.fill();
      sctx.strokeStyle = light ? "#FFFFFF" : "#0B1020";
      sctx.lineWidth = 2;
      sctx.stroke();
      sctx.restore();

      const st = stats && stats.bySys ? stats.bySys[s.key] : { uMax: 0, pMax: 0, n: 0 };
      const hasSig = st.n > 0;
      const valText = hasSig ? `U ${st.uMax.toFixed(2)} · P ${st.pMax.toFixed(2)}` : "U 0 · P 0";

      sctx.save();
      sctx.font = "600 12px -apple-system, BlinkMacSystemFont, 'Segoe UI', 'Microsoft YaHei', sans-serif";
      const nameW = sctx.measureText(nd.label).width;
      sctx.font = "500 12px ui-monospace, SFMono-Regular, Menlo, monospace";
      const valW = sctx.measureText(valText).width;
      const padX = 8, padY = 5;
      const badgeW = Math.max(nameW, valW) + padX * 2;
      const badgeH = 34 + padY;

      let bx, by;
      if (Math.abs(Math.sin(nd.ang)) > 0.9) {
        bx = nd.x + 16;
        by = nd.y - badgeH / 2;
      } else if (Math.cos(nd.ang) > 0) {
        if (nd.x + 16 + badgeW <= sw - 6) {
          bx = nd.x + 16;
          by = nd.y - badgeH / 2;
        } else {
          bx = nd.x - badgeW / 2;
          by = Math.sin(nd.ang) < 0 ? nd.y - 16 - badgeH : nd.y + 16;
        }
      } else {
        if (nd.x - 16 - badgeW >= 6) {
          bx = nd.x - 16 - badgeW;
          by = nd.y - badgeH / 2;
        } else {
          bx = nd.x - badgeW / 2;
          by = Math.sin(nd.ang) < 0 ? nd.y - 16 - badgeH : nd.y + 16;
        }
      }
      bx = Math.max(6, Math.min(sw - badgeW - 6, bx));
      by = Math.max(6, Math.min(sh - badgeH - 6, by));

      sctx.fillStyle = light ? "rgba(255,255,255,0.88)" : "rgba(8,12,24,0.80)";
      sctx.strokeStyle = hasSig
        ? hexToRgba(nd.color, light ? 0.55 : 0.45)
        : (light ? "rgba(15,23,42,0.12)" : "rgba(148,163,184,0.20)");
      sctx.lineWidth = 1;
      roundRect(sctx, bx, by, badgeW, badgeH, 8);
      sctx.fill();
      sctx.stroke();

      sctx.textAlign = "center";
      sctx.textBaseline = "middle";
      const bCx = bx + badgeW / 2;
      sctx.font = "600 12px -apple-system, BlinkMacSystemFont, 'Segoe UI', 'Microsoft YaHei', sans-serif";
      sctx.fillStyle = light ? "#0F172A" : "#F1F5F9";
      sctx.fillText(nd.label, bCx, by + padY + 7);
      sctx.font = "500 12px ui-monospace, SFMono-Regular, Menlo, monospace";
      sctx.fillStyle = hasSig ? (light ? "#334155" : "#CBD5E1") : (light ? "#94A3B8" : "#64748B");
      sctx.fillText(valText, bCx, by + padY + 23);
      sctx.restore();
    });

    // 左下角图例
    sctx.save();
    sctx.font = "500 12px -apple-system, BlinkMacSystemFont, 'Segoe UI', 'Microsoft YaHei', sans-serif";
    const x0 = 12, padX = 10, padY = 8, lineH = 18;
    const boxW = Math.min(sw - 24, 326);
    const boxH = lineH * 3 + padY * 2;
    const y0 = sh - 12 - boxH;
    sctx.fillStyle = light ? "rgba(255,255,255,0.82)" : "rgba(8,12,24,0.74)";
    sctx.strokeStyle = light ? "rgba(15,23,42,0.12)" : "rgba(148,163,184,0.22)";
    sctx.lineWidth = 1;
    roundRect(sctx, x0, y0, boxW, boxH, 10);
    sctx.fill();
    sctx.stroke();

    const tCol = light ? "#334155" : "#CBD5E1";
    sctx.fillStyle = tCol;
    sctx.textAlign = "left";
    sctx.textBaseline = "middle";
    sctx.fillText("卡片=U  透明度=P  环=Θ  光束=焦点", x0 + padX, y0 + padY + lineH * 0.5);
    SUBSYSTEMS.forEach((s, i) => {
      const col = i % 3;
      const row = Math.floor(i / 3) + 1;
      const ix = x0 + padX + col * 102;
      const iy = y0 + padY + row * lineH + lineH * 0.5;
      sctx.fillStyle = light ? s.light : s.dark;
      sctx.beginPath();
      sctx.arc(ix + 5, iy, 4.5, 0, Math.PI * 2);
      sctx.fill();
      sctx.fillStyle = tCol;
      sctx.fillText(s.label, ix + 14, iy + 0.5);
    });
    sctx.restore();
  }

  // ---- 动态子系统柱状图 + 近 30s 滚动曲线 ----
  function drawBarChart(stats, dtRealSec, nowReal) {
    if (inspectorExpanded) return;
    const light = isLightTheme();
    const kSmooth = dtRealSec > 0 ? 1 - Math.exp(-dtRealSec / 0.10) : 1;

    SUBSYSTEMS.forEach((s) => {
      const st = stats.bySys[s.key];
      const d = barDisp[s.key];
      d.u += (st.uMax - d.u) * kSmooth;
      d.p += (st.pMax - d.p) * kSmooth;
    });

    bctx.fillStyle = light ? "#FFFFFF" : "#0B1020";
    bctx.fillRect(0, 0, bw, bh);

    const showCurve = bw >= 520;
    const dividerX = showCurve ? Math.floor(bw * 0.64) : bw;
    const barPadL = 36;
    const barPadR = showCurve ? 12 : 16;
    const barPadT = 26;
    const barPadB = 42;
    const barPlotX = barPadL;
    const barPlotW = Math.max(80, dividerX - barPadL - barPadR);
    const barPlotY = barPadT;
    const barPlotH = Math.max(60, bh - barPadT - barPadB);
    const yOf = (v) => barPlotY + (1 - Math.max(0, Math.min(1, v))) * barPlotH;

    const groupW = barPlotW / 7;
    const singleBarW = Math.max(6, Math.min(18, groupW * 0.30));
    const innerGap = Math.max(2, Math.min(5, groupW * 0.08));

    bctx.save();
    bctx.font = "500 12px ui-monospace, SFMono-Regular, Menlo, monospace";
    bctx.textAlign = "right";
    bctx.textBaseline = "middle";
    for (const tick of [0, 0.25, 0.5, 0.75, 1.0]) {
      const yy = yOf(tick);
      bctx.strokeStyle = light ? "rgba(15,23,42,0.08)" : "rgba(148,163,184,0.11)";
      bctx.lineWidth = 1;
      bctx.beginPath();
      bctx.moveTo(barPlotX, yy);
      bctx.lineTo(barPlotX + barPlotW, yy);
      bctx.stroke();
      bctx.fillStyle = light ? "#64748B" : "#94A3B8";
      const lbl = tick === 0 || tick === 1 ? tick.toFixed(0) : tick.toFixed(2).replace(/0$/, "");
      bctx.fillText(lbl, barPlotX - 5, yy);
    }
    bctx.restore();

    const lastB = mirror.lastBroadcastAt(viewTime);
    const hitGroups = [];

    SUBSYSTEMS.forEach((s, idx) => {
      const st = stats.bySys[s.key];
      const disp = barDisp[s.key];
      const gx0 = barPlotX + idx * groupW;
      const gcx = gx0 + groupW / 2;
      const col = sysColor(s.key);
      const ux = gcx - innerGap / 2 - singleBarW;
      const px = gcx + innerGap / 2;
      const uTop = yOf(disp.u);
      const uH = Math.max(0, barPlotY + barPlotH - uTop);
      const pTop = yOf(disp.p);
      const pH = Math.max(0, barPlotY + barPlotH - pTop);

      const isFocused = Boolean(lastB && lastB.sys === s.key && viewTime >= lastB.t && viewTime - lastB.t <= 1500);
      const isUnder = !isFocused && st.uMax > 0.5 * stats.theta && st.uMax <= stats.theta;

      if (pH > 0.5) {
        bctx.save();
        bctx.fillStyle = hexToRgba(col, light ? 0.18 : 0.22);
        bctx.strokeStyle = hexToRgba(col, light ? 0.65 : 0.72);
        bctx.lineWidth = 1;
        roundRect(bctx, px, pTop, singleBarW, pH, 3);
        bctx.fill();
        bctx.stroke();
        bctx.restore();
      }
      if (uH > 0.5) {
        bctx.save();
        if (isFocused) {
          bctx.shadowColor = col;
          bctx.shadowBlur = 12;
        }
        bctx.fillStyle = col;
        roundRect(bctx, ux, uTop, singleBarW, uH, 3);
        bctx.fill();
        if (isFocused) {
          bctx.strokeStyle = light ? "#0F172A" : "#FFFFFF";
          bctx.lineWidth = 1.6;
          bctx.stroke();
        } else if (isUnder) {
          bctx.setLineDash([3, 2]);
          bctx.strokeStyle = light ? "#0F172A" : "#F8FAFC";
          bctx.lineWidth = 1.25;
          bctx.stroke();
          bctx.setLineDash([]);
        }
        bctx.restore();
      }

      bctx.save();
      bctx.font = "500 12px ui-monospace, SFMono-Regular, Menlo, monospace";
      bctx.textAlign = "center";
      bctx.textBaseline = "bottom";
      if (groupW >= 56 && (groupW >= 64 || Math.abs(uTop - pTop) >= 15)) {
        bctx.fillStyle = light ? "#0F172A" : "#F1F5F9";
        bctx.fillText(st.uMax.toFixed(2).replace(/^0/, ""), ux + singleBarW / 2, Math.max(barPlotY - 2, uTop - 2));
        bctx.fillStyle = light ? "#64748B" : "#94A3B8";
        bctx.fillText(st.pMax.toFixed(2).replace(/^0/, ""), px + singleBarW / 2, Math.max(barPlotY - 2, pTop - 2));
      } else {
        bctx.fillStyle = light ? "#0F172A" : "#F1F5F9";
        bctx.fillText(st.uMax > 0 ? st.uMax.toFixed(2).replace(/^0/, "") : "0", gcx, Math.max(barPlotY - 2, Math.min(uTop, barPlotY + barPlotH) - 3));
      }
      bctx.restore();

      bctx.save();
      bctx.textAlign = "center";
      bctx.textBaseline = "top";
      bctx.font = "600 12px -apple-system, BlinkMacSystemFont, 'Segoe UI', 'Microsoft YaHei', sans-serif";
      bctx.fillStyle = light ? "#0F172A" : "#E2E8F0";
      bctx.fillText(groupW >= 52 ? s.label : s.shortLabel, gcx, barPlotY + barPlotH + 6);
      bctx.font = "500 12px ui-monospace, SFMono-Regular, Menlo, monospace";
      bctx.fillStyle = light ? "#64748B" : "#94A3B8";
      bctx.fillText(`n=${st.n}`, gcx, barPlotY + barPlotH + 22);
      bctx.restore();

      hitGroups.push({ type: "sys", sys: s, x0: gx0, x1: gx0 + groupW });
    });

    // 第 7 组：Θ构成堆叠柱
    {
      const gx0 = barPlotX + 6 * groupW;
      const gcx = gx0 + groupW / 2;
      const stackW = Math.max(12, Math.min(28, groupW * 0.52));
      const sx = gcx - stackW / 2;
      const pr = stats.params;
      const segs = [{ label: "U_floor", val: pr.u_floor, color: light ? "#64748B" : "#94A3B8" }];
      SUBSYSTEMS.forEach((s) => {
        const contrib = pr.beta * stats.bySys[s.key].sumPShort;
        if (contrib > 0.001) segs.push({ label: s.label, val: contrib, color: sysColor(s.key) });
      });

      let acc = 0;
      segs.forEach((seg) => {
        const v0 = acc;
        const v1 = acc + seg.val;
        acc = v1;
        if (v0 < pr.theta_max) {
          const drawEnd = Math.min(pr.theta_max, v1);
          const yTop = yOf(drawEnd);
          const yBot = yOf(v0);
          bctx.fillStyle = seg.color;
          bctx.fillRect(sx, yTop, stackW, Math.max(0.5, yBot - yTop));
        }
        if (v1 > pr.theta_max && v0 < 1.0) {
          const drawStart = Math.max(pr.theta_max, v0);
          const drawEnd = Math.min(1.0, v1);
          const yTop = yOf(drawEnd);
          const yBot = yOf(drawStart);
          bctx.fillStyle = hexToRgba(seg.color, 0.32);
          bctx.fillRect(sx, yTop, stackW, Math.max(0.5, yBot - yTop));
        }
      });

      const totalVis = Math.min(1.0, acc);
      bctx.strokeStyle = light ? "rgba(15,23,42,0.28)" : "rgba(241,245,249,0.28)";
      bctx.lineWidth = 1;
      bctx.strokeRect(sx, yOf(totalVis), stackW, yOf(0) - yOf(totalVis));

      if (stats.thetaRaw > pr.theta_max) {
        const capY = yOf(pr.theta_max);
        bctx.save();
        bctx.strokeStyle = light ? "#DC2626" : "#F87171";
        bctx.lineWidth = 1.4;
        bctx.beginPath();
        bctx.moveTo(sx - 5, capY);
        bctx.lineTo(sx + stackW + 5, capY);
        bctx.stroke();
        bctx.font = "600 12px -apple-system, BlinkMacSystemFont, 'Segoe UI', 'Microsoft YaHei', sans-serif";
        const capText = `封顶 ${pr.theta_max.toFixed(2)}`;
        const twCap = bctx.measureText(capText).width;
        bctx.fillStyle = light ? "rgba(255,255,255,0.92)" : "rgba(11,16,32,0.92)";
        bctx.fillRect(gcx - twCap / 2 - 3, capY - 17, twCap + 6, 15);
        bctx.fillStyle = light ? "#DC2626" : "#F87171";
        bctx.textAlign = "center";
        bctx.textBaseline = "bottom";
        bctx.fillText(capText, gcx, capY - 3);
        bctx.restore();
      } else {
        bctx.save();
        bctx.font = "500 12px ui-monospace, SFMono-Regular, Menlo, monospace";
        bctx.fillStyle = light ? "#0F172A" : "#F1F5F9";
        bctx.textAlign = "center";
        bctx.textBaseline = "bottom";
        bctx.fillText(stats.theta.toFixed(2).replace(/^0/, ""), gcx, Math.max(barPlotY - 2, yOf(stats.theta) - 3));
        bctx.restore();
      }

      bctx.save();
      bctx.textAlign = "center";
      bctx.textBaseline = "top";
      bctx.font = "600 12px -apple-system, BlinkMacSystemFont, 'Segoe UI', 'Microsoft YaHei', sans-serif";
      bctx.fillStyle = light ? "#0F172A" : "#E2E8F0";
      bctx.fillText("Θ构成", gcx, barPlotY + barPlotH + 6);
      bctx.font = "500 12px ui-monospace, SFMono-Regular, Menlo, monospace";
      bctx.fillStyle = light ? "#64748B" : "#94A3B8";
      bctx.fillText(stats.theta.toFixed(2), gcx, barPlotY + barPlotH + 22);
      bctx.restore();

      hitGroups.push({ type: "theta", x0: gx0, x1: gx0 + groupW });
    }

    // 实时精确 U_floor 与 Θ 线
    const uFloorY = yOf(stats.params.u_floor);
    bctx.save();
    bctx.setLineDash([2, 3]);
    bctx.strokeStyle = light ? "rgba(100,116,139,0.65)" : "rgba(148,163,184,0.55)";
    bctx.lineWidth = 1.2;
    bctx.beginPath();
    bctx.moveTo(barPlotX, uFloorY);
    bctx.lineTo(barPlotX + barPlotW, uFloorY);
    bctx.stroke();
    bctx.setLineDash([]);
    bctx.font = "500 12px ui-monospace, SFMono-Regular, Menlo, monospace";
    const ufText = "U_floor";
    const ufW = bctx.measureText(ufText).width;
    bctx.fillStyle = light ? "rgba(255,255,255,0.88)" : "rgba(11,16,32,0.86)";
    bctx.fillRect(barPlotX + 2, uFloorY - 14, ufW + 4, 14);
    bctx.fillStyle = light ? "#64748B" : "#94A3B8";
    bctx.textAlign = "left";
    bctx.textBaseline = "bottom";
    bctx.fillText(ufText, barPlotX + 4, uFloorY - 1);
    bctx.restore();

    const thetaY = yOf(stats.theta);
    bctx.save();
    bctx.setLineDash([6, 4]);
    bctx.strokeStyle = light ? "#0F172A" : "#F8FAFC";
    bctx.lineWidth = 1.8;
    bctx.beginPath();
    bctx.moveTo(barPlotX, thetaY);
    bctx.lineTo(barPlotX + barPlotW, thetaY);
    bctx.stroke();
    bctx.setLineDash([]);
    bctx.font = "600 12px ui-monospace, SFMono-Regular, Menlo, monospace";
    const thText = `Θ ${stats.theta.toFixed(2)}`;
    const thW = bctx.measureText(thText).width;
    const thLx = barPlotX + barPlotW - thW - 6;
    const thLy = thetaY < barPlotY + 18 ? thetaY + 16 : thetaY - 3;
    bctx.fillStyle = light ? "rgba(255,255,255,0.92)" : "rgba(11,16,32,0.92)";
    bctx.fillRect(thLx - 3, thLy - 13, thW + 6, 15);
    bctx.fillStyle = light ? "#0F172A" : "#F8FAFC";
    bctx.textAlign = "left";
    bctx.textBaseline = "bottom";
    bctx.fillText(thText, thLx, thLy);
    bctx.restore();

    barLayout = { barPlotX, barPlotW, barPlotY, barPlotH, hitGroups };

    if (!showCurve) return;

    bctx.save();
    bctx.strokeStyle = light ? "rgba(15,23,42,0.10)" : "rgba(148,163,184,0.14)";
    bctx.lineWidth = 1;
    bctx.beginPath();
    bctx.moveTo(dividerX, 8);
    bctx.lineTo(dividerX, bh - 8);
    bctx.stroke();
    bctx.restore();

    const cPadL = 10, cPadR = 12;
    const cPlotX = dividerX + cPadL;
    const cPlotW = Math.max(40, bw - dividerX - cPadL - cPadR);
    const cPlotY = barPadT;
    const cPlotH = barPlotH;
    const cyOf = (v) => cPlotY + (1 - Math.max(0, Math.min(1, v))) * cPlotH;

    bctx.save();
    bctx.font = "500 12px -apple-system, BlinkMacSystemFont, 'Segoe UI', 'Microsoft YaHei', sans-serif";
    bctx.fillStyle = light ? "#334155" : "#CBD5E1";
    bctx.textAlign = "left";
    bctx.textBaseline = "middle";
    bctx.fillText("近 30s：Θ 与各子系统 U_max", cPlotX, 13);
    bctx.restore();

    bctx.save();
    for (const tick of [0, 0.25, 0.5, 0.75, 1.0]) {
      const yy = cyOf(tick);
      bctx.strokeStyle = light ? "rgba(15,23,42,0.07)" : "rgba(148,163,184,0.10)";
      bctx.lineWidth = 1;
      bctx.beginPath();
      bctx.moveTo(cPlotX, yy);
      bctx.lineTo(cPlotX + cPlotW, yy);
      bctx.stroke();
    }
    bctx.restore();

    const curve = ensureBarCurveCache(viewTime, nowReal);
    const nPts = curve.ts.length;
    const xOfIdx = (i) => cPlotX + (i / (nPts - 1)) * cPlotW;

    SUBSYSTEMS.forEach((s) => {
      const arr = curve.bySys[s.key];
      bctx.save();
      bctx.strokeStyle = hexToRgba(sysColor(s.key), 0.85);
      bctx.lineWidth = 1.2;
      bctx.beginPath();
      let started = false;
      for (let i = 0; i < nPts; i++) {
        const val = arr[i];
        if (val === null) { started = false; continue; }
        const px = xOfIdx(i);
        const py = cyOf(val);
        if (!started) { bctx.moveTo(px, py); started = true; }
        else bctx.lineTo(px, py);
      }
      bctx.stroke();
      bctx.restore();
    });

    bctx.save();
    bctx.setLineDash([4, 3]);
    bctx.strokeStyle = light ? "#0F172A" : "#F8FAFC";
    bctx.lineWidth = 1.7;
    bctx.beginPath();
    let started = false;
    for (let i = 0; i < nPts; i++) {
      const val = curve.theta[i];
      if (val === null) { started = false; continue; }
      const px = xOfIdx(i);
      const py = cyOf(val);
      if (!started) { bctx.moveTo(px, py); started = true; }
      else bctx.lineTo(px, py);
    }
    bctx.stroke();
    bctx.setLineDash([]);
    bctx.restore();

    const rightX = cPlotX + cPlotW;
    const phCol = isLive ? (light ? "#059669" : "#34D399") : (light ? "#D97706" : "#FBBF24");
    bctx.save();
    bctx.strokeStyle = phCol;
    bctx.lineWidth = 1.8;
    bctx.beginPath();
    bctx.moveTo(rightX, cPlotY);
    bctx.lineTo(rightX, cPlotY + cPlotH);
    bctx.stroke();
    bctx.fillStyle = phCol;
    bctx.beginPath();
    bctx.arc(rightX, cyOf(stats.theta), 3, 0, Math.PI * 2);
    bctx.fill();
    bctx.restore();

    bctx.save();
    bctx.font = "500 12px ui-monospace, SFMono-Regular, Menlo, monospace";
    bctx.fillStyle = light ? "#64748B" : "#94A3B8";
    bctx.textBaseline = "top";
    bctx.textAlign = "left";
    bctx.fillText("-30s", cPlotX, cPlotY + cPlotH + 6);
    bctx.textAlign = "right";
    bctx.fillText(isLive ? "实时" : formatSimClock(viewTime, false), rightX, cPlotY + cPlotH + 6);
    bctx.restore();
  }

  barCanvas.addEventListener("mousemove", (e) => {
    if (!mirror || !barLayout) return;
    const rect = barCanvas.getBoundingClientRect();
    const x = e.clientX - rect.left;
    const hit = barLayout.hitGroups.find((g) => x >= g.x0 && x <= g.x1);
    if (!hit) { barTooltipEl.classList.add("hidden"); return; }
    const stats = subsystemStats(viewTime);
    if (hit.type === "sys") {
      const st = stats.bySys[hit.sys.key];
      const col = sysColor(hit.sys.key);
      const topLine = st.topSig
        ? `<div class="mt-0.5 text-[var(--muted-foreground)] truncate">${escapeHtml(truncate(st.topSig.text, 22))}</div>`
        : `<div class="mt-0.5 text-[var(--muted-foreground)]">当前无在场信号</div>`;
      barTooltipEl.innerHTML = `
        <div class="flex items-center gap-1.5 font-semibold">
          <span class="w-2.5 h-2.5 rounded-full shrink-0" style="background:${col}"></span>
          <span>${escapeHtml(hit.sys.label)}</span>
        </div>
        <div class="font-mono tabular-nums mt-0.5">U=${st.uMax.toFixed(3)} · P=${st.pMax.toFixed(3)} · n=${st.n}</div>
        ${topLine}`;
    } else {
      const sumContrib = stats.params.beta * stats.totalSumPShort;
      const capHint = stats.thetaRaw > stats.params.theta_max ? `（已封顶 ${stats.params.theta_max.toFixed(2)}）` : "";
      barTooltipEl.innerHTML = `
        <div class="font-semibold">阈值 Θ 构成</div>
        <div class="font-mono tabular-nums mt-0.5">U_floor=${stats.params.u_floor.toFixed(2)} + β·ΣP=${sumContrib.toFixed(3)}</div>
        <div class="font-mono tabular-nums text-[var(--muted-foreground)]">原始和=${stats.thetaRaw.toFixed(3)} → Θ=${stats.theta.toFixed(3)}${capHint}</div>`;
    }
    barTooltipEl.classList.remove("hidden");
    barTooltipEl.style.left = `${Math.min(bw - 240, Math.max(8, x + 12))}px`;
  });
  barCanvas.addEventListener("mouseleave", () => { barTooltipEl.classList.add("hidden"); });

  // ---- 时间轴面板渲染与交互 ----
  const TL_STEPS = [1000, 2000, 5000, 10000, 30000, 60000, 120000, 300000, 600000, 1800000, 3600000, 7200000];
  const TL_WIN_LIST = [30000, 120000, 600000, 3600000, 21600000, "all"];
  const TL_PAD_L = 44, TL_PAD_R = 14, TL_LANES_H = 54, TL_AXIS_H = 24;

  function getTimelineBounds() {
    const s0 = mirror.sessionStart;
    const hd = mirror.head;
    if (tlWindow === "all") return { ws: s0, we: Math.max(s0 + 30000, hd) };
    const span = Number(tlWindow);
    if (isLive) {
      const we = hd - s0 < span ? s0 + span : hd;
      return { ws: we - span, we };
    }
    let ws = viewTime - span / 2;
    let we = viewTime + span / 2;
    if (hd - s0 < span) return { ws: s0, we: s0 + span };
    if (ws < s0) { ws = s0; we = s0 + span; }
    if (we > hd) { we = hd; ws = hd - span; }
    return { ws, we };
  }
  function timeToX(t, ws, we) {
    return TL_PAD_L + ((t - ws) / Math.max(1, we - ws)) * (tw - TL_PAD_L - TL_PAD_R);
  }
  function xToTime(x, ws, we) {
    const ratio = Math.max(0, Math.min(1, (x - TL_PAD_L) / Math.max(1, tw - TL_PAD_L - TL_PAD_R)));
    return ws + ratio * (we - ws);
  }

  function drawTimeline() {
    const light = isLightTheme();
    const { ws, we } = getTimelineBounds();
    const plotW = Math.max(20, tw - TL_PAD_L - TL_PAD_R);
    const curveTop = TL_LANES_H + 8;
    const curveBot = th - TL_AXIS_H;
    const curveH = Math.max(40, curveBot - curveTop);
    const yOfVal = (v) => curveBot - Math.max(0, Math.min(1, v)) * curveH;

    tctx.fillStyle = light ? "#FFFFFF" : "#0B1020";
    tctx.fillRect(0, 0, tw, th);

    if (we > mirror.head) {
      const hx = timeToX(mirror.head, ws, we);
      tctx.fillStyle = light ? "rgba(15,23,42,0.04)" : "rgba(148,163,184,0.06)";
      tctx.fillRect(hx, 0, tw - TL_PAD_R - hx, curveBot);
    }

    tctx.strokeStyle = light ? "rgba(15,23,42,0.08)" : "rgba(148,163,184,0.12)";
    tctx.lineWidth = 1;
    for (let r = 1; r <= 3; r++) {
      const ry = (TL_LANES_H / 3) * r;
      tctx.beginPath();
      tctx.moveTo(TL_PAD_L, ry);
      tctx.lineTo(tw - TL_PAD_R, ry);
      tctx.stroke();
    }

    tctx.save();
    tctx.font = "500 12px -apple-system, BlinkMacSystemFont, 'Segoe UI', 'Microsoft YaHei', sans-serif";
    tctx.fillStyle = light ? "#64748B" : "#94A3B8";
    tctx.textAlign = "right";
    tctx.textBaseline = "middle";
    tctx.fillText("输入", TL_PAD_L - 6, TL_LANES_H * (1 / 6));
    tctx.fillText("广播", TL_PAD_L - 6, TL_LANES_H * (3 / 6));
    tctx.fillText("产出", TL_PAD_L - 6, TL_LANES_H * (5 / 6));
    tctx.restore();

    tctx.save();
    tctx.font = "500 12px ui-monospace, SFMono-Regular, Menlo, monospace";
    tctx.textAlign = "right";
    tctx.textBaseline = "middle";
    for (const v of [0, 0.5, 1.0]) {
      const yy = yOfVal(v);
      tctx.strokeStyle = light ? "rgba(15,23,42,0.07)" : "rgba(148,163,184,0.09)";
      tctx.beginPath();
      tctx.moveTo(TL_PAD_L, yy);
      tctx.lineTo(tw - TL_PAD_R, yy);
      tctx.stroke();
      tctx.fillStyle = light ? "#64748B" : "#94A3B8";
      tctx.fillText(v.toFixed(1), TL_PAD_L - 6, yy);
    }
    tctx.restore();

    const maxSampleEnd = Math.min(we, mirror.head);
    const spanMs = Math.max(1, we - ws);
    const sampleCount = spanMs > HOUR_MS ? Math.min(400, Math.floor(plotW)) : Math.max(60, Math.floor(plotW));
    const dtSample = Math.max(1, (maxSampleEnd - ws) / Math.max(1, sampleCount - 1));

    let lastLabelX = -999;
    tctx.save();
    tctx.font = "600 12px ui-monospace, SFMono-Regular, Menlo, monospace";
    for (let i = 0; i < mirror.broadcasts.length; i++) {
      const b = mirror.broadcasts[i];
      if (b.t < ws) continue;
      if (b.t > we) break;
      const bx = timeToX(b.t, ws, we);
      const col = sysColor(b.sys);
      tctx.strokeStyle = hexToRgba(col, 0.42);
      tctx.lineWidth = 1.25;
      tctx.beginPath();
      tctx.moveTo(bx, TL_LANES_H * (2 / 6));
      tctx.lineTo(bx, curveBot);
      tctx.stroke();
      tctx.fillStyle = col;
      tctx.beginPath();
      tctx.arc(bx, TL_LANES_H * (3 / 6), 3.6, 0, Math.PI * 2);
      tctx.fill();
      if (bx - lastLabelX >= 32) {
        tctx.fillStyle = col;
        tctx.textAlign = "left";
        tctx.textBaseline = "middle";
        tctx.fillText(`#${b.n}`, bx + 4, TL_LANES_H * (3 / 6));
        lastLabelX = bx;
      }
    }
    tctx.restore();

    const yIn = TL_LANES_H * (1 / 6);
    const yOut = TL_LANES_H * (5 / 6);
    for (let i = 0; i < mirror.allSignals.length; i++) {
      const s = mirror.allSignals[i];
      if (s.createdAt < ws || s.createdAt > we) continue;
      const sx = timeToX(s.createdAt, ws, we);
      if (s.kind === "sensory" || s.kind === "intention") {
        tctx.save();
        tctx.fillStyle = s.kind === "intention" ? sysColor("intention") : sysColor("sensory");
        tctx.translate(sx, yIn);
        tctx.rotate(Math.PI / 4);
        tctx.fillRect(-3.6, -3.6, 7.2, 7.2);
        tctx.restore();
      } else if (s.kind === "thought") {
        tctx.save();
        tctx.strokeStyle = sysColor("consciousness");
        tctx.lineWidth = 1.6;
        tctx.beginPath();
        tctx.arc(sx, yOut, 3.6, 0, Math.PI * 2);
        tctx.stroke();
        tctx.restore();
      } else if (s.kind === "volition") {
        tctx.save();
        tctx.fillStyle = sysColor("consciousness");
        tctx.fillRect(sx - 3.6, yOut - 3.6, 7.2, 7.2);
        tctx.restore();
      } else if (s.kind === "memory") {
        tctx.save();
        tctx.fillStyle = sysColor("memory");
        tctx.beginPath();
        tctx.arc(sx, yOut, 3.4, 0, Math.PI * 2);
        tctx.fill();
        tctx.restore();
      }
    }

    const inWinSignals = mirror.allSignals.filter((s) => {
      const endT = s.removedAt !== null ? s.removedAt : mirror.head;
      return endT >= ws && s.createdAt <= maxSampleEnd;
    });
    const drawSigs = inWinSignals.length > 60
      ? inWinSignals.filter((s) => s.kind === "drive" || s.kind === "intention").concat(inWinSignals.slice(-45))
      : inWinSignals;

    const drawSigCurve = (sig, isP) => {
      const tStart = Math.max(ws, sig.createdAt);
      const tEnd = Math.min(maxSampleEnd, sig.removedAt !== null ? sig.removedAt : maxSampleEnd);
      if (tEnd <= tStart) return;
      const col = sysColor(sig.sys);
      tctx.save();
      tctx.strokeStyle = hexToRgba(col, isP ? 0.30 : 0.80);
      tctx.lineWidth = isP ? 1.0 : 1.4;
      tctx.beginPath();
      let started = false;
      const nSteps = Math.max(2, Math.min(sampleCount, Math.ceil((tEnd - tStart) / dtSample) + 1));
      const localDt = (tEnd - tStart) / (nSteps - 1);
      for (let k = 0; k < nSteps; k++) {
        const t = tStart + k * localDt;
        const v = isP ? mirror.calcP(sig, t) : mirror.calcU(sig, t);
        const px = timeToX(t, ws, we);
        const py = yOfVal(v);
        if (!started) { tctx.moveTo(px, py); started = true; }
        else tctx.lineTo(px, py);
      }
      tctx.stroke();
      tctx.restore();
    };
    if (tlShowP) drawSigs.forEach((s) => drawSigCurve(s, true));
    drawSigs.forEach((s) => drawSigCurve(s, false));

    if (maxSampleEnd > ws) {
      tctx.save();
      tctx.setLineDash([5, 4]);
      tctx.strokeStyle = light ? "#0F172A" : "#F1F5F9";
      tctx.lineWidth = 1.9;
      tctx.beginPath();
      const thSteps = Math.max(2, sampleCount);
      const thDt = (maxSampleEnd - ws) / (thSteps - 1);
      for (let k = 0; k < thSteps; k++) {
        const t = ws + k * thDt;
        const px = timeToX(t, ws, we);
        const py = yOfVal(mirror.calcTheta(t));
        if (k === 0) tctx.moveTo(px, py);
        else tctx.lineTo(px, py);
      }
      tctx.stroke();
      tctx.setLineDash([]);
      tctx.restore();
    }

    const targetTickCount = Math.max(3, Math.floor(plotW / 95));
    const rawStep = spanMs / targetTickCount;
    let tickStep = TL_STEPS[TL_STEPS.length - 1];
    for (const st of TL_STEPS) { if (st >= rawStep) { tickStep = st; break; } }
    const firstTick = Math.ceil(ws / tickStep) * tickStep;
    tctx.save();
    tctx.font = "500 12px ui-monospace, SFMono-Regular, Menlo, monospace";
    tctx.fillStyle = light ? "#64748B" : "#94A3B8";
    tctx.strokeStyle = light ? "rgba(15,23,42,0.18)" : "rgba(148,163,184,0.22)";
    tctx.textAlign = "center";
    tctx.textBaseline = "top";
    for (let t = firstTick; t <= we; t += tickStep) {
      const tx = timeToX(t, ws, we);
      if (tx < TL_PAD_L + 16 || tx > tw - TL_PAD_R - 16) continue;
      tctx.beginPath();
      tctx.moveTo(tx, curveBot);
      tctx.lineTo(tx, curveBot + 4);
      tctx.stroke();
      tctx.fillText(formatSimClock(t, false), tx, curveBot + 6);
    }
    tctx.restore();

    const phx = timeToX(Math.max(ws, Math.min(we, viewTime)), ws, we);
    const phCol = isLive ? (light ? "#059669" : "#34D399") : (light ? "#D97706" : "#FBBF24");
    tctx.save();
    tctx.strokeStyle = phCol;
    tctx.lineWidth = 2;
    tctx.beginPath();
    tctx.moveTo(phx, 0);
    tctx.lineTo(phx, curveBot);
    tctx.stroke();
    tctx.fillStyle = phCol;
    roundRect(tctx, phx - 6, 0, 12, 10, 3);
    tctx.fill();
    tctx.restore();
  }

  function scrubFromClientX(clientX) {
    const rect = tlCanvas.getBoundingClientRect();
    const x = clientX - rect.left;
    const { ws, we } = getTimelineBounds();
    enterReplay(xToTime(x, ws, we));
  }
  tlCanvas.addEventListener("pointerdown", (e) => {
    isScrubbing = true;
    tlCanvas.setPointerCapture(e.pointerId);
    scrubFromClientX(e.clientX);
  });
  tlCanvas.addEventListener("pointermove", (e) => {
    if (!mirror) return;
    const rect = tlCanvas.getBoundingClientRect();
    const x = e.clientX - rect.left;
    const { ws, we } = getTimelineBounds();
    if (isScrubbing) scrubFromClientX(e.clientX);
    const ht = Math.min(mirror.head, Math.max(mirror.sessionStart, xToTime(x, ws, we)));
    const thVal = mirror.calcTheta(ht);
    let topSig = null, topU = -1;
    for (const s of mirror.allSignals) {
      if (!mirror.aliveAt(s, ht)) continue;
      const u = mirror.calcU(s, ht);
      if (u > topU) { topU = u; topSig = s; }
    }
    const sigInfo = topSig
      ? `<div class="mt-0.5 flex items-center gap-1"><span class="w-2 h-2 rounded-full" style="background:${sysColor(topSig.sys)}"></span><span>${escapeHtml(SYS_MAP[topSig.sys]?.label || "")}：${escapeHtml(truncate(topSig.text, 14))}</span><span class="font-mono ml-1">U=${topU.toFixed(3)}</span></div>`
      : `<div class="text-[var(--muted-foreground)]">无活跃信号</div>`;
    tlTooltipEl.innerHTML = `<div class="font-mono tabular-nums"><b>${formatSimClock(ht)}</b> · Θ=${thVal.toFixed(3)}</div>${sigInfo}`;
    tlTooltipEl.classList.remove("hidden");
    tlTooltipEl.style.left = `${Math.min(tw - 240, Math.max(8, x + 12))}px`;
  });
  tlCanvas.addEventListener("pointerup", (e) => {
    if (isScrubbing) {
      isScrubbing = false;
      try { tlCanvas.releasePointerCapture(e.pointerId); } catch {}
    }
  });
  tlCanvas.addEventListener("pointerleave", () => { tlTooltipEl.classList.add("hidden"); });
  tlCanvas.addEventListener("wheel", (e) => {
    e.preventDefault();
    const idx = TL_WIN_LIST.indexOf(tlWindow);
    const nextIdx = e.deltaY > 0 ? Math.min(TL_WIN_LIST.length - 1, idx + 1) : Math.max(0, idx - 1);
    if (nextIdx !== idx) {
      tlWindow = TL_WIN_LIST[nextIdx];
      updateTimelineWinButtons();
      drawTimeline();
    }
  }, { passive: false });

  // ---- 主动画循环（只渲染 mirror，不推进本地引擎）----
  function tick(nowReal) {
    const dtRealMs = Math.min(nowReal - lastStageDrawReal, 80);
    lastStageDrawReal = nowReal;
    const dtRealSec = dtRealMs / 1000;

    if (mirror) {
      if (isLive) {
        suppressRipples = speed >= 600;
        viewTime = mirror.head;
      } else if (speed > 0 && !isScrubbing) {
        const prevVt = viewTime;
        const nextVt = viewTime + dtRealMs * speed;
        for (let i = 0; i < mirror.broadcasts.length; i++) {
          const b = mirror.broadcasts[i];
          if (b.t > prevVt && b.t <= Math.min(mirror.head, nextVt)) {
            spawnBroadcastRipple(b);
          }
        }
        if (nextVt >= mirror.head) {
          goLive();
        } else {
          viewTime = nextVt;
        }
      }

      const stats = subsystemStats(viewTime);
      drawStage(nowReal, dtRealSec, stats);
      drawBarChart(stats, dtRealSec, nowReal);
      syncHeader();

      if (nowReal - lastTimelineDrawReal > 100) {
        lastTimelineDrawReal = nowReal;
        drawTimeline();
      }
      if (nowReal - lastRightRefreshReal > 260) {
        lastRightRefreshReal = nowReal;
        syncFocusSnapshot();
        syncLogView();
        syncInspector();
      }
      if (pendingLogAutoScroll) {
        pendingLogAutoScroll = false;
        if (isLive && !userPausedAutoScroll && activeTab === "logs") {
          scrollMindToBottom();
        }
      }
    }

    if (bannerExpireReal > 0 && nowReal > bannerExpireReal) {
      setBanner("");
    }
    requestAnimationFrame(tick);
  }

  // ---- 控件绑定 ----
  function updateSpeedButtons() {
    document.querySelectorAll(".speed-btn").forEach((btn) => {
      const s = Number(btn.dataset.speed);
      btn.className = s === speed
        ? "speed-btn px-2 py-1 rounded-md text-xs font-semibold bg-[var(--primary)] text-[var(--primary-foreground)] transition-colors"
        : "speed-btn px-2 py-1 rounded-md text-xs text-[var(--muted-foreground)] hover:text-[var(--foreground)] transition-colors";
    });
  }
  function updateTimelineWinButtons() {
    document.querySelectorAll(".tl-win-btn").forEach((btn) => {
      const val = btn.dataset.win === "all" ? "all" : Number(btn.dataset.win);
      btn.className = val === tlWindow
        ? "tl-win-btn px-2 py-0.5 rounded text-xs font-semibold bg-[var(--primary)] text-[var(--primary-foreground)]"
        : "tl-win-btn px-2 py-0.5 rounded text-xs text-[var(--muted-foreground)] hover:text-[var(--foreground)]";
    });
  }
  function updateTabButtons() {
    document.querySelectorAll(".tab-btn").forEach((btn) => {
      const key = btn.dataset.tab;
      const isAct = key === activeTab;
      const hasBadge = key === "logs" || key === "pool";
      btn.className = isAct
        ? `tab-btn px-2.5 py-1 rounded-md text-xs font-semibold bg-[var(--primary)] text-[var(--primary-foreground)] transition-colors${hasBadge ? " inline-flex items-center gap-1" : ""}`
        : `tab-btn px-2.5 py-1 rounded-md text-xs text-[var(--muted-foreground)] hover:text-[var(--foreground)] transition-colors${hasBadge ? " inline-flex items-center gap-1" : ""}`;
    });
    ["focus", "logs", "pool", "env"].forEach((key) => {
      const panel = document.getElementById(`tab-panel-${key}`);
      if (panel) panel.classList.toggle("hidden", key !== activeTab);
    });
  }

  function ensureLiveForMutation(actionName) {
    if (!isLive) {
      goLive();
      setBanner(`已回到实时并${actionName}`, 2500);
    }
  }

  document.querySelectorAll(".speed-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const nextS = Number(btn.dataset.speed);
      speed = nextS;
      updateSpeedButtons();
      sendCommand({ cmd: "set_speed", speed: nextS });
    });
  });
  document.querySelectorAll(".tl-win-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      tlWindow = btn.dataset.win === "all" ? "all" : Number(btn.dataset.win);
      updateTimelineWinButtons();
      drawTimeline();
    });
  });
  document.querySelectorAll(".tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      activeTab = btn.dataset.tab;
      updateTabButtons();
      if (activeTab === "logs") { lastViewLogId = null; syncLogView(); }
      else if (activeTab === "focus") syncFocusSnapshot();
      else if (activeTab === "pool") syncInspector();
    });
  });

  document.getElementById("tl-show-p").addEventListener("change", (e) => {
    tlShowP = e.target.checked;
    drawTimeline();
  });

  function stepPrevBroadcast() {
    const b = mirror.prevBroadcastBefore(viewTime);
    if (!b) { setBanner("前面没有更早的广播", 2000); return; }
    enterReplay(b.t, b);
  }
  function stepNextBroadcast() {
    const b = mirror.nextBroadcastAfter(viewTime);
    if (!b) { setBanner("后面没有更新的广播", 2000); return; }
    enterReplay(b.t, b);
  }
  document.getElementById("tl-prev-bcast").addEventListener("click", stepPrevBroadcast);
  document.getElementById("tl-next-bcast").addEventListener("click", stepNextBroadcast);
  document.getElementById("tl-go-live").addEventListener("click", goLive);
  btnLiveTop.addEventListener("click", goLive);

  tlPlayBtn.addEventListener("click", () => {
    const nextS = speed === 0 ? 1 : 0;
    speed = nextS;
    updateSpeedButtons();
    sendCommand({ cmd: "set_speed", speed: nextS });
  });

  document.getElementById("btn-jump").addEventListener("click", async () => {
    ensureLiveForMutation("扫描下一越线点");
    const res = await sendCommand({ cmd: "skip_to_next" });
    if (res && res.ok) {
      if (res.idle) setBanner("无候选越线：系统处于 IDLE_SLEEP", 4500);
      else setBanner(`已跳至 ${formatSimClock(res.now_ms, false)}，已切回 1×`, 4000);
    }
  });

  const startDemoAction = () => loadBuiltinTrack("demo_ask_way", "问路打断");
  const btnDemo = document.getElementById("btn-demo");
  if (btnDemo) btnDemo.addEventListener("click", startDemoAction);
  document.getElementById("btn-demo-header").addEventListener("click", startDemoAction);
  const btnEdH = document.getElementById("btn-open-editor-header");
  if (btnEdH) btnEdH.addEventListener("click", openTrackEditor);
  const btnEdE = document.getElementById("btn-open-editor-env");
  if (btnEdE) btnEdE.addEventListener("click", openTrackEditor);
  const btnRefTracks = document.getElementById("btn-refresh-tracks");
  if (btnRefTracks) btnRefTracks.addEventListener("click", refreshUserTracks);

  document.getElementById("btn-reset").addEventListener("click", () => {
    sendCommand({ cmd: "reset" });
  });
  document.getElementById("btn-params-toggle").addEventListener("click", () => {
    document.getElementById("params-panel").classList.toggle("hidden");
  });
  if (btnExpandInspector) {
    btnExpandInspector.addEventListener("click", () => {
      inspectorExpanded = !inspectorExpanded;
      barWrap.classList.toggle("hidden", inspectorExpanded);
      if (barTooltipEl) barTooltipEl.classList.add("hidden");
      if (labAsideEl) labAsideEl.classList.toggle("inspector-expanded", inspectorExpanded);
      btnExpandInspector.textContent = inspectorExpanded ? "⤡ 还原" : "⤢ 展开";
      btnExpandInspector.title = inspectorExpanded ? "还原上方柱状图" : "收起上方柱状图以扩大观察窗";
      if (!inspectorExpanded) {
        resizeCanvases();
        invalidateBarCurveCache();
        if (mirror) drawBarChart(subsystemStats(viewTime), 0, performance.now());
      }
      if (activeTab === "logs" && isLive && !userPausedAutoScroll) {
        scrollMindToBottom();
      }
    });
  }
  document.getElementById("btn-theme-toggle").addEventListener("click", () => {
    document.documentElement.classList.toggle("light");
    window.dispatchEvent(new Event("themechange"));
  });

  const sliderUFloor = document.getElementById("slider-ufloor");
  const sliderBeta = document.getElementById("slider-beta");
  const onParamChange = () => {
    const uf = Number(sliderUFloor.value);
    const bt = Number(sliderBeta.value);
    document.getElementById("val-ufloor").textContent = uf.toFixed(2);
    document.getElementById("val-beta").textContent = bt.toFixed(2);
    sendCommand({ cmd: "set_params", u_floor: uf, beta: bt });
  };
  sliderUFloor.addEventListener("input", onParamChange);
  sliderBeta.addEventListener("input", onParamChange);

  const inputDialog = document.getElementById("input-dialog");
  const sendDialog = () => {
    if (!document.getElementById("toggle-dialog").checked) { setBanner("对话轨道已关闭", 2500); return; }
    const txt = inputDialog.value.trim();
    if (!txt) return;
    inputDialog.value = "";
    ensureLiveForMutation("发送对话");
    sendCommand({ cmd: "dialog", text: txt });
  };
  document.getElementById("btn-send-dialog").addEventListener("click", sendDialog);
  inputDialog.addEventListener("keydown", (e) => { if (e.key === "Enter") sendDialog(); });

  const inputIntent = document.getElementById("input-intent");
  const inputIntentCue = document.getElementById("input-intent-cue");
  const addIntent = () => {
    if (!document.getElementById("toggle-work").checked) { setBanner("工作区轨道已关闭", 2500); return; }
    const txt = inputIntent.value.trim();
    if (!txt) return;
    const cue = inputIntentCue.value.trim();
    inputIntent.value = "";
    inputIntentCue.value = "";
    ensureLiveForMutation("添加临时任务");
    sendCommand({ cmd: "add_intention", text: txt, cue });
  };
  document.getElementById("btn-add-intent").addEventListener("click", addIntent);
  inputIntent.addEventListener("keydown", (e) => { if (e.key === "Enter") addIntent(); });

  document.getElementById("btn-inject-error").addEventListener("click", () => {
    if (!document.getElementById("toggle-work").checked) { setBanner("工作区轨道已关闭", 2500); return; }
    ensureLiveForMutation("注入报错");
    sendCommand({ cmd: "work_error", text: "工作区报错：构建任务失败，退出码 1（找不到配置文件）" });
  });

  document.getElementById("toggle-env").addEventListener("change", (e) => {
    sendCommand({ cmd: "set_env_random", enabled: e.target.checked });
  });

  const inputDrive = document.getElementById("input-drive");
  document.getElementById("btn-add-drive").addEventListener("click", () => {
    const txt = inputDrive.value.trim();
    if (!txt) return;
    inputDrive.value = "";
    ensureLiveForMutation("添加长期关切");
    sendCommand({ cmd: "add_drive", text: txt });
  });

  const inputMemory = document.getElementById("input-memory");
  document.getElementById("btn-add-memory").addEventListener("click", () => {
    const txt = inputMemory.value.trim();
    if (!txt) return;
    inputMemory.value = "";
    ensureLiveForMutation("写入记忆");
    sendCommand({ cmd: "add_memory", text: txt });
  });

  document.getElementById("btn-load-track").addEventListener("click", () => {
    const raw = document.getElementById("textarea-track").value.trim();
    if (!raw) return;
    let parsed;
    try { parsed = JSON.parse(raw); } catch {
      setBanner("轨道 JSON 格式无效", 3000);
      return;
    }
    ensureLiveForMutation("加载自定义轨道");
    sendCommand({ cmd: "load_track", track: parsed }).then((res) => {
      if (res && res.ok) setBanner(`已加载轨道：${res.name || "自定义轨道"}`, 2800);
    });
  });

  window.addEventListener("keydown", (e) => {
    const tag = (e.target && e.target.tagName) ? e.target.tagName.toLowerCase() : "";
    if (tag === "input" || tag === "textarea") return;
    if (e.key === "ArrowLeft") { e.preventDefault(); stepPrevBroadcast(); }
    else if (e.key === "ArrowRight") { e.preventDefault(); stepNextBroadcast(); }
    else if (e.key === " ") {
      e.preventDefault();
      const nextS = speed === 0 ? 1 : 0;
      speed = nextS;
      updateSpeedButtons();
      sendCommand({ cmd: "set_speed", speed: nextS });
    } else if (e.key === "l" || e.key === "L") {
      goLive();
    }
  });

  window.addEventListener("themechange", () => {
    if (!mirror) return;
    const nowReal = performance.now();
    const stats = subsystemStats(viewTime);
    invalidateBarCurveCache();
    drawStage(nowReal, 0, stats);
    drawBarChart(stats, 0, nowReal);
    drawTimeline();
    syncAllPanels();
    mirror.logs.forEach((rec) => {
      const el = logDomMap.get(rec.id);
      if (!el) return;
      if (rec.type === "thought") el.style.borderLeftColor = hexToRgba(sysColor("consciousness"), 0.55);
      else if (rec.type === "volition") el.style.borderLeftColor = sysColor("consciousness");
      else if (rec.type === "memory") el.style.borderLeftColor = sysColor("memory");
      else if (rec.type === "action") el.style.borderLeftColor = sysColor("action");
    });
  });

  // 启动
  resetView();
  connectSSE();
  refreshUserTracks();
  requestAnimationFrame(tick);
})();
