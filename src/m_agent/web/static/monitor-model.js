/* Pure projection of recorded change events and subject advances. Never builds history from polling. */
(function (root, factory) {
  "use strict";
  const api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  if (root) root.MonitorModel = api;
})(typeof window !== "undefined" ? window : typeof globalThis !== "undefined" ? globalThis : this, function () {
  "use strict";

  const array = (value) => Array.isArray(value) ? value : [];
  const object = (value) => value && typeof value === "object" && !Array.isArray(value) ? value : null;
  const finite = (value) => typeof value === "number" && Number.isFinite(value);
  const text = (value) => value === null || value === undefined ? "" : String(value);
  const ids = (value) => [...new Set(array(value).filter((id) => typeof id === "string" && id))];
  const statusLabels = {
    open: "推进中", waiting: "等待条件", resolved: "目标已达成", abandoned: "已放弃",
    active: "运行中", running: "运行中", pending: "待推进", stopped: "已停止", stopping: "停止中",
    created: "创建事务", advanced: "推进事务", succeeded: "成功", failed: "失败", cancelled: "已取消",
    understand: "形成理解", update: "更新理解", resolve: "目标判断", wait: "等待", act: "执行选择"
  };
  const label = (value) => statusLabels[value] || text(value) || "未记录";

  function normalizeThreshold(value) {
    const number = typeof value === "string" && value.trim() ? Number(value) : value;
    return finite(number) ? Math.max(0, Math.min(100, number)) : 10;
  }

  function project(state, threshold = 10) {
    state = object(state) || {};
    const monitor = object(state.monitor);
    const result = {
      available: monitor?.schema_version === 2,
      frames: [], steps: [], affairs: [], frame_refs: {}, segments: [],
      retention: object(monitor?.retention) || {},
      threshold: normalizeThreshold(threshold),
      threshold_metric: monitor?.threshold?.metric || "changed_item_ratio",
      latest_frame_id: monitor?.latest_frame_id || null,
      sampled_count: finite(monitor?.sampled_count) ? monitor.sampled_count : 0,
      unchanged_count: finite(monitor?.unchanged_count) ? monitor.unchanged_count : 0,
      advance_count: finite(monitor?.advance_count) ? monitor.advance_count : 0
    };
    // An old server's current PSS and audit summaries cannot reconstruct sampling or before/after history.
    if (!result.available) return result;

    const frameIndex = new Map();
    function frameRecord(raw, retainedOnly) {
      if (!object(raw) || typeof raw.frame_id !== "string" || !raw.frame_id) return null;
      const baseline = raw.baseline === true;
      const score = finite(raw.score) ? raw.score : null;
      const diff = array(raw.diff);
      return {
        id: text(raw.event_id || raw.frame_id),
        ordinal: finite(raw.ordinal) ? raw.ordinal : null,
        frame_id: raw.frame_id,
        previous_frame_id: raw.previous_frame_id || null,
        score, baseline,
        exceeded: !baseline && score !== null && score > result.threshold,
        changed_count: finite(raw.changed_count) ? raw.changed_count : null,
        total_count: finite(raw.total_count) ? raw.total_count : null,
        comparison_unavailable: raw.comparison_unavailable === true,
        diff_retained: raw.diff_retained !== false,
        frame: object(raw.frame), diff, advances: [], retained_only: retainedOnly, raw
      };
    }

    // Referenced frames remain inspectable but do not become extra change-axis nodes.
    for (const raw of Object.values(object(monitor.frame_refs) || {})) {
      const frame = frameRecord(raw, true);
      if (frame) frameIndex.set(frame.frame_id, frame);
    }
    for (const raw of array(monitor.frames)) {
      const frame = frameRecord(raw, false);
      if (!frame) continue;
      // Initial baseline is explicit. An unchanged sample is not a change event.
      if (!frame.baseline && !(frame.score > 0 || frame.changed_count > 0 || frame.diff.length)) continue;
      if (result.frames.some((item) => item.frame_id === frame.frame_id)) continue;
      frameIndex.set(frame.frame_id, frame);
      result.frames.push(frame);
    }
    result.frames.sort((left, right) => (left.ordinal ?? Infinity) - (right.ordinal ?? Infinity));

    const affairIndex = new Map();
    function ensureAffair(id, snapshot) {
      if (typeof id !== "string" || !id) return null;
      if (!affairIndex.has(id)) affairIndex.set(id, {
        id, title: text(snapshot?.title || id), status: snapshot?.status || "unknown",
        after: object(snapshot), segments: [], has_history: false, current_recorded: false
      });
      return affairIndex.get(id);
    }

    const recordedAdvances = array(monitor.advances).filter((raw) => object(raw) && finite(raw.step));
    recordedAdvances.sort((left, right) => left.step - right.step);
    const advanceIds = new Set();
    for (const raw of recordedAdvances) {
      const id = text(raw.advance_id);
      if (!id || advanceIds.has(id)) continue;
      advanceIds.add(id);
      const step = {
        id, step: raw.step, run_id: raw.run_id || null,
        frame_link_semantics: text(raw.frame_link_semantics),
        frame_ids: ids(raw.frame_ids), read_frame_id: raw.read_frame_id || null,
        trigger_frame_ids: ids(raw.trigger_frame_ids), basis_frame_ids: ids(raw.basis_frame_ids),
        segments: [], raw
      };
      const stepAffairs = new Set();
      for (const change of array(raw.affairs)) {
        if (!object(change) || stepAffairs.has(change.affair_id)) continue;
        const after = object(change.after), before = object(change.before);
        const affair = ensureAffair(change.affair_id, after || before || change);
        if (!affair) continue;
        stepAffairs.add(affair.id);
        const segment = {
          id: JSON.stringify([id, affair.id]), advance_id: id, affair_id: affair.id,
          title: text(change.title || after?.title || before?.title || affair.id),
          step: raw.step, run_id: raw.run_id || null, kind: text(change.kind),
          frame_link_semantics: text(change.frame_link_semantics || raw.frame_link_semantics),
          summary: text(change.summary), before, after,
          // Only the affair's recorded associations establish an effect on that affair.
          // A run may read a frame or use it for another affair without it advancing this one.
          frame_ids: ids(change.frame_ids),
          read_frame_id: raw.read_frame_id || null,
          trigger_frame_ids: ids(change.trigger_frame_ids), basis_frame_ids: ids(change.basis_frame_ids),
          evidence_ids: ids(change.evidence_ids), raw: change
        };
        segment.missing_frame_ids = segment.frame_ids.filter((frameId) => !frameIndex.has(frameId));
        step.segments.push(segment);
        result.segments.push(segment);
        affair.segments.push(segment);
        affair.has_history = true;
        if (after) {
          affair.after = after;
          affair.title = text(after.title || change.title || affair.title);
          affair.status = after.status || affair.status;
        }
        for (const frameId of segment.frame_ids) {
          const frame = frameIndex.get(frameId);
          if (frame) frame.advances.push(segment);
        }
      }
      result.steps.push(step);
    }

    // Current workspace objects provide the row's latest state, never historical segment snapshots.
    for (const raw of array(state.affairs)) {
      if (!object(raw)) continue;
      const affair = ensureAffair(raw.affair_id, raw);
      if (!affair) continue;
      affair.current_recorded = true;
      affair.after = raw;
      affair.title = text(raw.title || affair.title);
      affair.status = raw.status || affair.status;
    }
    result.affairs = [...affairIndex.values()];
    // Keep recorded order, independent of timestamps, and put current-only objects after history rows.
    result.affairs.sort((left, right) => (left.segments[0]?.step ?? Infinity) - (right.segments[0]?.step ?? Infinity));
    result.frame_refs = Object.fromEntries(frameIndex);
    return result;
  }

  const lookupFrame = (projected, frameId) => Object.hasOwn(projected?.frame_refs || {}, frameId)
    ? projected.frame_refs[frameId] : null;
  const findSegment = (projected, segmentId) => array(projected?.segments).find((segment) => segment.id === segmentId) || null;

  return {project, label, normalizeThreshold, lookupFrame, findSegment};
});
