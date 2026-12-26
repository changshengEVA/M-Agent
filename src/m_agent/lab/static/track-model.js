/* M-Agent Track Model (zero DOM dependencies; validation matches Python lab/tracks.py) */
(() => {
  "use strict";

  const DAY_MS = 24 * 3600 * 1000;
  const MAX_TRACK_AT_MS = 7 * DAY_MS;
  const MAX_TRACK_EVENTS = 5000;
  const MAX_GEN_EVENTS = 2000;
  const REF_NAME_RE = /^[A-Za-z0-9_\-\u4e00-\u9fff]{1,32}$/;

  const EVENT_TYPES = [
    {
      key: "dialog",
      label: "对话",
      color: "#22D3EE",
      lightColor: "#0891B2",
      desc: "外部对话输入（u0=0.85, τP=6s；含“？”会生成未闭合疑问）",
      needsText: true,
    },
    {
      key: "env",
      label: "环境",
      color: "#38BDF8",
      lightColor: "#0284C7",
      desc: "普通环境变化脉冲（u0=0.62, τP=5s）",
      needsText: true,
    },
    {
      key: "work_error",
      label: "工作区报错",
      color: "#FB7185",
      lightColor: "#E11D48",
      desc: "高显著报错刺激（u0=0.80, τP=6s）",
      needsText: true,
    },
    {
      key: "intention",
      label: "临时意图",
      color: "#60A5FA",
      lightColor: "#2563EB",
      desc: "分钟～小时级未竟任务，可填触发线索 cue 与引用名 ref",
      needsText: true,
    },
    {
      key: "drive",
      label: "长期倾向",
      color: "#FBBF24",
      lightColor: "#D97706",
      desc: "周～月级底色关切，静夜 Θ 回落时自然浮现，可设 ref",
      needsText: true,
    },
    {
      key: "memory",
      label: "记忆种子",
      color: "#34D399",
      lightColor: "#059669",
      desc: "写入可立即被联想检索的种子记忆（不触发当前广播）",
      needsText: true,
    },
    {
      key: "close",
      label: "闭合信号",
      color: "#A78BFA",
      lightColor: "#7C3AED",
      desc: "将指定 ref（或 signal_id）的未闭合开关 κ 置为 0",
      needsText: false,
    },
  ];

  const EVENT_TYPE_MAP = Object.fromEntries(EVENT_TYPES.map((t) => [t.key, t]));
  const ALLOWED_TYPES = new Set(EVENT_TYPES.map((t) => t.key));

  function parseTime(input) {
    if (typeof input === "number" && Number.isFinite(input)) {
      const ms = Math.round(input);
      return ms >= 0 ? ms : null;
    }
    if (typeof input !== "string") return null;
    const s = input.trim().toLowerCase();
    if (!s) return null;

    // 1500ms
    let m = s.match(/^(\d+(?:\.\d+)?)\s*ms$/);
    if (m) return Math.round(parseFloat(m[1]));

    // 83.5s
    m = s.match(/^(\d+(?:\.\d+)?)\s*s$/);
    if (m) return Math.round(parseFloat(m[1]) * 1000);

    // 1:02:03 or 1:02:03.5
    m = s.match(/^(\d+):(\d{1,2}):(\d{1,2}(?:\.\d+)?)$/);
    if (m) {
      const h = parseInt(m[1], 10);
      const min = parseInt(m[2], 10);
      const sec = parseFloat(m[3]);
      if (min >= 60 || sec >= 60) return null;
      return Math.round((h * 3600 + min * 60 + sec) * 1000);
    }

    // 1:23.5
    m = s.match(/^(\d+):(\d{1,2}(?:\.\d+)?)$/);
    if (m) {
      const min = parseInt(m[1], 10);
      const sec = parseFloat(m[2]);
      if (sec >= 60) return null;
      return Math.round((min * 60 + sec) * 1000);
    }

    // Pure number => seconds
    m = s.match(/^(\d+(?:\.\d+)?)$/);
    if (m) return Math.round(parseFloat(m[1]) * 1000);

    return null;
  }

  function formatTime(ms) {
    const safe = Math.max(0, Math.round(Number(ms) || 0));
    const totalSec = Math.floor(safe / 1000);
    const remMs = safe % 1000;
    const h = Math.floor(totalSec / 3600);
    const m = Math.floor((totalSec % 3600) / 60);
    const s = totalSec % 60;
    const msPart = remMs > 0 ? `.${String(remMs).padStart(3, "0").replace(/0+$/, "")}` : "";
    if (h > 0) {
      return `${h}:${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}${msPart}`;
    }
    if (m > 0) {
      return `${m}:${String(s).padStart(2, "0")}${msPart}`;
    }
    return `${s}${msPart}s`;
  }

  function sortEvents(events) {
    return events
      .map((ev, idx) => ({ ev, idx }))
      .sort((a, b) => (Number(a.ev.at) - Number(b.ev.at)) || (a.idx - b.idx))
      .map((item) => item.ev);
  }

  function collectRefs(track) {
    const refs = new Set();
    const events = track && Array.isArray(track.events) ? track.events : [];
    events.forEach((ev) => {
      if (ev && (ev.type === "intention" || ev.type === "drive") && typeof ev.ref === "string" && ev.ref.trim()) {
        refs.add(ev.ref.trim());
      }
    });
    return Array.from(refs);
  }

  function validateTrack(track) {
    const errors = [];
    if (!track || typeof track !== "object" || Array.isArray(track)) {
      return { normalized: { name: "未命名轨道", description: "", events: [] }, errors: ["轨道必须是 JSON 对象"] };
    }

    let name = "未命名轨道";
    if (track.name === undefined || track.name === null || (typeof track.name === "string" && !track.name.trim())) {
      name = "未命名轨道";
    } else if (typeof track.name === "string") {
      name = track.name.trim();
      if (name.length > 80) errors.push("轨道名称不能超过 80 个字符");
    } else {
      errors.push("轨道名称必须是字符串");
    }

    let description = "";
    if (track.description === undefined || track.description === null) {
      description = "";
    } else if (typeof track.description === "string") {
      description = track.description.trim();
      if (description.length > 500) errors.push("轨道描述不能超过 500 个字符");
    } else {
      errors.push("轨道描述必须是字符串");
    }

    if (!Array.isArray(track.events)) {
      errors.push("events 必须是列表");
      return { normalized: { name, description, events: [] }, errors };
    }
    if (track.events.length > MAX_TRACK_EVENTS) {
      errors.push(`events 数量不能超过 ${MAX_TRACK_EVENTS} 条（当前 ${track.events.length} 条）`);
    }

    const packed = [];
    const limit = Math.min(track.events.length, MAX_TRACK_EVENTS);
    for (let i = 0; i < limit; i++) {
      const raw = track.events[i];
      const label = `事件 #${i + 1}`;
      if (!raw || typeof raw !== "object" || Array.isArray(raw)) {
        errors.push(`${label} 必须是对象`);
        continue;
      }

      let atMs = 0;
      if (typeof raw.at !== "number" || !Number.isInteger(raw.at)) {
        errors.push(`${label} 的 at 必须是整数毫秒`);
      } else if (raw.at < 0 || raw.at > MAX_TRACK_AT_MS) {
        errors.push(`${label} 的 at 必须在 0 ~ ${MAX_TRACK_AT_MS} ms 之间`);
        atMs = Math.max(0, Math.min(MAX_TRACK_AT_MS, raw.at));
      } else {
        atMs = raw.at;
      }

      if (typeof raw.type !== "string" || !ALLOWED_TYPES.has(raw.type.trim())) {
        errors.push(`${label} 的 type 无效：${String(raw.type)}`);
        continue;
      }
      const evType = raw.type.trim();
      const out = { at: atMs, type: evType };

      if (evType !== "close") {
        if (typeof raw.text !== "string" || !raw.text.trim()) {
          errors.push(`${label}（${evType}）缺少非空 text`);
          out.text = "";
        } else {
          const text = raw.text.trim();
          if (text.length > 500) errors.push(`${label} 的 text 不能超过 500 个字符`);
          out.text = text;
        }
      } else {
        const targetRef = raw.target_ref ? String(raw.target_ref).trim() : "";
        const signalId = raw.signal_id ? String(raw.signal_id).trim() : "";
        if (!targetRef && !signalId) {
          errors.push(`${label}（close）必须指定 target_ref 或 signal_id 之一`);
        }
        if (targetRef) {
          if (!REF_NAME_RE.test(targetRef)) errors.push(`${label} 的 target_ref 格式无效：${targetRef}`);
          out.target_ref = targetRef;
        }
        if (signalId) out.signal_id = signalId;
      }

      if (evType === "intention") {
        if (raw.cue !== undefined && raw.cue !== null && String(raw.cue).trim()) {
          out.cue = String(raw.cue).trim();
        }
        if (raw.ref !== undefined && raw.ref !== null && String(raw.ref).trim()) {
          const r = String(raw.ref).trim();
          if (!REF_NAME_RE.test(r)) errors.push(`${label} 的 ref 格式无效：${r}`);
          else out.ref = r;
        }
      }

      if (evType === "drive") {
        if (raw.last_fired_offset_ms !== undefined && raw.last_fired_offset_ms !== null) {
          if (typeof raw.last_fired_offset_ms !== "number" || !Number.isInteger(raw.last_fired_offset_ms) || raw.last_fired_offset_ms < 0) {
            errors.push(`${label} 的 last_fired_offset_ms 必须为 >= 0 的整数`);
          } else {
            out.last_fired_offset_ms = raw.last_fired_offset_ms;
          }
        }
        if (raw.ref !== undefined && raw.ref !== null && String(raw.ref).trim()) {
          const r = String(raw.ref).trim();
          if (!REF_NAME_RE.test(r)) errors.push(`${label} 的 ref 格式无效：${r}`);
          else out.ref = r;
        }
      }

      if (raw.note !== undefined && raw.note !== null && String(raw.note).trim()) {
        out.note = String(raw.note).trim().slice(0, 300);
      }

      packed.push({ atMs, idx: i, out });
    }

    packed.sort((a, b) => (a.atMs - b.atMs) || (a.idx - b.idx));
    const normalized = {
      name,
      description,
      events: packed.map((x) => x.out),
    };

    if (track.settings !== undefined && track.settings !== null) {
      if (typeof track.settings !== "object" || Array.isArray(track.settings)) {
        errors.push("settings 必须是对象");
      } else {
        const sOut = {};
        if (track.settings.env_random !== undefined && track.settings.env_random !== null) {
          if (typeof track.settings.env_random !== "boolean") {
            errors.push("settings.env_random 必须是布尔值");
          } else {
            sOut.env_random = track.settings.env_random;
          }
        }
        if (track.settings.params !== undefined && track.settings.params !== null) {
          if (typeof track.settings.params !== "object" || Array.isArray(track.settings.params)) {
            errors.push("settings.params 必须是对象");
          } else {
            const pOut = {};
            const ranges = { u_floor: [0.01, 0.60], beta: [0.0, 1.0] };
            for (const [k, [lo, hi]] of Object.entries(ranges)) {
              if (track.settings.params[k] !== undefined && track.settings.params[k] !== null) {
                const v = track.settings.params[k];
                if (typeof v !== "number" || !Number.isFinite(v)) {
                  errors.push(`settings.params.${k} 必须是有限数字`);
                } else if (v < lo || v > hi) {
                  errors.push(`settings.params.${k} 必须在 ${lo} ~ ${hi} 之间`);
                } else {
                  pOut[k] = v;
                }
              }
            }
            if (Object.keys(pOut).length > 0) sOut.params = pOut;
          }
        }
        if (Object.keys(sOut).length > 0) normalized.settings = sOut;
      }
    }

    return { normalized, errors };
  }

  function normalize(track) {
    return validateTrack(track).normalized;
  }

  function expandGenerator({ type, textTemplate, start, interval, count, end, extra }) {
    if (!ALLOWED_TYPES.has(type)) throw new Error(`无效事件类型：${type}`);
    const startMs = Math.max(0, Math.round(Number(start) || 0));
    const stepMs = Math.round(Number(interval) || 0);
    if (stepMs <= 0) throw new Error("间隔必须大于 0 ms");

    let n = 0;
    if (count !== undefined && count !== null && count !== "") {
      n = Math.floor(Number(count));
    } else if (end !== undefined && end !== null && end !== "") {
      const endMs = Math.round(Number(end));
      if (endMs < startMs) return [];
      n = Math.floor((endMs - startMs) / stepMs) + 1;
    }
    if (!Number.isFinite(n) || n <= 0) return [];
    if (n > MAX_GEN_EVENTS) throw new Error(`单次最多生成 ${MAX_GEN_EVENTS} 条（当前 ${n} 条）`);

    const tmpl = String(textTemplate || "");
    const out = [];
    for (let i = 0; i < n; i++) {
      const at = startMs + i * stepMs;
      if (at > MAX_TRACK_AT_MS) break;
      const ev = { at, type };
      if (type !== "close") {
        ev.text = tmpl.replace(/\{i\}/g, String(i + 1));
      }
      if (extra && typeof extra === "object") {
        Object.assign(ev, extra);
      }
      out.push(ev);
    }
    return out;
  }

  globalThis.MAgentTrackModel = {
    DAY_MS,
    MAX_TRACK_AT_MS,
    MAX_TRACK_EVENTS,
    MAX_GEN_EVENTS,
    EVENT_TYPES,
    EVENT_TYPE_MAP,
    parseTime,
    formatTime,
    sortEvents,
    collectRefs,
    validateTrack,
    normalize,
    expandGenerator,
  };
})();

