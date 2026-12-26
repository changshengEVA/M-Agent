/* M-Agent v1 Standalone Track Editor */
(() => {
  "use strict";

  const M = globalThis.MAgentTrackModel;
  const DRAFT_KEY = "m_agent_track_editor_draft_v1";
  const MAX_HISTORY = 100;

  let track = { name: "新实验轨道", description: "", events: [] };
  let currentId = null;     // 用户轨道 ID（内置轨道打开时为 null，保存时另存）
  let currentOrigin = "new"; // "new" | "builtin" | "user"
  let selectedIdx = -1;
  let cursorMs = 0;
  let zoomMode = "fit";     // "fit" | msPerScreen
  let snapMs = 100;
  let activeBottomTab = "list";
  let undoStack = [];
  let redoStack = [];
  let playState = null;     // { loadedAtMs, durationMs }
  let playPollTimer = null;
  let dragState = null;     // { idx, startX, origAt, moved, chipEl, pxPerMs }

  // ---- 工具 ----
  function isLight() {
    return document.documentElement.classList.contains("light");
  }
  function typeColor(t) {
    const info = M.EVENT_TYPE_MAP[t];
    if (!info) return "#94A3B8";
    return isLight() ? info.lightColor : info.color;
  }
  function deepClone(obj) {
    return JSON.parse(JSON.stringify(obj));
  }
  function escapeHtml(s) {
    return String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  }
  function setStatus(msg, tone = "muted") {
    const el = document.getElementById("status-msg");
    el.textContent = msg;
    el.className = "text-xs truncate max-w-[420px] " + (
      tone === "error" ? "text-[var(--error)] font-medium" :
      tone === "ok" ? "text-[var(--success)] font-medium" :
      tone === "warn" ? "text-[var(--warning)] font-medium" :
      "text-[var(--muted-foreground)]"
    );
  }

  // ---- 撤销/重做与草稿 ----
  function pushHistory() {
    undoStack.push(deepClone(track));
    if (undoStack.length > MAX_HISTORY) undoStack.shift();
    redoStack = [];
  }
  function saveDraft() {
    try {
      localStorage.setItem(DRAFT_KEY, JSON.stringify({ track, currentId, currentOrigin, savedAt: Date.now() }));
    } catch {}
  }
  function clearDraft() {
    try { localStorage.removeItem(DRAFT_KEY); } catch {}
  }
  function undo() {
    if (undoStack.length === 0) return;
    redoStack.push(deepClone(track));
    track = undoStack.pop();
    if (selectedIdx >= track.events.length) selectedIdx = track.events.length - 1;
    saveDraft();
    renderAll();
    setStatus("已撤销");
  }
  function redo() {
    if (redoStack.length === 0) return;
    undoStack.push(deepClone(track));
    track = redoStack.pop();
    if (selectedIdx >= track.events.length) selectedIdx = track.events.length - 1;
    saveDraft();
    renderAll();
    setStatus("已重做");
  }

  // ---- 视图缩放计算 ----
  function getDurationMs() {
    let maxAt = 10000;
    for (const ev of track.events) {
      if (Number(ev.at) > maxAt) maxAt = Number(ev.at);
    }
    return maxAt;
  }
  function getTimelineScale() {
    const scroller = document.getElementById("timeline-scroll");
    const viewW = Math.max(480, scroller.clientWidth || 720);
    const padRight = 90;
    const dur = getDurationMs();
    if (zoomMode === "fit") {
      const span = Math.max(10000, Math.ceil(dur * 1.15));
      const innerW = viewW;
      return { spanMs: span, innerW, pxPerMs: (innerW - padRight) / span };
    }
    const perScreen = Number(zoomMode);
    const pxPerMs = (viewW - padRight) / perScreen;
    const totalMs = Math.max(perScreen, Math.ceil(dur * 1.15));
    const innerW = Math.max(viewW, Math.ceil(totalMs * pxPerMs) + padRight);
    return { spanMs: totalMs, innerW, pxPerMs };
  }

  // ---- 初始化固定 DOM ----
  function initPaletteAndHeaders() {
    const pal = document.getElementById("palette-list");
    const hdrs = document.getElementById("lane-headers");
    const propType = document.getElementById("prop-type");
    const genType = document.getElementById("gen-type");
    pal.innerHTML = "";
    hdrs.innerHTML = "";
    propType.innerHTML = "";
    genType.innerHTML = "";

    M.EVENT_TYPES.forEach((info) => {
      // 左栏按钮
      const btn = document.createElement("button");
      btn.className = "w-full text-left px-2 py-1.5 rounded-lg border border-[var(--border)] bg-[var(--content)] hover:border-[var(--primary)] transition-colors space-y-0.5";
      btn.innerHTML = `
        <div class="flex items-center gap-1.5 font-medium text-[var(--foreground)]">
          <span class="w-2.5 h-2.5 rounded-sm shrink-0" style="background:${typeColor(info.key)}"></span>
          <span>+ ${escapeHtml(info.label)}</span>
        </div>
        <div class="text-[var(--muted-foreground)] leading-snug">${escapeHtml(info.desc)}</div>`;
      btn.addEventListener("click", () => addEvent(info.key, cursorMs));
      pal.appendChild(btn);

      // 泳道标题
      const lh = document.createElement("div");
      lh.className = "lane-row flex items-center gap-1.5 px-2 font-medium text-[var(--foreground)]";
      lh.innerHTML = `<span class="w-2 h-2 rounded-sm shrink-0" style="background:${typeColor(info.key)}"></span><span class="truncate">${escapeHtml(info.label)}</span>`;
      hdrs.appendChild(lh);

      // 下拉项
      const o1 = document.createElement("option");
      o1.value = info.key;
      o1.textContent = info.label;
      propType.appendChild(o1);
      const o2 = document.createElement("option");
      o2.value = info.key;
      o2.textContent = info.label;
      genType.appendChild(o2);
    });
  }

  // ---- 事件增删改 ----
  function makeDefaultEvent(type, at) {
    const base = { at: Math.max(0, Math.round(at)), type };
    if (type === "dialog") base.text = "你好，请问……";
    else if (type === "env") base.text = "窗外传来轻微声响";
    else if (type === "work_error") base.text = "工作区报错：构建失败";
    else if (type === "intention") base.text = "待办临时任务";
    else if (type === "drive") {
      base.text = "长期未竟关切";
      base.last_fired_offset_ms = 2 * 3600 * 1000;
    } else if (type === "memory") base.text = "一段相关记忆";
    else if (type === "close") {
      const refs = M.collectRefs(track);
      base.target_ref = refs[0] || "";
    }
    return base;
  }

  function addEvent(type, at) {
    pushHistory();
    const ev = makeDefaultEvent(type, at);
    track.events.push(ev);
    track.events = M.sortEvents(track.events);
    selectedIdx = track.events.indexOf(ev);
    saveDraft();
    renderAll();
    setStatus(`已添加 ${M.EVENT_TYPE_MAP[type].label} @ ${M.formatTime(ev.at)}`);
  }

  function deleteSelected() {
    if (selectedIdx < 0 || selectedIdx >= track.events.length) return;
    pushHistory();
    track.events.splice(selectedIdx, 1);
    selectedIdx = Math.min(selectedIdx, track.events.length - 1);
    saveDraft();
    renderAll();
    setStatus("已删除事件");
  }

  function duplicateSelected() {
    if (selectedIdx < 0 || selectedIdx >= track.events.length) return;
    pushHistory();
    const copy = deepClone(track.events[selectedIdx]);
    copy.at = Math.min(M.MAX_TRACK_AT_MS, Number(copy.at || 0) + 1000);
    if (copy.ref) delete copy.ref;
    track.events.push(copy);
    track.events = M.sortEvents(track.events);
    selectedIdx = track.events.indexOf(copy);
    saveDraft();
    renderAll();
    setStatus(`已复制事件 @ ${M.formatTime(copy.at)}`);
  }

  // ---- 渲染 ----
  function renderHeader() {
    document.getElementById("track-name").value = track.name || "";
    document.getElementById("track-desc").value = track.description || "";
    const badge = document.getElementById("track-id-badge");
    if (currentId) {
      badge.textContent = currentOrigin === "builtin" ? `内置: ${currentId}` : `库: ${currentId}`;
      badge.classList.remove("hidden");
    } else {
      badge.classList.add("hidden");
    }
    document.getElementById("cursor-readout").textContent = M.formatTime(cursorMs);
    document.getElementById("btn-undo").disabled = undoStack.length === 0;
    document.getElementById("btn-redo").disabled = redoStack.length === 0;
  }

  function renderTimeline() {
    const { spanMs, innerW, pxPerMs } = getTimelineScale();
    const inner = document.getElementById("timeline-inner");
    const ruler = document.getElementById("timeline-ruler");
    const lanes = document.getElementById("timeline-lanes");
    inner.style.width = `${innerW}px`;
    inner.style.height = `${28 + M.EVENT_TYPES.length * 36}px`;

    // 刻度
    const steps = [500, 1000, 2000, 5000, 10000, 30000, 60000, 120000, 300000, 600000, 1800000, 3600000];
    const targetTicks = Math.max(4, Math.floor((innerW - 90) / 88));
    let step = steps[steps.length - 1];
    for (const s of steps) { if (spanMs / s <= targetTicks) { step = s; break; } }
    ruler.innerHTML = "";
    for (let t = 0; t <= spanMs; t += step) {
      const x = Math.round(t * pxPerMs);
      const tick = document.createElement("div");
      tick.className = "absolute top-0 bottom-0 border-l border-[var(--border)] pl-1 flex items-center text-[var(--muted-foreground)] font-mono tabular-nums pointer-events-none";
      tick.style.left = `${x}px`;
      tick.textContent = M.formatTime(t);
      ruler.appendChild(tick);
    }

    // 游标与播放头
    document.getElementById("cursor-line").style.left = `${Math.round(cursorMs * pxPerMs)}px`;

    // 泳道与事件块
    lanes.innerHTML = "";
    const laneEls = {};
    M.EVENT_TYPES.forEach((info) => {
      const row = document.createElement("div");
      row.className = "lane-row";
      row.dataset.type = info.key;
      row.addEventListener("dblclick", (e) => {
        if (e.target !== row) return;
        const rect = row.getBoundingClientRect();
        let t = (e.clientX - rect.left) / pxPerMs;
        if (!e.altKey) t = Math.round(t / snapMs) * snapMs;
        cursorMs = Math.max(0, Math.round(t));
        addEvent(info.key, cursorMs);
      });
      lanes.appendChild(row);
      laneEls[info.key] = row;
    });

    track.events.forEach((ev, idx) => {
      const row = laneEls[ev.type];
      if (!row) return;
      const chip = document.createElement("div");
      const col = typeColor(ev.type);
      chip.className = "event-chip" + (idx === selectedIdx ? " selected" : "");
      chip.style.left = `${Math.round(Number(ev.at || 0) * pxPerMs)}px`;
      chip.style.background = col;
      chip.style.color = isLight() ? "#FFFFFF" : "#06101C";
      const label = ev.type === "close"
        ? `闭合 ${ev.target_ref || ev.signal_id || "?"}`
        : String(ev.text || "");
      chip.textContent = ev.ref ? `[${ev.ref}] ${label}` : label;
      chip.title = `${M.formatTime(ev.at)} · ${label}`;

      chip.addEventListener("pointerdown", (e) => {
        e.stopPropagation();
        selectedIdx = idx;
        dragState = { idx, startX: e.clientX, origAt: Number(ev.at || 0), moved: false, chipEl: chip, pxPerMs };
        chip.setPointerCapture(e.pointerId);
        renderInspector();
        renderEventTable();
        document.querySelectorAll(".event-chip.selected").forEach((el) => el.classList.remove("selected"));
        chip.classList.add("selected");
      });
      chip.addEventListener("pointermove", (e) => {
        if (!dragState || dragState.idx !== idx) return;
        const dx = e.clientX - dragState.startX;
        if (Math.abs(dx) > 2) dragState.moved = true;
        let nextAt = dragState.origAt + dx / dragState.pxPerMs;
        if (!e.altKey) nextAt = Math.round(nextAt / snapMs) * snapMs;
        nextAt = Math.max(0, Math.min(M.MAX_TRACK_AT_MS, Math.round(nextAt)));
        dragState.chipEl.style.left = `${Math.round(nextAt * dragState.pxPerMs)}px`;
        dragState.pendingAt = nextAt;
      });
      chip.addEventListener("pointerup", (e) => {
        if (!dragState || dragState.idx !== idx) return;
        try { chip.releasePointerCapture(e.pointerId); } catch {}
        const st = dragState;
        dragState = null;
        if (st.moved && st.pendingAt !== undefined && st.pendingAt !== st.origAt) {
          pushHistory();
          const movedEv = track.events[st.idx];
          movedEv.at = st.pendingAt;
          track.events = M.sortEvents(track.events);
          selectedIdx = track.events.indexOf(movedEv);
          saveDraft();
          renderAll();
          setStatus(`已移动至 ${M.formatTime(movedEv.at)}`);
        }
      });

      row.appendChild(chip);
    });

    const dur = track.events.reduce((acc, ev) => Math.max(acc, Number(ev.at || 0)), 0);
    document.getElementById("timeline-summary").textContent = `共 ${track.events.length} 条事件 · 时长 ${M.formatTime(dur)}`;
  }

  function renderInspector() {
    const empty = document.getElementById("inspector-empty");
    const form = document.getElementById("inspector-form");
    const btnDup = document.getElementById("btn-dup-event");
    const btnDel = document.getElementById("btn-del-event");

    if (selectedIdx < 0 || selectedIdx >= track.events.length) {
      empty.classList.remove("hidden");
      form.classList.add("hidden");
      btnDup.disabled = true;
      btnDel.disabled = true;
      return;
    }
    const ev = track.events[selectedIdx];
    empty.classList.add("hidden");
    form.classList.remove("hidden");
    btnDup.disabled = false;
    btnDel.disabled = false;

    document.getElementById("prop-time").value = M.formatTime(ev.at);
    document.getElementById("prop-type").value = ev.type;
    document.getElementById("prop-text").value = ev.text || "";
    document.getElementById("prop-cue").value = ev.cue || "";
    document.getElementById("prop-offset-hours").value = ev.last_fired_offset_ms !== undefined ? String((ev.last_fired_offset_ms / 3600000).toFixed(2)) : "0";
    document.getElementById("prop-ref").value = ev.ref || "";
    document.getElementById("prop-signal-id").value = ev.signal_id || "";
    document.getElementById("prop-note").value = ev.note || "";

    const isClose = ev.type === "close";
    const isInt = ev.type === "intention";
    const isDrive = ev.type === "drive";

    document.getElementById("wrap-prop-text").classList.toggle("hidden", isClose);
    document.getElementById("wrap-prop-cue").classList.toggle("hidden", !isInt);
    document.getElementById("wrap-prop-offset").classList.toggle("hidden", !isDrive);
    document.getElementById("wrap-prop-ref").classList.toggle("hidden", !(isInt || isDrive));
    document.getElementById("wrap-prop-target-ref").classList.toggle("hidden", !isClose);
    document.getElementById("wrap-prop-signal-id").classList.toggle("hidden", !isClose);

    if (isClose) {
      const sel = document.getElementById("prop-target-ref");
      const refs = M.collectRefs(track);
      sel.innerHTML = `<option value="">（无 / 使用 signal_id）</option>` +
        refs.map((r) => `<option value="${escapeHtml(r)}">${escapeHtml(r)}</option>`).join("");
      sel.value = ev.target_ref || "";
    }
  }

  function renderEventTable() {
    const tbody = document.getElementById("event-table-body");
    tbody.innerHTML = "";
    track.events.forEach((ev, idx) => {
      const tr = document.createElement("tr");
      tr.className = "border-b border-[var(--border)] cursor-pointer " + (idx === selectedIdx ? "bg-[var(--content)]" : "hover:bg-[var(--content)]");
      tr.addEventListener("click", () => {
        selectedIdx = idx;
        renderInspector();
        renderTimeline();
        renderEventTable();
      });

      const tdTime = document.createElement("td");
      tdTime.className = "py-1 px-2";
      const inTime = document.createElement("input");
      inTime.type = "text";
      inTime.value = M.formatTime(ev.at);
      inTime.className = "w-[76px] px-1.5 py-0.5 rounded font-mono bg-[var(--background)] border border-[var(--border)]";
      inTime.addEventListener("change", (e) => {
        e.stopPropagation();
        const ms = M.parseTime(inTime.value);
        if (ms === null) { setStatus("时间格式无效", "error"); inTime.value = M.formatTime(ev.at); return; }
        pushHistory();
        ev.at = ms;
        track.events = M.sortEvents(track.events);
        selectedIdx = track.events.indexOf(ev);
        saveDraft();
        renderAll();
      });
      tdTime.appendChild(inTime);

      const tdType = document.createElement("td");
      tdType.className = "py-1 px-2 whitespace-nowrap";
      const info = M.EVENT_TYPE_MAP[ev.type] || { label: ev.type };
      tdType.innerHTML = `<span class="inline-flex items-center gap-1"><span class="w-2 h-2 rounded-sm" style="background:${typeColor(ev.type)}"></span>${escapeHtml(info.label)}</span>`;

      const tdText = document.createElement("td");
      tdText.className = "py-1 px-2";
      if (ev.type === "close") {
        tdText.textContent = `闭合目标：${ev.target_ref || ev.signal_id || "（未指定）"}`;
      } else {
        const inText = document.createElement("input");
        inText.type = "text";
        inText.value = ev.text || "";
        inText.className = "w-full px-1.5 py-0.5 rounded bg-[var(--background)] border border-[var(--border)]";
        inText.addEventListener("change", (e) => {
          e.stopPropagation();
          pushHistory();
          ev.text = inText.value;
          saveDraft();
          renderTimeline();
          renderValidation();
          if (idx === selectedIdx) renderInspector();
        });
        tdText.appendChild(inText);
      }

      const tdMeta = document.createElement("td");
      tdMeta.className = "py-1 px-2 font-mono text-[var(--muted-foreground)] truncate max-w-[120px]";
      tdMeta.textContent = [ev.ref ? `ref:${ev.ref}` : "", ev.cue ? `cue:${ev.cue}` : ""].filter(Boolean).join(" ");

      const tdAct = document.createElement("td");
      tdAct.className = "py-1 px-2 text-right";
      const delBtn = document.createElement("button");
      delBtn.className = "text-[var(--error)] hover:underline";
      delBtn.textContent = "删";
      delBtn.addEventListener("click", (e) => {
        e.stopPropagation();
        selectedIdx = idx;
        deleteSelected();
      });
      tdAct.appendChild(delBtn);

      tr.append(tdTime, tdType, tdText, tdMeta, tdAct);
      tbody.appendChild(tr);
    });
  }

  function renderSettings() {
    const s = track.settings || {};
    document.getElementById("set-env-random").value = s.env_random === true ? "on" : (s.env_random === false ? "off" : "keep");
    document.getElementById("set-ufloor").value = s.params && s.params.u_floor !== undefined ? String(s.params.u_floor) : "";
    document.getElementById("set-beta").value = s.params && s.params.beta !== undefined ? String(s.params.beta) : "";
  }

  function renderValidation() {
    const { errors } = M.validateTrack(track);
    const badge = document.getElementById("validate-badge");
    badge.textContent = String(errors.length);
    badge.className = "px-1.5 rounded-full font-mono bg-[var(--content)] border border-[var(--border)] " + (
      errors.length === 0 ? "text-[var(--success)]" : "text-[var(--error)]"
    );
    const panel = document.getElementById("btab-panel-validate");
    if (errors.length === 0) {
      panel.innerHTML = `<div class="text-[var(--success)] font-medium py-2">✓ 校验通过（${track.events.length} 条事件），可安全保存到库或发送到实验台。</div>`;
    } else {
      panel.innerHTML = errors.map((err) => `<div class="text-[var(--error)] py-0.5">• ${escapeHtml(err)}</div>`).join("");
    }
    return errors;
  }

  function renderJsonSource() {
    document.getElementById("json-source").value = JSON.stringify(track, null, 2);
  }

  function renderAll() {
    renderHeader();
    renderTimeline();
    renderInspector();
    renderEventTable();
    renderSettings();
    renderValidation();
    if (activeBottomTab === "json") renderJsonSource();
  }

  // ---- 轨道库 API ----
  async function refreshOpenDropdown() {
    try {
      const resp = await fetch("/api/tracks");
      const data = await resp.json();
      const sel = document.getElementById("select-open");
      sel.innerHTML = `<option value="">打开轨道…</option>`;
      if (Array.isArray(data.builtin) && data.builtin.length > 0) {
        const g1 = document.createElement("optgroup");
        g1.label = "内置轨道";
        data.builtin.forEach((t) => {
          const o = document.createElement("option");
          o.value = `builtin:${t.id}`;
          o.textContent = `${t.name} (${t.event_count})`;
          g1.appendChild(o);
        });
        sel.appendChild(g1);
      }
      if (Array.isArray(data.user) && data.user.length > 0) {
        const g2 = document.createElement("optgroup");
        g2.label = "我的轨道库";
        data.user.forEach((t) => {
          const o = document.createElement("option");
          o.value = `user:${t.id}`;
          o.textContent = `${t.name} (${t.event_count})`;
          g2.appendChild(o);
        });
        sel.appendChild(g2);
      }
    } catch {
      setStatus("无法拉取轨道库列表", "warn");
    }
  }

  async function saveToLibrary(forceSaveAs = false) {
    const { normalized, errors } = M.validateTrack(track);
    if (errors.length > 0) {
      switchBottomTab("validate");
      setStatus(`校验未通过（${errors.length} 项错误），已禁止保存`, "error");
      return;
    }
    let id = !forceSaveAs && currentOrigin === "user" ? currentId : null;
    if (!id) {
      const suggested = currentOrigin === "user" && currentId ? `${currentId}-copy` : "";
      const input = window.prompt("输入保存的轨道 ID（字母/数字/_/-，留空自动生成）：", suggested);
      if (input === null) return;
      id = input.trim() || null;
    }
    const resp = await fetch("/api/tracks", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id, track: normalized }),
    });
    const res = await resp.json();
    if (!res.ok) {
      setStatus(`保存失败：${res.error || "未知错误"}`, "error");
      return;
    }
    track = res.track || normalized;
    currentId = res.id;
    currentOrigin = "user";
    clearDraft();
    renderAll();
    refreshOpenDropdown();
    setStatus(`已保存到轨道库：${res.id}`, "ok");
  }

  // ---- 实时播放头轮询 ----
  function startPlayPolling(loadedAtMs, durationMs) {
    playState = { loadedAtMs, durationMs: Math.max(durationMs, 1000) };
    if (playPollTimer) clearInterval(playPollTimer);
    const line = document.getElementById("playhead-line");
    line.classList.remove("hidden");

    const poll = async () => {
      try {
        const resp = await fetch("/api/state");
        const st = await resp.json();
        const elapsed = Math.max(0, Number(st.now_ms) - playState.loadedAtMs);
        const { pxPerMs } = getTimelineScale();
        line.style.left = `${Math.round(elapsed * pxPerMs)}px`;
        if (elapsed > playState.durationMs + 5000) {
          clearInterval(playPollTimer);
          playPollTimer = null;
        }
      } catch {}
    };
    poll();
    playPollTimer = setInterval(poll, 500);
  }

  function switchBottomTab(tab) {
    activeBottomTab = tab;
    document.querySelectorAll(".btab-btn").forEach((b) => {
      const act = b.dataset.btab === tab;
      b.className = act
        ? "btab-btn px-2.5 py-1 rounded-md font-semibold bg-[var(--primary)] text-[var(--primary-foreground)] inline-flex items-center gap-1"
        : "btab-btn px-2.5 py-1 rounded-md text-[var(--muted-foreground)] hover:text-[var(--foreground)] inline-flex items-center gap-1";
    });
    ["list", "gen", "settings", "json", "validate"].forEach((k) => {
      document.getElementById(`btab-panel-${k}`).classList.toggle("hidden", k !== tab);
    });
    if (tab === "json") renderJsonSource();
    if (tab === "validate") renderValidation();
  }

  // ---- 绑定事件 ----
  document.getElementById("track-name").addEventListener("input", (e) => {
    track.name = e.target.value;
    saveDraft();
    renderValidation();
  });
  document.getElementById("track-desc").addEventListener("input", (e) => {
    track.description = e.target.value;
    saveDraft();
  });

  document.getElementById("btn-new").addEventListener("click", () => {
    pushHistory();
    track = { name: "新实验轨道", description: "", events: [] };
    currentId = null;
    currentOrigin = "new";
    selectedIdx = -1;
    cursorMs = 0;
    clearDraft();
    renderAll();
    setStatus("已新建空白轨道");
  });

  document.getElementById("select-open").addEventListener("change", async (e) => {
    const val = e.target.value;
    e.target.value = "";
    if (!val) return;
    const [kind, id] = val.split(":");
    const resp = await fetch(`/api/tracks/${kind}/${encodeURIComponent(id)}`);
    if (!resp.ok) { setStatus("加载轨道失败", "error"); return; }
    const data = await resp.json();
    pushHistory();
    track = M.normalize(data);
    currentId = kind === "user" ? id : null;
    currentOrigin = kind;
    selectedIdx = track.events.length > 0 ? 0 : -1;
    cursorMs = 0;
    saveDraft();
    renderAll();
    setStatus(kind === "builtin" ? `已打开内置轨道「${track.name}」（保存时将另存为你的轨道）` : `已打开轨道「${track.name}」`, "ok");
  });

  document.getElementById("btn-save").addEventListener("click", () => saveToLibrary(false));
  document.getElementById("btn-save-as").addEventListener("click", () => saveToLibrary(true));

  document.getElementById("input-import-file").addEventListener("change", (e) => {
    const file = e.target.files && e.target.files[0];
    e.target.value = "";
    if (!file) return;
    const reader = new FileReader();
    reader.onload = () => {
      try {
        const parsed = JSON.parse(String(reader.result));
        const { normalized, errors } = M.validateTrack(parsed);
        pushHistory();
        track = normalized;
        currentId = null;
        currentOrigin = "new";
        selectedIdx = track.events.length > 0 ? 0 : -1;
        saveDraft();
        renderAll();
        if (errors.length > 0) {
          switchBottomTab("validate");
          setStatus(`已导入，但存在 ${errors.length} 项校验错误`, "warn");
        } else {
          setStatus(`已导入「${track.name}」`, "ok");
        }
      } catch {
        setStatus("导入失败：JSON 解析错误", "error");
      }
    };
    reader.readAsText(file, "utf-8");
  });

  document.getElementById("btn-export").addEventListener("click", () => {
    const { normalized } = M.validateTrack(track);
    const blob = new Blob([JSON.stringify(normalized, null, 2)], { type: "application/json" });
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = `${currentId || normalized.name || "track"}.json`;
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 1000);
    setStatus("已导出 JSON 文件");
  });

  document.getElementById("btn-undo").addEventListener("click", undo);
  document.getElementById("btn-redo").addEventListener("click", redo);

  document.getElementById("btn-send-play").addEventListener("click", async () => {
    const { normalized, errors } = M.validateTrack(track);
    if (errors.length > 0) {
      switchBottomTab("validate");
      setStatus(`校验未通过（${errors.length} 项错误），已禁止发送`, "error");
      return;
    }
    try {
      if (document.getElementById("chk-reset-before-play").checked) {
        await fetch("/api/command", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ cmd: "reset" }),
        });
      }
      const resp = await fetch("/api/command", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ cmd: "load_track", track: normalized }),
      });
      const res = await resp.json();
      if (!res.ok) {
        setStatus(`发送失败：${res.error || "未知错误"}`, "error");
        return;
      }
      startPlayPolling(res.loaded_at_ms, res.duration_ms || 0);
      setStatus(`已发送到实验台（${res.event_count} 条事件，时长 ${M.formatTime(res.duration_ms || 0)}）`, "ok");
    } catch {
      setStatus("无法连接实验台服务", "error");
    }
  });

  document.getElementById("btn-theme-toggle").addEventListener("click", () => {
    document.documentElement.classList.toggle("light");
    initPaletteAndHeaders();
    renderTimeline();
    renderEventTable();
  });

  document.querySelectorAll(".zoom-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      zoomMode = btn.dataset.zoom === "fit" ? "fit" : Number(btn.dataset.zoom);
      document.querySelectorAll(".zoom-btn").forEach((b) => {
        const act = (b.dataset.zoom === "fit" ? "fit" : Number(b.dataset.zoom)) === zoomMode;
        b.className = act
          ? "zoom-btn px-2 py-0.5 rounded font-semibold bg-[var(--primary)] text-[var(--primary-foreground)]"
          : "zoom-btn px-2 py-0.5 rounded border border-[var(--border)] bg-[var(--content)]";
      });
      renderTimeline();
    });
  });

  document.getElementById("select-snap").addEventListener("change", (e) => {
    snapMs = Number(e.target.value) || 100;
  });

  document.getElementById("timeline-ruler").addEventListener("click", (e) => {
    const rect = e.currentTarget.getBoundingClientRect();
    const { pxPerMs } = getTimelineScale();
    let t = (e.clientX - rect.left) / pxPerMs;
    if (!e.altKey) t = Math.round(t / snapMs) * snapMs;
    cursorMs = Math.max(0, Math.round(t));
    renderHeader();
    renderTimeline();
  });

  // 右栏属性编辑
  document.getElementById("btn-dup-event").addEventListener("click", duplicateSelected);
  document.getElementById("btn-del-event").addEventListener("click", deleteSelected);

  document.getElementById("prop-time").addEventListener("change", (e) => {
    if (selectedIdx < 0) return;
    const ms = M.parseTime(e.target.value);
    if (ms === null) { setStatus("时间格式无效", "error"); renderInspector(); return; }
    pushHistory();
    const ev = track.events[selectedIdx];
    ev.at = ms;
    track.events = M.sortEvents(track.events);
    selectedIdx = track.events.indexOf(ev);
    saveDraft();
    renderAll();
  });
  document.getElementById("prop-type").addEventListener("change", (e) => {
    if (selectedIdx < 0) return;
    pushHistory();
    const ev = track.events[selectedIdx];
    ev.type = e.target.value;
    if (ev.type === "close") {
      delete ev.text;
      if (!ev.target_ref && !ev.signal_id) ev.target_ref = M.collectRefs(track)[0] || "";
    } else if (!ev.text) {
      ev.text = "";
    }
    saveDraft();
    renderAll();
  });
  document.getElementById("prop-text").addEventListener("input", (e) => {
    if (selectedIdx < 0) return;
    track.events[selectedIdx].text = e.target.value;
    saveDraft();
    renderTimeline();
    renderEventTable();
    renderValidation();
  });
  document.getElementById("prop-cue").addEventListener("input", (e) => {
    if (selectedIdx < 0) return;
    const val = e.target.value.trim();
    if (val) track.events[selectedIdx].cue = val;
    else delete track.events[selectedIdx].cue;
    saveDraft();
    renderEventTable();
  });
  document.getElementById("prop-offset-hours").addEventListener("change", (e) => {
    if (selectedIdx < 0) return;
    const h = Math.max(0, Number(e.target.value) || 0);
    pushHistory();
    track.events[selectedIdx].last_fired_offset_ms = Math.round(h * 3600 * 1000);
    saveDraft();
    renderValidation();
  });
  document.getElementById("prop-ref").addEventListener("change", (e) => {
    if (selectedIdx < 0) return;
    pushHistory();
    const val = e.target.value.trim();
    if (val) track.events[selectedIdx].ref = val;
    else delete track.events[selectedIdx].ref;
    saveDraft();
    renderAll();
  });
  document.getElementById("prop-target-ref").addEventListener("change", (e) => {
    if (selectedIdx < 0) return;
    pushHistory();
    if (e.target.value) track.events[selectedIdx].target_ref = e.target.value;
    else delete track.events[selectedIdx].target_ref;
    saveDraft();
    renderAll();
  });
  document.getElementById("prop-signal-id").addEventListener("change", (e) => {
    if (selectedIdx < 0) return;
    pushHistory();
    const val = e.target.value.trim();
    if (val) track.events[selectedIdx].signal_id = val;
    else delete track.events[selectedIdx].signal_id;
    saveDraft();
    renderValidation();
  });
  document.getElementById("prop-note").addEventListener("input", (e) => {
    if (selectedIdx < 0) return;
    const val = e.target.value;
    if (val.trim()) track.events[selectedIdx].note = val;
    else delete track.events[selectedIdx].note;
    saveDraft();
  });

  // 底部标签页
  document.querySelectorAll(".btab-btn").forEach((b) => {
    b.addEventListener("click", () => switchBottomTab(b.dataset.btab));
  });

  // 批量生成器预览与追加
  function updateGenPreview() {
    const startMs = M.parseTime(document.getElementById("gen-start").value) ?? 0;
    const intMs = M.parseTime(document.getElementById("gen-interval").value) ?? 0;
    const count = Math.floor(Number(document.getElementById("gen-count").value) || 0);
    const el = document.getElementById("gen-preview");
    if (intMs <= 0 || count <= 0) { el.textContent = "请输入有效的间隔与条数"; return; }
    if (count > M.MAX_GEN_EVENTS) { el.textContent = `超出单次上限 ${M.MAX_GEN_EVENTS} 条`; return; }
    const endMs = startMs + (count - 1) * intMs;
    el.textContent = `将生成 ${count} 条事件（${M.formatTime(startMs)} ~ ${M.formatTime(endMs)}）`;
  }
  ["gen-start", "gen-interval", "gen-count"].forEach((id) => {
    document.getElementById(id).addEventListener("input", updateGenPreview);
  });
  document.getElementById("btn-gen-append").addEventListener("click", () => {
    const type = document.getElementById("gen-type").value;
    const textTemplate = document.getElementById("gen-text").value;
    const start = M.parseTime(document.getElementById("gen-start").value);
    const interval = M.parseTime(document.getElementById("gen-interval").value);
    const count = Number(document.getElementById("gen-count").value);
    if (start === null || interval === null || interval <= 0) {
      setStatus("生成器的开始时间或间隔格式无效", "error");
      return;
    }
    try {
      const added = M.expandGenerator({ type, textTemplate, start, interval, count });
      pushHistory();
      track.events = M.sortEvents(track.events.concat(added));
      saveDraft();
      renderAll();
      setStatus(`已追加 ${added.length} 条批量事件`, "ok");
    } catch (err) {
      setStatus(err.message || String(err), "error");
    }
  });

  // 实验条件
  function applySettingsFromUI() {
    const envVal = document.getElementById("set-env-random").value;
    const ufRaw = document.getElementById("set-ufloor").value.trim();
    const btRaw = document.getElementById("set-beta").value.trim();
    const settings = {};
    if (envVal === "on") settings.env_random = true;
    else if (envVal === "off") settings.env_random = false;
    const params = {};
    if (ufRaw !== "") params.u_floor = Number(ufRaw);
    if (btRaw !== "") params.beta = Number(btRaw);
    if (Object.keys(params).length > 0) settings.params = params;
    if (Object.keys(settings).length > 0) track.settings = settings;
    else delete track.settings;
    saveDraft();
    renderValidation();
  }
  ["set-env-random", "set-ufloor", "set-beta"].forEach((id) => {
    document.getElementById(id).addEventListener("change", applySettingsFromUI);
  });

  // JSON 源码双向同步
  document.getElementById("btn-json-refresh").addEventListener("click", renderJsonSource);
  document.getElementById("btn-json-apply").addEventListener("click", () => {
    let parsed;
    try { parsed = JSON.parse(document.getElementById("json-source").value); }
    catch { setStatus("JSON 语法错误，未应用", "error"); return; }
    const { normalized, errors } = M.validateTrack(parsed);
    if (errors.length > 0) {
      switchBottomTab("validate");
      track = normalized;
      renderValidation();
      setStatus(`校验未通过（${errors.length} 项错误）`, "error");
      return;
    }
    pushHistory();
    track = normalized;
    selectedIdx = track.events.length > 0 ? 0 : -1;
    saveDraft();
    renderAll();
    setStatus("已应用 JSON 源码", "ok");
  });

  // 键盘快捷键
  window.addEventListener("keydown", (e) => {
    const tag = (e.target && e.target.tagName) ? e.target.tagName.toLowerCase() : "";
    const inField = tag === "input" || tag === "textarea" || tag === "select";
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "z" && !inField) {
      e.preventDefault();
      if (e.shiftKey) redo(); else undo();
    } else if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "y" && !inField) {
      e.preventDefault();
      redo();
    } else if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "d" && !inField) {
      e.preventDefault();
      duplicateSelected();
    } else if (e.key === "Delete" && !inField) {
      e.preventDefault();
      deleteSelected();
    }
  });

  window.addEventListener("resize", renderTimeline);

  // 草稿恢复提示
  function checkDraft() {
    try {
      const raw = localStorage.getItem(DRAFT_KEY);
      if (!raw) return;
      const saved = JSON.parse(raw);
      if (!saved || !saved.track || !Array.isArray(saved.track.events)) return;
      if (saved.track.events.length === 0 && saved.track.name === "新实验轨道") return;
      const banner = document.getElementById("draft-banner");
      banner.classList.remove("hidden");
      document.getElementById("btn-draft-restore").onclick = () => {
        track = M.normalize(saved.track);
        currentId = saved.currentId || null;
        currentOrigin = saved.currentOrigin || "new";
        selectedIdx = track.events.length > 0 ? 0 : -1;
        banner.classList.add("hidden");
        renderAll();
        setStatus("已恢复本地草稿", "ok");
      };
      document.getElementById("btn-draft-discard").onclick = () => {
        clearDraft();
        banner.classList.add("hidden");
      };
    } catch {}
  }

  // 启动
  initPaletteAndHeaders();
  updateGenPreview();
  renderAll();
  refreshOpenDropdown();
  checkDraft();
})();

