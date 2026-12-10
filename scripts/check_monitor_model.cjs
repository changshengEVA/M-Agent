"use strict";

// Semantic checks: ordinal axes and explicit recorded relations, without reconstructed history.
const assert = require("node:assert/strict");
const model = require("../src/m_agent/web/static/monitor-model.js");
let checks = 0;
function check(name, run) { run(); checks++; console.log("ok " + checks + " - " + name); }
const monitor = (data = {}, affairs = []) => ({monitor: {schema_version: 2, frames: [], advances: [], ...data}, affairs});
const frame = (id, ordinal, score, extra = {}) => ({event_id: "event-" + id, frame_id: id, ordinal, score,
  baseline: false, changed_count: score ? 1 : 0, total_count: 10, frame: {frame_id: id, content: id}, diff: [], ...extra});
const affair = (id, extra = {}) => ({affair_id: id, title: id, status: "open", ...extra});
const change = (id, extra = {}) => ({affair_id: id, kind: "advanced", before: affair(id), after: affair(id),
  summary: "advance " + id, frame_ids: [], ...extra});
const advance = (id, step, affairs, extra = {}) => ({advance_id: id, step, run_id: "run-1", affairs, ...extra});

check("legacy state cannot fabricate per-sampling records or affair history", () => {
  const legacy = {pss: {frame_id: "latest"}, affairs: [affair("a")], execution_audit: [{event: "affair_updated"}]};
  assert.equal(model.project(legacy).available, false);
  assert.deepEqual(model.project(legacy).frames, []);
  assert.deepEqual(model.project(legacy).steps, []);
  assert.deepEqual(model.project(legacy).affairs, []);
  assert.equal(model.project({monitor: {schema_version: 1}}).available, false);
  assert.equal(model.project(monitor()).available, true);
});

check("an unchanged sample is absent and an initial baseline is explicit", () => {
  const p = model.project(monitor({frames: [frame("baseline", 1, 100, {baseline: true}), frame("same", 2, 0), frame("changed", 3, 5)]}));
  assert.deepEqual(p.frames.map((item) => item.frame_id), ["baseline", "changed"]);
  assert.equal(p.frames[0].baseline, true);
  assert.equal(p.frames[0].exceeded, false);
  assert.equal(p.frames[1].baseline, false);
});

check("strictly greater threshold and display-only adjustment", () => {
  const source = monitor({frames: [frame("under", 1, 9), frame("equal", 2, 10), frame("over", 3, 11)]});
  const before = JSON.stringify(source);
  assert.deepEqual(model.project(source).frames.map((item) => item.exceeded), [false, false, true]);
  assert.deepEqual(model.project(source, 9).frames.map((item) => item.exceeded), [false, true, true]);
  assert.equal(JSON.stringify(source), before);
  assert.equal(model.normalizeThreshold("12"), 12);
  assert.equal(model.normalizeThreshold("invalid"), 10);
  assert.equal(model.normalizeThreshold(-1), 0);
  assert.equal(model.normalizeThreshold(101), 100);
});

check("event and advance ordering uses recorded ordinals with no wall-clock inference", () => {
  const p = model.project(monitor({frames: [frame("later", 14, 5, {time: 0}), frame("earlier", 2, 5, {time: 99999})],
    advances: [advance("later", 30, []), advance("earlier", 9, [])]}));
  assert.deepEqual(p.frames.map((item) => item.ordinal), [2, 14]);
  assert.deepEqual(p.steps.map((item) => item.step), [9, 30]);
  assert.ok(p.frames.every((item) => !("time" in item)));
});

check("adjacent advances on one affair retain separate before/after endpoints", () => {
  const first = affair("a", {understanding: "before"}), second = affair("a", {understanding: "middle"}), last = affair("a", {status: "waiting"});
  const p = model.project(monitor({advances: [
    advance("step-a", 1, [change("a", {kind: "created", before: null, after: second})]),
    advance("step-b", 2, [change("a", {before: second, after: last})])
  ]}, [first]));
  assert.equal(p.affairs.length, 1);
  assert.equal(p.affairs[0].segments.length, 2);
  const [a, b] = p.affairs[0].segments;
  assert.notEqual(a.id, b.id);
  assert.equal(a.before, null);
  assert.deepEqual(a.after, second);
  assert.deepEqual(b.before, second);
  assert.deepEqual(b.after, last);
  assert.deepEqual(p.affairs[0].after, first, "row uses current state without replacing recorded endpoint snapshots");
});

check("one advance can affect multiple affairs in the same step", () => {
  const p = model.project(monitor({advances: [advance("both", 7, [change("a"), change("b")])]}));
  assert.equal(p.steps.length, 1);
  assert.equal(p.steps[0].segments.length, 2);
  assert.deepEqual(p.affairs.map((item) => item.segments[0].step), [7, 7]);
});

check("frame association is exact and affair-specific; reading is not causal", () => {
  const p = model.project(monitor({frames: [frame("f1", 1, 15), frame("f10", 2, 15), frame("read-only", 3, 15)], advances: [
    advance("both", 4, [change("a", {frame_ids: ["f1"]}), change("b", {summary: "mentions f1"})],
      {frame_ids: ["f1"], read_frame_id: "read-only"})]}));
  assert.deepEqual(model.lookupFrame(p, "f1").advances.map((item) => item.affair_id), ["a"]);
  assert.deepEqual(model.lookupFrame(p, "f10").advances, []);
  assert.deepEqual(model.lookupFrame(p, "read-only").advances, []);
  assert.deepEqual(p.affairs[1].segments[0].frame_ids, []);
});

check("referenced frames stay inspectable without becoming change-axis nodes", () => {
  const p = model.project(monitor({frames: [frame("visible", 4, 10)], frame_refs: {older: frame("older", 2, 20)},
    advances: [advance("step", 3, [change("a", {frame_ids: ["older", "missing"]})])]}));
  assert.deepEqual(p.frames.map((item) => item.frame_id), ["visible"]);
  assert.equal(model.lookupFrame(p, "older").retained_only, true);
  assert.equal(model.lookupFrame(p, "older").advances.length, 1);
  assert.equal(model.lookupFrame(p, "missing"), null);
  assert.deepEqual(p.segments[0].missing_frame_ids, ["missing"]);
});

check("current-only affairs and missing snapshots do not acquire invented history", () => {
  const p = model.project(monitor({advances: [advance("step", 1, [change("partial", {before: undefined, after: undefined})])]}, [affair("current-only")]));
  assert.equal(p.affairs.find((item) => item.id === "current-only").has_history, false);
  assert.deepEqual(p.affairs.find((item) => item.id === "current-only").segments, []);
  assert.equal(p.segments[0].before, null);
  assert.equal(p.segments[0].after, null);
  assert.equal(model.findSegment(p, p.segments[0].id), p.segments[0]);
});

check("frame contents and added/modified/removed diffs survive unchanged", () => {
  const diff = [{kind: "added", key: "new", after: {text: "新增"}}, {kind: "modified", key: "old", before: "a", after: "b"}, {kind: "removed", key: "gone", before: "gone"}];
  const raw = frame("content", 1, 30, {diff, previous_frame_id: "immediate-previous", frame: {perception: [{text: "完整内容"}]}});
  const p = model.project(monitor({frames: [raw], retention: {max_frames: 80, dropped_frames: 3}}));
  assert.deepEqual(p.frames[0].diff, diff);
  assert.deepEqual(p.frames[0].frame, raw.frame);
  assert.equal(p.frames[0].previous_frame_id, "immediate-previous");
  assert.equal(p.retention.dropped_frames, 3);
});

check("link semantics and historical affair titles remain attached to each advance", () => {
  const semantics = "first_read_in_run_containing_evidence";
  const p = model.project(monitor({advances: [advance("step", 1, [change("a", {title: "Original title", frame_link_semantics: semantics})],
    {frame_link_semantics: semantics})]}, [affair("a", {title: "Renamed title"})]));
  assert.equal(p.affairs[0].title, "Renamed title");
  assert.equal(p.segments[0].title, "Original title");
  assert.equal(p.steps[0].frame_link_semantics, semantics);
  assert.equal(p.segments[0].frame_link_semantics, semantics);
});

console.log("Monitor model: " + checks + " semantic checks passed.");
