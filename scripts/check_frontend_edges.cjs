"use strict";

// Deterministic unit checks of the shipped frontend functions. This small DOM
// double checks state transitions, not browser rendering or microphone quality.
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const assert = require("node:assert/strict");
const crypto = require("node:crypto");

const root = path.resolve(__dirname, "..");
const sourcePath = path.join(root, "src/m_agent/web/static/app.js");
const source = fs.readFileSync(sourcePath, "utf8");
const boundary = source.indexOf('$("input-text").addEventListener');
assert.ok(boundary > 0, "Frontend event-binding boundary must be found");
const functions = source.slice(0, boundary);
const outputIndex = process.argv.indexOf("--output");
const output = path.resolve(root, outputIndex >= 0 ? process.argv[outputIndex + 1] : "artifacts/chat-validation/frontend-edge-check.json");
const checks = [];

class Element {
  constructor(id = "") {
    this.id = id; this.value = ""; this.textContent = ""; this.disabled = false;
    this.hidden = false; this.children = []; this.style = {}; this.dataset = {};
    this.scrollHeight = 20; this.scrollTop = 0; this.clientHeight = 200;
    this.pauseCount = 0; this.loadCount = 0; this.attributes = {};
    const names = new Set();
    this.classList = {add: (...values) => values.forEach((v) => names.add(v)),
      remove: (...values) => values.forEach((v) => names.delete(v)),
      contains: (v) => names.has(v),
      toggle: (v, force) => { const add = force === undefined ? !names.has(v) : force; if (add) names.add(v); else names.delete(v); return add; }};
  }
  append(...values) { this.children.push(...values); }
  replaceChildren(...values) { this.children = values; }
  setAttribute(name, value) { this.attributes[name] = value; }
  removeAttribute(name) { delete this.attributes[name]; if (name === "src") this.src = ""; }
  addEventListener() {}
  querySelector() { return null; }
  focus() { this.focused = true; }
  remove() {}
  replaceWith() {}
  pause() { this.pauseCount += 1; }
  load() { this.loadCount += 1; }
  async play() { this.played = true; }
}

function setup() {
  const elements = new Map(), timers = [], events = [];
  const get = (id) => { if (!elements.has(id)) elements.set(id, new Element(id)); return elements.get(id); };
  const schedule = (kind, callback, ms) => { const timer = {kind, callback, ms, cancelled: false, fired: false}; timers.push(timer); return timer; };
  const cancel = (timer) => { if (timer) timer.cancelled = true; };
  class BrowserURL extends URL {
    static createObjectURL() { events.push("create_audio_url"); return "blob:unit-audio"; }
    static revokeObjectURL(url) { events.push("revoke:" + url); }
  }
  function UnsupportedAudioContext() { throw new Error("Stale microphone callback must not create an AudioContext"); }
  const sandbox = {document: {getElementById: get, createElement: () => new Element(),
      createTextNode: (text) => ({textContent: text}), querySelectorAll: (selector) => selector === "[data-speak]" ? [get("test-speak")] : [], hidden: false},
    window: {AudioContext: UnsupportedAudioContext, AudioWorkletNode: function () {}},
    AudioContext: UnsupportedAudioContext, AudioWorkletNode: function () {},
    navigator: {mediaDevices: {getUserMedia: () => { throw new Error("Unexpected microphone access"); }}},
    location: {origin: "http://127.0.0.1:8765"}, URL: BrowserURL, crypto,
    TextEncoder, AbortController, Uint8Array, Float32Array, ArrayBuffer, DataView, Date,
    performance: {now: () => 1000},
    setTimeout: (callback, ms) => schedule("timeout", callback, ms), clearTimeout: cancel,
    setInterval: (callback, ms) => schedule("interval", callback, ms), clearInterval: cancel,
    requestAnimationFrame: (callback) => callback(),
    btoa: (text) => Buffer.from(text, "binary").toString("base64"),
    fetch: () => { throw new Error("Unit checks must not call a real network service"); }};
  const context = vm.createContext(sandbox);
  vm.runInContext(functions, context, {filename: sourcePath});
  const run = (code) => vm.runInContext(code, context);
  // Rendering lists is outside these three edge cases. Keep actual renderState,
  // updateControls, recording lifecycle, voice submission and polling functions.
  run("renderMessages = () => {}; renderFiles = () => {}; acknowledgeMessages = async () => {};");
  const state = (id) => ({mode: "real", runtime_instance_id: id, status: {phase: "running", run_id: null},
    voice: {asr: {ready: true}, tts: {ready: true}}, messages: [], files: [], inbox: [], runs: [], apis: {llm: []}});
  sandbox.nextState = state("instance-a"); run("renderState(nextState)");
  return {get, timers, events, context, sandbox, run, state,
    async fire(timer) { assert.ok(timer && !timer.cancelled && !timer.fired); timer.fired = true; await timer.callback(); },
    pendingTimers() { return timers.filter((t) => !t.cancelled && !t.fired); }};
}

function deferred() { let resolve; const promise = new Promise((done) => { resolve = done; }); return {promise, resolve}; }
async function settle() { for (let i = 0; i < 8; i++) await Promise.resolve(); }
function attachCapture(h, generation = 0) {
  const close = deferred(), evidence = {trackStops: 0, sourceDisconnects: 0, nodeDisconnects: 0, portCloses: 0, closeCalls: 0, stopCommands: 0};
  const context = {state: "running", sampleRate: 16000, close() { evidence.closeCalls++; return close.promise.then(() => { context.state = "closed"; }); }};
  const capture = {generation, stopping: false, discard: false, chunks: [new Float32Array(16000)], sampleCount: 16000,
    stream: {getTracks: () => [{stop() { evidence.trackStops++; }}]},
    source: {disconnect() { evidence.sourceDisconnects++; }},
    processor: {disconnect() { evidence.nodeDisconnects++; }, port: {close() { evidence.portCloses++; }, postMessage(value) { assert.equal(value.command, "stop"); evidence.stopCommands++; }}},
    context, timer: {cancelled: false}, resolveStopped: null};
  h.sandbox.capture = capture; h.run("recorder = capture;"); return {capture, evidence, close};
}
async function check(name, callback) {
  try { await callback(); checks.push({name, status: "passed"}); }
  catch (error) { checks.push({name, status: "failed", error: error.stack}); }
}

(async () => {
  await check("attachment_without_requirement_cannot_submit", async () => {
    const h = setup(); h.run('selectedFiles = [{file_id: "known-file", name: "input.csv"}]; updateControls();');
    assert.equal(h.get("send-button").disabled, true);
    assert.match(h.get("input-meter").textContent, /填写处理要求/);
    let requests = 0; h.sandbox.onRequest = () => { requests++; }; h.run("request = async () => { onRequest(); return {}; };");
    await h.run("sendInput()"); assert.equal(requests, 0, "Actual sendInput must respect the disabled state");
    h.get("input-text").value = "   \n"; h.run("updateControls()"); assert.equal(h.get("send-button").disabled, true);
    h.get("input-text").value = "请检查附件中的重复行。"; h.run("updateControls()"); assert.equal(h.get("send-button").disabled, false);
  });
  await check("successful_empty_asr_is_terminal_and_controls_recover", async () => {
    const h = setup(); h.get("input-text").value = "原有草稿";
    h.run('voiceGeneration = 4; voiceJob = {kind: "asr", operation_id: "asr-a", generation: 4}; updateControls();');
    assert.equal(h.get("record-button").disabled, true); assert.equal(h.get("test-speak").disabled, true);
    h.run('request = async () => ({operation_id: "asr-a", status: "succeeded", result: {text: "  "}});');
    await h.run('observeVoice({operation_id: "asr-a", status: "running"}, 4)');
    await h.fire(h.pendingTimers().find((timer) => timer.ms === 800));
    assert.equal(h.run("voiceJob"), null); assert.equal(h.pendingTimers().length, 0);
    assert.equal(h.get("record-button").disabled, false); assert.equal(h.get("test-speak").disabled, false);
    assert.equal(h.get("voice-strip").hidden, true); assert.equal(h.get("input-text").value, "原有草稿");
    assert.match(h.get("action-feedback").children.map((v) => v.textContent).join(""), /未识别到文字，请重新录音/);
  });
  await check("instance_change_releases_microphone_once_and_discards_old_recording", async () => {
    const h = setup(), c = attachCapture(h);
    const finishing = h.run("finishRecording(false)");
    assert.equal(c.evidence.stopCommands, 1);
    let submitted = 0; h.sandbox.onSubmit = () => { submitted++; }; h.run("submitVoice = async () => { onSubmit(); };");
    h.sandbox.nextState = h.state("instance-b"); h.run("renderState(nextState)");
    assert.equal(c.evidence.trackStops, 1); assert.equal(c.capture.discard, true); assert.equal(c.capture.timer.cancelled, true);
    assert.equal(c.evidence.portCloses, 1); assert.equal(c.evidence.closeCalls, 1);
    c.close.resolve(); await finishing; await settle();
    assert.equal(submitted, 0, "A stopped capture from the old instance must not become a new ASR request");
    assert.equal(h.run("recorder"), null); assert.equal(h.run("voiceJob"), null);
    assert.equal(c.evidence.trackStops, 1); assert.equal(c.evidence.sourceDisconnects, 1); assert.equal(c.evidence.nodeDisconnects, 1);
    assert.equal(h.get("record-button").disabled, false); assert.equal(h.get("test-speak").disabled, false);
  });
  await check("instance_change_invalidates_queued_voice_poll", async () => {
    const h = setup(); let requests = 0; h.sandbox.onRequest = () => { requests++; };
    h.run('voiceGeneration = 6; voiceJob = {kind: "tts", operation_id: "old-op", generation: 6}; request = async () => { onRequest(); return {}; };');
    await h.run('observeVoice({operation_id: "old-op", status: "queued"}, 6)');
    const oldTimer = h.pendingTimers().find((timer) => timer.ms === 800);
    h.sandbox.nextState = h.state("instance-b"); h.run("renderState(nextState)");
    await h.fire(oldTimer); assert.equal(requests, 0); assert.equal(h.pendingTimers().length, 0);
    assert.equal(h.run("voiceJob"), null); assert.equal(h.run("voiceGeneration"), 7);
    assert.equal(h.get("record-button").disabled, false);
  });
  await check("instance_change_discards_inflight_audio_completion", async () => {
    const h = setup(), response = deferred(); h.sandbox.audioResponse = response.promise;
    h.run('voiceGeneration = 9; voiceJob = {kind: "tts", operation_id: "old-op", generation: 9}; audioURL = "blob:old-audio"; request = async () => audioResponse;');
    h.get("reply-audio").src = "blob:old-audio";
    const observing = h.run('observeVoice({operation_id: "old-op", status: "succeeded", result: {audio_id: "old-audio"}}, 9)');
    h.sandbox.nextState = h.state("instance-b"); h.run("renderState(nextState)");
    response.resolve({actualTransportResult: "ignored after instance change"}); await observing;
    assert.equal(h.get("reply-audio").src, ""); assert.equal(h.get("reply-audio").hidden, true);
    assert.equal(h.get("reply-audio").pauseCount, 1); assert.equal(h.get("reply-audio").loadCount, 1);
    assert.ok(h.events.includes("revoke:blob:old-audio")); assert.ok(!h.events.includes("create_audio_url"));
    assert.equal(h.get("reply-audio").played, undefined); assert.equal(h.run("voiceJob"), null);
  });
  await check("instance_change_discards_late_microphone_permission_result", async () => {
    const h = setup(), permission = deferred(); let stops = 0;
    h.sandbox.navigator.mediaDevices.getUserMedia = () => permission.promise;
    const recording = h.run("beginRecording()"); assert.equal(h.run("microphonePending"), true);
    h.sandbox.nextState = h.state("instance-b"); h.run("renderState(nextState)");
    // A newer permission attempt must not be overwritten by the old finalizer.
    h.run("microphonePending = true;");
    permission.resolve({getTracks: () => [{stop() { stops++; }}]}); await recording;
    assert.equal(stops, 1); assert.equal(h.run("recorder"), null);
    assert.equal(h.run("microphonePending"), true, "Old permission callback must not clear a newer attempt's pending flag");
    assert.equal(h.run("voiceGeneration"), 1);
  });
  await check("instance_change_discards_late_cancel_acknowledgement", async () => {
    const h = setup(), response = deferred(); h.sandbox.cancelResponse = response.promise;
    h.run('voiceGeneration = 12; voiceJob = {kind: "tts", operation_id: "old-op", generation: 12}; request = async () => cancelResponse;');
    const cancellation = h.run("cancelVoice()");
    h.sandbox.nextState = h.state("instance-b"); h.run("renderState(nextState)");
    h.run('voiceJob = {kind: "asr", operation_id: "new-op", generation: 13}; voiceText("新实例的识别正在执行");');
    response.resolve({cancel_requested: true}); await cancellation;
    assert.equal(h.run("voiceJob.operation_id"), "new-op");
    assert.equal(h.get("voice-state").textContent, "新实例的识别正在执行");
  });
  await check("instance_change_discards_late_audio_play_promise", async () => {
    const h = setup(), playback = deferred(); h.sandbox.audioResponse = Promise.resolve({audio: "transport boundary"});
    h.get("reply-audio").play = () => playback.promise;
    h.run('voiceGeneration = 15; voiceJob = {kind: "tts", operation_id: "old-op", generation: 15}; request = async () => audioResponse;');
    const observing = h.run('observeVoice({operation_id: "old-op", status: "succeeded", result: {audio_id: "old-audio"}}, 15)');
    await settle(); assert.ok(h.events.includes("create_audio_url"));
    h.sandbox.nextState = h.state("instance-b"); h.run("renderState(nextState)");
    h.run('voiceJob = {kind: "asr", operation_id: "new-op", generation: 16}; voiceText("新实例的识别正在执行");');
    playback.resolve(); await observing;
    assert.equal(h.run("voiceJob.operation_id"), "new-op", "Old play() continuation must not clear a newer voice job");
    assert.equal(h.get("voice-state").textContent, "新实例的识别正在执行");
    assert.equal(h.get("reply-audio").src, ""); assert.equal(h.get("reply-audio").hidden, true);
  });
  const passed = checks.filter((item) => item.status === "passed").length;
  const report = {kind: "frontend_function_unit_checks", created_at: new Date().toISOString(),
    source: "src/m_agent/web/static/app.js", source_sha256: crypto.createHash("sha256").update(source).digest("hex"),
    script: "scripts/check_frontend_edges.cjs", node: process.version,
    command: "node scripts/check_frontend_edges.cjs --output artifacts/chat-validation/frontend-edge-check.json",
    browser_rendering_tested: false, real_microphone_tested: false, real_voice_provider_tested: false,
    external_boundaries: "Minimal DOM, timer, microphone-permission and HTTP doubles; real shipped frontend function bodies execute unchanged.",
    total: checks.length, passed, failed: checks.length - passed, checks};
  fs.mkdirSync(path.dirname(output), {recursive: true}); fs.writeFileSync(output, JSON.stringify(report, null, 2) + "\n", "utf8");
  console.log(`Frontend edge function checks: ${passed}/${checks.length} passed. Evidence: ${output}`);
  for (const item of checks.filter((v) => v.status === "failed")) console.error(item.name + "\n" + item.error);
  process.exitCode = passed === checks.length ? 0 : 1;
})().catch((error) => { console.error(error); process.exitCode = 1; });
