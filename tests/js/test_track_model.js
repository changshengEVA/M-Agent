const fs = require("fs");
const path = require("path");
const assert = require("assert");

const ROOT = path.resolve(__dirname, "..", "..");
const modelCode = fs.readFileSync(
  path.join(ROOT, "src", "m_agent", "lab", "static", "track-model.js"),
  "utf8"
);
eval(modelCode);

const M = globalThis.MAgentTrackModel;

// parseTime / formatTime
assert.strictEqual(M.parseTime("83.5s"), 83500);
assert.strictEqual(M.parseTime("1:23.5"), 83500);
assert.strictEqual(M.parseTime("1:02:03"), 3723000);
assert.strictEqual(M.parseTime("1500ms"), 1500);
assert.strictEqual(M.parseTime("12"), 12000);
assert.strictEqual(M.parseTime("-5s"), null);
assert.strictEqual(M.parseTime("1:99"), null);

assert.strictEqual(M.formatTime(0), "0s");
assert.strictEqual(M.formatTime(1500), "1.5s");
assert.strictEqual(M.formatTime(83500), "1:23.5");
assert.strictEqual(M.formatTime(3723000), "1:02:03");

// expandGenerator
const gen = M.expandGenerator({
  type: "dialog",
  textTemplate: "脉冲 {i}",
  start: 1000,
  interval: 2500,
  count: 4,
});
assert.strictEqual(gen.length, 4);
assert.strictEqual(gen[0].at, 1000);
assert.strictEqual(gen[0].text, "脉冲 1");
assert.strictEqual(gen[3].at, 8500);
assert.strictEqual(gen[3].text, "脉冲 4");

assert.throws(() => M.expandGenerator({ type: "dialog", textTemplate: "x", start: 0, interval: 100, count: 2001 }));

// validateTrack positive & negative
const ok = M.validateTrack({
  name: "示例轨道",
  events: [
    { at: 4000, type: "close", target_ref: "t1" },
    { at: 0, type: "intention", text: "对比资料", ref: "t1" },
  ],
  settings: { env_random: false, params: { beta: 0.15 } },
});
assert.strictEqual(ok.errors.length, 0);
assert.strictEqual(ok.normalized.events[0].type, "intention");
assert.strictEqual(ok.normalized.events[1].type, "close");
assert.deepStrictEqual(M.collectRefs(ok.normalized), ["t1"]);

const bad = M.validateTrack({
  name: "坏轨道",
  events: [
    { at: -1, type: "dialog", text: "hi" },
    { at: 0, type: "close" },
    { at: 0, type: "bogus", text: "no" },
  ],
});
assert.ok(bad.errors.length >= 3);

console.log("TRACK MODEL TEST PASS");

