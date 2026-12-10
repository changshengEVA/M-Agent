"use strict";

const $ = (id) => document.getElementById(id);
const items = (value) => Array.isArray(value) ? value : [];
const SESSION = "live-demo";
const MAX_FILE_BYTES = 512 * 1024;
const MAX_RECORD_SECONDS = 45;
let state = null, connected = false, sending = false, uploading = false, interrupting = false;
let pendingInput = null, selectedFiles = [], instanceId = null;
let recorder = null, microphonePending = false, voiceJob = null, voiceGeneration = 0;
let audioURL = null, pollTimer = null, ackPending = false;
const messageNodes = new Map(), acknowledged = new Set(), previewCache = new Map();

function el(tag, text, className) {
  const element = document.createElement(tag);
  if (text !== undefined && text !== null) element.textContent = String(text);
  if (className) element.className = className;
  return element;
}
function put(id, value) { $(id).textContent = value === undefined || value === null ? "—" : String(value); }
function notice(id, message) { $(id).hidden = !message; $(id).textContent = message || ""; }
function feedback(message, isError = false, retry = null) {
  const box = $("action-feedback"); box.replaceChildren(); box.hidden = !message;
  box.classList.toggle("error", isError);
  if (message) box.append(document.createTextNode(message));
  if (retry) { const button = el("button", "重试原请求"); button.type = "button"; button.addEventListener("click", retry); box.append(button); }
}
function uid() { return crypto.randomUUID().replaceAll("-", ""); }
function bytes(n) { n = Number(n) || 0; return n >= 1048576 ? (n / 1048576).toFixed(1) + " MiB" : n >= 1024 ? (n / 1024).toFixed(1) + " KiB" : n + " B"; }
function localTime(value) { const d = new Date(value); return Number.isNaN(d.getTime()) ? "" : d.toLocaleTimeString("zh-CN", {hour: "2-digit", minute: "2-digit", hour12: false}); }
function fileId(file) { return file.file_id || file.artifact_id; }
function fileSize(file) { return file.size_bytes ?? file.bytes_written ?? 0; }
function safeLocalURL(value) {
  if (typeof value !== "string" || !value.startsWith("/api/")) return null;
  try { const url = new URL(value, location.origin); return url.origin === location.origin && !url.username && !url.password ? url.pathname : null; } catch (_) { return null; }
}
function fileURL(file) { return safeLocalURL(file.download_url) || (file.file_id ? "/api/files/" + encodeURIComponent(file.file_id) : file.artifact_id ? "/api/artifacts/" + encodeURIComponent(file.artifact_id) : null); }
function fileRecord(value) { const id = typeof value === "string" ? value : value.file_id || value.artifact_id; return items(state?.files).find((file) => fileId(file) === id) || (typeof value === "object" ? value : null); }
async function request(path, body, responseType = "json", timeoutMs = 15000) {
  const controller = new AbortController(), timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    const options = {cache: "no-store", credentials: "same-origin", signal: controller.signal};
    if (body !== undefined) { options.method = "POST"; options.headers = {"Content-Type": "application/json"}; options.body = JSON.stringify(body); }
    const response = await fetch(path, options);
    if (!response.ok) { let problem = {}; try { problem = await response.json(); } catch (_) { /* Preserve HTTP failure. */ } const error = new Error((problem.message || "请求失败") + "（" + (problem.error || response.status) + "）"); error.status = response.status; throw error; }
    return responseType === "text" ? await response.text() : responseType === "blob" ? await response.blob() : await response.json();
  } catch (error) {
    if (error.name === "AbortError") { const timeout = new Error(body === undefined ? "状态读取超时，正在等待重新连接。" : "等待超时，服务端可能已接纳。重试将使用同一请求标识。"); timeout.uncertain = true; throw timeout; }
    if (error instanceof TypeError) error.uncertain = body !== undefined;
    throw error;
  } finally { clearTimeout(timer); }
}

// A deliberately small Markdown presentation subset. Model text never enters HTML.
function inline(target, text) {
  const pieces = String(text).split(/(\*\*[^*\n]+\*\*|`[^`\n]+`)/g);
  for (const piece of pieces) {
    if (piece.startsWith("**") && piece.endsWith("**") && piece.length > 4) target.append(el("strong", piece.slice(2, -2)));
    else if (piece.startsWith("`") && piece.endsWith("`") && piece.length > 2) target.append(el("code", piece.slice(1, -1)));
    else target.append(document.createTextNode(piece));
  }
}
function markdown(target, text) {
  const lines = String(text || "").replace(/\r\n?/g, "\n").split("\n");
  let paragraph = [], code = null, list = null, listType = null;
  const flushParagraph = () => { if (paragraph.length) { const p = el("p"); inline(p, paragraph.join("\n")); p.style.whiteSpace = "pre-wrap"; target.append(p); paragraph = []; } };
  const flushCode = () => { const block = el("pre"); block.append(el("code", code.join("\n"))); target.append(block); code = null; };
  for (const line of lines) {
    if (/^\s*```/.test(line)) { flushParagraph(); list = null; if (code === null) code = []; else flushCode(); continue; }
    if (code !== null) { code.push(line); continue; }
    if (!line.trim()) { flushParagraph(); list = null; continue; }
    const heading = line.match(/^(#{1,4})\s+(.+)$/), bullet = line.match(/^\s*(?:([-*+])|\d+[.)])\s+(.+)$/);
    if (heading) { flushParagraph(); list = null; const h = el("h" + Math.min(heading[1].length + 1, 4)); inline(h, heading[2]); target.append(h); }
    else if (/^\s*(---+|\*\*\*+)\s*$/.test(line)) { flushParagraph(); list = null; target.append(el("hr")); }
    else if (bullet) { flushParagraph(); const type = bullet[1] ? "ul" : "ol"; if (!list || listType !== type) { list = el(type); listType = type; target.append(list); } const li = el("li"); inline(li, bullet[2]); list.append(li); }
    else if (/^>\s?/.test(line)) { flushParagraph(); list = null; const quote = el("blockquote"); inline(quote, line.replace(/^>\s?/, "")); target.append(quote); }
    else { list = null; paragraph.push(line); }
  }
  flushParagraph(); if (code !== null) flushCode();
}

function voiceAvailable(kind) {
  const voice = state?.voice;
  if (!voice) return false;
  const configured = voice[kind] ?? voice.availability?.[kind];
  if (typeof configured === "boolean") return configured;
  if (configured && typeof configured === "object") return configured.ready ?? configured.available ?? configured.enabled ?? false;
  return voice.available === true;
}
function updateControls() {
  const ready = connected && state?.status?.phase === "running";
  const textBytes = new TextEncoder().encode($("input-text").value).length;
  const recording = Boolean(recorder && !recorder.stopping);
  $("send-button").disabled = !ready || sending || uploading || recording || microphonePending || textBytes > 12000 || !$("input-text").value.trim();
  $("upload-button").disabled = !ready || uploading || sending || selectedFiles.length >= 8;
  $("starter-upload").disabled = $("upload-button").disabled;
  $("record-button").disabled = !ready || microphonePending || Boolean(recorder?.stopping) || (!recording && (Boolean(voiceJob) || !voiceAvailable("asr")));
  $("record-button").classList.toggle("recording", recording);
  $("record-button").setAttribute("aria-label", recording ? "结束录音并转为文字" : "开始录音");
  $("record-button").title = recording ? "结束录音并转为文字" : voiceAvailable("asr") ? "真实录音转文字，识别后可编辑再发送" : "语音识别暂未就绪，请在监视器查看配置";
  $("interrupt-button").hidden = !state?.status?.run_id;
  $("interrupt-button").disabled = !ready || interrupting;
  put("input-meter", textBytes > 12000 ? "文字超过 12 KB，请缩短后发送。" : uploading ? "正在上传实际文件…" : sending ? "正在提交消息…" : selectedFiles.length && !$("input-text").value.trim() ? "已添加附件，请填写处理要求后发送。" : "Enter 发送 · Shift + Enter 换行");
  $("input-meter").classList.toggle("text-error", textBytes > 12000);
  for (const button of document.querySelectorAll("[data-speak]")) button.disabled = !ready || !voiceAvailable("tts") || Boolean(voiceJob) || Boolean(recorder);
}
function resizeComposer() { const box = $("input-text"); box.style.height = "auto"; box.style.height = Math.min(box.scrollHeight, 200) + "px"; updateControls(); }
function attachmentChip(file) {
  const url = fileURL(file), link = el(url ? "a" : "div", null, "file-chip");
  if (url) { link.href = url; link.setAttribute("download", ""); }
  const description = el("div"); description.append(el("strong", file.title || file.name || fileId(file)), el("small", bytes(fileSize(file)) + " · " + (file.origin === "upload" ? "已上传" : "实际文件")));
  link.append(el("span", "▤", "file-icon"), description, el("span", "↓", "download-icon")); return link;
}
function renderMessage(message) {
  const role = message.role === "user" ? "user" : "assistant", article = el("article", null, "message " + role);
  article.dataset.messageId = message.message_id;
  if (role === "assistant") { const author = el("div", null, "message-author"); author.append(el("span", "M-Agent"), el("time", localTime(message.created_at))); article.append(el("span", "m", "message-avatar"), author); }
  const body = el("div", null, "message-body"); if (role === "user") body.textContent = message.text; else markdown(body, message.text); article.append(body);
  const attachments = items(message.attachments).map(fileRecord).filter(Boolean);
  if (attachments.length) { const files = el("div", null, "message-files"); files.append(...attachments.map(attachmentChip)); article.append(files); }
  if (role === "assistant") {
    const controls = el("div", null, "message-tools"), copy = el("button", "⧉", "icon-button"), speak = el("button", "♫", "icon-button");
    copy.type = speak.type = "button"; copy.title = "复制回复"; copy.setAttribute("aria-label", "复制回复"); speak.title = "朗读回复（文字将发送给 Edge 在线语音服务）"; speak.setAttribute("aria-label", "朗读回复，使用在线语音合成"); speak.dataset.speak = message.message_id;
    copy.addEventListener("click", async () => { try { await navigator.clipboard.writeText(message.text); feedback("已复制回复。"); } catch (_) { feedback("复制未成功，可选中回复文字后复制。", true); } });
    speak.addEventListener("click", () => synthesize(message));
    const delivery = el("span", "已发送", "message-status"); delivery.dataset.delivery = message.message_id;
    controls.append(copy, speak, delivery); article.append(controls);
  } else article.append(el("span", "已接收 · " + localTime(message.created_at), "message-status"));
  return article;
}
function renderMessages(messages) {
  const view = $("conversation-scroll"), nearBottom = view.scrollHeight - view.scrollTop - view.clientHeight < 140;
  const visible = messages.slice(-128), allowed = new Set(visible.map((m) => m.message_id));
  let added = false;
  for (const [id, record] of messageNodes) if (!allowed.has(id)) { record.node.remove(); messageNodes.delete(id); acknowledged.delete(id); }
  for (const message of visible) {
    const signature = JSON.stringify([message.role, message.text, message.attachments, message.created_at, items(message.attachments).map(fileRecord)]);
    let record = messageNodes.get(message.message_id);
    if (!record || record.signature !== signature) { const node = renderMessage(message); if (record) record.node.replaceWith(node); else { $("messages").append(node); added = true; } record = {node, signature}; messageNodes.set(message.message_id, record); }
    const delivery = record.node.querySelector("[data-delivery]");
    if (delivery) delivery.textContent = message.delivery === "client_received" && message.received_at ? "客户端已接收" : "已发送";
  }
  $("welcome").hidden = visible.length > 0;
  if (added && nearBottom) requestAnimationFrame(() => { view.scrollTop = view.scrollHeight; });
}
async function acknowledgeMessages(messages) {
  if (ackPending || !connected) return;
  const ids = messages.filter((m) => m.role === "assistant" && !acknowledged.has(m.message_id) && messageNodes.has(m.message_id)).slice(-64).map((m) => m.message_id);
  if (!ids.length) return;
  ackPending = true;
  try { await request("/api/messages/ack", {message_ids: ids}); for (const id of ids) acknowledged.add(id); }
  catch (error) { feedback("回复已显示，但客户端接收确认未完成：" + error.message, true); }
  finally { ackPending = false; }
}
function renderAttachments() {
  $("attachments").replaceChildren(...selectedFiles.map((file) => { const chip = el("div", null, "attachment-item"); const remove = el("button", "×", "icon-button"); remove.type = "button"; remove.setAttribute("aria-label", "从本条消息移除 " + file.name); remove.disabled = sending; remove.addEventListener("click", () => { selectedFiles = selectedFiles.filter((value) => fileId(value) !== fileId(file)); renderAttachments(); updateControls(); }); chip.append(el("span", "▤ " + file.name + " · " + bytes(fileSize(file))), remove); return chip; }));
  $("attachments").hidden = !selectedFiles.length;
}
function renderFile(file) {
  const card = el("article", null, "file-card"), meta = el("div", null, "file-meta"), actions = el("div", null, "file-actions");
  card.append(el("h3", file.title || file.name)); meta.append(el("span", file.origin === "upload" ? "上传资料" : "生成文件", "file-kind"), el("span", bytes(fileSize(file))), el("span", localTime(file.created_at))); card.append(meta);
  if (file.parent_file_id) card.append(el("p", "修订自 " + file.parent_file_id, "file-hash"));
  if (file.sha256) card.append(el("p", "SHA256 " + file.sha256, "file-hash"));
  const url = fileURL(file);
  if (url) {
    const download = el("a", "下载 ↓", "button primary"); download.href = url; download.setAttribute("download", "");
    const preview = el("button", "查看内容", "button"), attach = el("button", "用于消息", "button"); preview.type = attach.type = "button";
    const content = el("pre", "", "file-preview"); content.hidden = true;
    preview.addEventListener("click", async () => { if (!content.hidden) { content.hidden = true; preview.textContent = "查看内容"; return; } preview.disabled = true; try { const id = fileId(file); if (!previewCache.has(id)) previewCache.set(id, await request(url, undefined, "text")); content.textContent = previewCache.get(id); content.hidden = false; preview.textContent = "收起内容"; } catch (error) { feedback(error.message, true); } finally { preview.disabled = false; } });
    attach.addEventListener("click", () => { if (sending) return; if (!file.file_id) { feedback("该旧版交付文件可下载；如需再次处理，请下载后上传。", true); return; } if (!selectedFiles.some((f) => fileId(f) === fileId(file))) { if (selectedFiles.length >= 8) { feedback("每条消息最多附带 8 个文件。", true); return; } selectedFiles.push(file); } renderAttachments(); updateControls(); toggleFiles(false); $("input-text").focus(); });
    actions.append(download, preview, attach); card.append(actions, content);
  }
  return card;
}
let filesFingerprint = "";
function renderFiles(files) {
  put("file-count", files.length); put("side-file-note", files.length ? files.length + " 个实际文件 · 可查看与下载" : "已上传与实际交付的文件");
  const fingerprint = JSON.stringify(files); if (fingerprint === filesFingerprint) return; filesFingerprint = fingerprint;
  const ids = new Set(files.map(fileId)); for (const id of previewCache.keys()) if (!ids.has(id)) previewCache.delete(id);
  $("files").replaceChildren(...(files.length ? [...files].reverse().map(renderFile) : [el("p", "还没有工作文件。上传资料，或请 Agent 生成一份文件。", "empty-note")]));
}
function renderState(value) {
  if (value.mode !== "real") throw new Error("后端未确认真实运行模式。");
  const nextInstance = value.runtime_instance_id || value.instance_id;
  if (instanceId && nextInstance && nextInstance !== instanceId) {
    resetVoiceForRuntimeChange();
    messageNodes.clear(); $("messages").replaceChildren(); acknowledged.clear(); previewCache.clear(); selectedFiles = []; pendingInput = null; renderAttachments();
    feedback("服务已重启，当前显示新的工作空间。原进程的对话和事务不再保留。", true);
  }
  if (nextInstance) instanceId = nextInstance;
  state = value; connected = true;
  $("connection").className = "connection-pill online"; $("side-connection").className = "system-state online";
  put("connection-label", "已连接"); put("side-status", value.status?.run_id ? "主体正在运行" : "中枢正在运行");
  put("model-label", (value.providers?.llm?.model || "模型配置") + " ↗");
  notice("runtime-error", value.status?.fault ? "运行故障：" + value.status.fault : "");
  const messages = items(value.messages).filter((message) => ["user", "assistant"].includes(message.role) && message.message_id);
  renderMessages(messages); renderFiles(items(value.files));
  const active = Boolean(value.status?.run_id);
  if (!active && !value.status?.fault) {
    const latestUser = [...messages].reverse().find((message) => message.role === "user");
    const latestEntry = latestUser && items(value.inbox).find((entry) => entry.content?.payload?.input?.input_id === latestUser.message_id);
    const relevantRun = latestEntry && [...items(value.runs)].reverse().find((run) => items(run.assigned_entries).includes(latestEntry.entry_id));
    if (latestEntry && !latestEntry.processed && relevantRun && ["released", "revoked", "failed"].includes(relevantRun.status) && relevantRun.end_reason) {
      notice("runtime-error", "本次处理尚未完成（" + relevantRun.end_reason + "）。可以补充要求继续，或查看运行记录。 ");
      const link = el("a", "打开监视器 ↗"); link.href = "/monitor#system"; link.target = "m-agent-monitor"; link.rel = "noopener"; $("runtime-error").append(link);
    }
  }
  $("run-line").hidden = !active; put("run-text", "主体正在处理");
  const activeCalls = items(value.apis?.llm).filter((call) => call.transport_status === "running" || call.status === "running");
  put("run-detail", activeCalls.length ? "正在等待模型返回" : "本次运行仍在推进，可继续补充信息");
  updateControls(); void acknowledgeMessages(messages);
}
async function poll() {
  try { renderState(await request("/api/state")); notice("connection-error", ""); }
  catch (error) { connected = false; $("connection").className = "connection-pill offline"; $("side-connection").className = "system-state offline"; put("connection-label", "连接中断"); put("side-status", "等待重新连接"); notice("connection-error", "无法取得最新状态：" + error.message + " 现有内容为上次收到的记录。"); updateControls(); }
  finally { pollTimer = setTimeout(poll, document.hidden ? 3000 : 1000); }
}
async function sendInput(record = null) {
  if (sending) return;
  if (!record) { if ($("send-button").disabled) return; const text = $("input-text").value.trim(), ids = selectedFiles.map(fileId); record = pendingInput && pendingInput.text === text && JSON.stringify(pendingInput.file_ids) === JSON.stringify(ids) ? pendingInput : {text, input_id: uid(), session_id: SESSION, file_ids: ids}; }
  pendingInput = record; sending = true; updateControls(); renderAttachments();
  try {
    await request("/api/input", record);
    if ($("input-text").value.trim() === record.text) $("input-text").value = "";
    selectedFiles = selectedFiles.filter((file) => !record.file_ids.includes(fileId(file)));
    pendingInput = null; renderAttachments(); resizeComposer(); feedback("消息已接收。");
    $("conversation-scroll").scrollTop = $("conversation-scroll").scrollHeight;
  } catch (error) { feedback(error.message, true, error.uncertain || error.status >= 500 ? () => sendInput(record) : null); }
  finally { sending = false; updateControls(); renderAttachments(); }
}
function bufferBase64(buffer) { const bytes = new Uint8Array(buffer); let binary = ""; for (let i = 0; i < bytes.length; i += 8192) binary += String.fromCharCode(...bytes.subarray(i, i + 8192)); return btoa(binary); }
async function uploadFile(file, body = null) {
  if (!body) body = {name: file.name, content_base64: bufferBase64(await file.arrayBuffer()), upload_id: uid()};
  try {
    const value = await request("/api/files", body, "json", 30000), record = value.file || value;
    if (!record.file_id) throw new Error("服务端没有返回文件标识，无法附加。");
    if (!selectedFiles.some((f) => fileId(f) === record.file_id)) selectedFiles.push(record);
    renderAttachments(); feedback("「" + record.name + "」已上传。补充要求后发送。");
  } catch (error) { feedback("上传未确认：" + error.message, true, error.uncertain || error.status >= 500 ? async () => { if (uploading) return; uploading = true; updateControls(); try { await uploadFile(file, body); } finally { uploading = false; updateControls(); } } : null); throw error; }
}
async function uploadSelected(files) {
  if (uploading || sending) return;
  const list = Array.from(files); if (list.length + selectedFiles.length > 8) { feedback("每条消息最多附带 8 个文件。", true); return; }
  for (const file of list) if (!/\.(txt|md|csv|json)$/i.test(file.name) || file.size > MAX_FILE_BYTES) { feedback("支持 UTF-8 编码的 TXT、Markdown、CSV、JSON；每个文件最多 512 KiB。", true); return; }
  uploading = true; updateControls();
  try { for (const file of list) await uploadFile(file); $("input-text").focus(); }
  catch (_) { /* uploadFile leaves the exact error and safe retry action visible. */ }
  finally { uploading = false; $("file-input").value = ""; updateControls(); }
}
function toggleFiles(open) { $("files-panel").hidden = !open; $("files-button").setAttribute("aria-expanded", String(open)); if (open) $("close-files").focus(); }

function voiceText(text, recording = false) { $("voice-strip").hidden = !text; put("voice-state", text); $("record-light").classList.toggle("recording", recording); }
function releaseRecording(capture) {
  if (capture.releasePromise) return capture.releasePromise;
  capture.released = true;
  capture.releasePromise = (async () => {
    clearInterval(capture.timer);
    capture.stream.getTracks().forEach((track) => track.stop());
    capture.source.disconnect(); capture.processor.disconnect(); capture.processor.port.close();
    try { if (capture.context.state !== "closed") await capture.context.close(); }
    finally { if (recorder === capture) recorder = null; }
  })();
  return capture.releasePromise;
}
function resetVoiceForRuntimeChange() {
  // A new backend has a new operation ledger. Old callbacks must not update it.
  voiceGeneration += 1; voiceJob = null; microphonePending = false; voiceText("");
  const capture = recorder;
  if (capture) {
    capture.discard = true; capture.stopping = true;
    capture.resolveStopped?.();
    void releaseRecording(capture).catch((error) => feedback("录音资源关闭未完成：" + error.message, true)).finally(updateControls);
  }
  $("reply-audio").pause(); $("reply-audio").removeAttribute("src"); $("reply-audio").load(); $("reply-audio").hidden = true;
  if (audioURL) { URL.revokeObjectURL(audioURL); audioURL = null; }
}
function wavBytes(chunks, inputRate) {
  const count = chunks.reduce((n, chunk) => n + chunk.length, 0), all = new Float32Array(count);
  let offset = 0; for (const chunk of chunks) { all.set(chunk, offset); offset += chunk.length; }
  const outputRate = 16000, length = Math.min(outputRate * MAX_RECORD_SECONDS, Math.floor(count * outputRate / inputRate));
  const buffer = new ArrayBuffer(44 + length * 2), view = new DataView(buffer), ascii = (at, text) => { for (let i = 0; i < text.length; i++) view.setUint8(at + i, text.charCodeAt(i)); };
  ascii(0, "RIFF"); view.setUint32(4, 36 + length * 2, true); ascii(8, "WAVE"); ascii(12, "fmt "); view.setUint32(16, 16, true); view.setUint16(20, 1, true); view.setUint16(22, 1, true); view.setUint32(24, outputRate, true); view.setUint32(28, outputRate * 2, true); view.setUint16(32, 2, true); view.setUint16(34, 16, true); ascii(36, "data"); view.setUint32(40, length * 2, true);
  const ratio = inputRate / outputRate;
  for (let i = 0; i < length; i++) { const start = i * ratio, end = (i + 1) * ratio; let sum = 0; for (let j = Math.floor(start); j < Math.ceil(end); j++) sum += (all[Math.min(j, all.length - 1)] || 0) * (Math.min(j + 1, end) - Math.max(j, start)); const sample = Math.max(-1, Math.min(1, sum / ratio)); view.setInt16(44 + i * 2, Math.round(sample * (sample < 0 ? 32768 : 32767)), true); }
  return buffer;
}
async function beginRecording() {
  if (recorder || microphonePending || voiceJob) return;
  if (!navigator.mediaDevices?.getUserMedia || !window.AudioContext || !window.AudioWorkletNode) { feedback("此浏览器没有可用的麦克风录音接口。请在现代浏览器中通过 localhost 打开。", true); return; }
  const generation = voiceGeneration;
  microphonePending = true; voiceText("等待麦克风授权…"); updateControls(); let stream, context;
  try {
    $("reply-audio").pause(); stream = await navigator.mediaDevices.getUserMedia({audio: {channelCount: 1, echoCancellation: true, noiseSuppression: true}, video: false});
    if (generation !== voiceGeneration) { stream.getTracks().forEach((track) => track.stop()); return; }
    context = new AudioContext({sampleRate: 16000}); await context.audioWorklet.addModule("/static/recorder-worklet.js"); await context.resume();
    if (generation !== voiceGeneration) { stream.getTracks().forEach((track) => track.stop()); await context.close(); return; }
    const processor = new AudioWorkletNode(context, "m-agent-recorder"), source = context.createMediaStreamSource(stream);
    const capture = {stream, context, processor, source, chunks: [], sampleCount: 0, started: performance.now(), stopping: false, discard: false, resolveStopped: null, generation};
    processor.port.onmessage = (event) => { if (event.data.type === "samples" && capture.sampleCount < context.sampleRate * MAX_RECORD_SECONDS) { const available = Math.floor(context.sampleRate * MAX_RECORD_SECONDS - capture.sampleCount), chunk = new Float32Array(event.data.buffer).slice(0, available); capture.chunks.push(chunk); capture.sampleCount += chunk.length; } else if (event.data.type === "stopped") capture.resolveStopped?.(); };
    source.connect(processor); processor.connect(context.destination); recorder = capture;
    capture.timer = setInterval(() => { if (capture.stopping) return; const seconds = Math.floor((performance.now() - capture.started) / 1000); voiceText("录音中 " + String(Math.min(seconds, MAX_RECORD_SECONDS)).padStart(2, "0") + " / 45 秒 · 点击麦克风结束", true); if (seconds >= MAX_RECORD_SECONDS) void finishRecording(false); }, 250);
    stream.getAudioTracks()[0].addEventListener("ended", () => { if (recorder === capture && !capture.stopping) void finishRecording(false); });
    voiceText("录音中 00 / 45 秒 · 点击麦克风结束", true); feedback("");
  } catch (error) { stream?.getTracks().forEach((track) => track.stop()); if (context && context.state !== "closed") await context.close(); if (generation === voiceGeneration) { voiceText(""); feedback("无法开始录音：" + error.message, true); } }
  finally { if (generation === voiceGeneration) microphonePending = false; updateControls(); }
}
async function finishRecording(discard) {
  const capture = recorder; if (!capture || capture.stopping) return;
  capture.stopping = true; capture.discard = discard; clearInterval(capture.timer); updateControls();
  try {
    await new Promise((resolve, reject) => { const timeout = setTimeout(() => reject(new Error("录音设备未确认停止，请重新录制。")), 3000); capture.resolveStopped = () => { clearTimeout(timeout); resolve(); }; capture.processor.port.postMessage({command: "stop"}); });
    if (!capture.discard && capture.generation === voiceGeneration) { if (capture.sampleCount < capture.context.sampleRate * 0.3) throw new Error("录音不足 0.3 秒，请重新录制。"); const audio = wavBytes(capture.chunks, capture.context.sampleRate); await releaseRecording(capture); if (capture.generation === voiceGeneration && !capture.discard) await submitVoice("asr", {request_id: uid(), audio_base64: bufferBase64(audio), mime_type: "audio/wav"}); }
    else { await releaseRecording(capture); if (capture.generation === voiceGeneration) voiceText(""); }
  } catch (error) { if (capture.generation === voiceGeneration) { voiceText(""); feedback(error.message, true); } }
  finally { await releaseRecording(capture); updateControls(); }
}
function normalizeOperation(value) { return value.operation || value; }
async function submitVoice(kind, body) {
  if (voiceJob) return;
  const generation = ++voiceGeneration;
  voiceJob = {kind, body, generation, operation_id: null}; updateControls(); voiceText(kind === "asr" ? "正在提交录音到真实识别服务…" : "正在请求真实语音合成…");
  try { const operation = normalizeOperation(await request(kind === "asr" ? "/api/voice/transcribe" : "/api/voice/synthesize", body, "json", 30000)); if (voiceJob?.generation !== generation) return; voiceJob.operation_id = operation.operation_id; if (!operation.operation_id) throw new Error("语音服务未返回操作标识。"); await observeVoice(operation, generation); }
  catch (error) { if (voiceJob?.generation !== generation) return; voiceJob = null; voiceText(""); feedback(error.message, true, error.uncertain || error.status >= 500 ? () => submitVoice(kind, body) : null); updateControls(); }
}
async function observeVoice(operation, generation) {
  if (voiceJob?.generation !== generation) return;
  const kind = voiceJob.kind, status = operation.status || operation.state;
  if (status === "succeeded" || status === "completed") {
    const result = operation.result || operation.value || {};
    if (kind === "asr") { if (typeof result.text !== "string" || !result.text.trim()) { voiceJob = null; voiceText(""); updateControls(); feedback("未识别到文字，请重新录音。", true); return; } $("input-text").value += ($("input-text").value ? "\n" : "") + result.text.trim(); resizeComposer(); $("input-text").focus(); feedback("录音已识别为文字。请检查内容，再发送给 Agent。"); }
    else { const url = safeLocalURL(result.audio_url) || (result.audio_id ? "/api/voice/audio/" + encodeURIComponent(result.audio_id) : null); if (!url) throw new Error("语音合成没有返回可读取的音频。"); const audio = await request(url, undefined, "blob", 30000); if (voiceJob?.generation !== generation) return; if (audioURL) URL.revokeObjectURL(audioURL); audioURL = URL.createObjectURL(audio); $("reply-audio").src = audioURL; $("reply-audio").hidden = false; let playing = false; try { await $("reply-audio").play(); playing = true; } catch (_) { /* Autoplay may require another user gesture. */ } if (voiceJob?.generation !== generation) return; feedback(playing ? "正在播放真实合成的回复语音。" : "语音已生成，点击下方播放器播放。"); }
    voiceJob = null; voiceText(""); updateControls(); return;
  }
  if (["failed", "cancelled", "canceled", "rejected"].includes(status)) { voiceJob = null; voiceText(""); updateControls(); if (status === "cancelled" || status === "canceled") feedback("语音操作已在本机停止。"); else feedback("语音操作失败：" + (operation.error?.message || (typeof operation.error === "object" ? JSON.stringify(operation.error) : operation.error) || status), true); return; }
  voiceText((kind === "asr" ? "真实语音识别" : "真实语音合成") + " · " + (status === "queued" ? "等待执行" : status === "cancel_requested" ? "等待确认实际停止" : "正在执行"));
  setTimeout(async () => { if (voiceJob?.generation !== generation) return; try { await observeVoice(normalizeOperation(await request("/api/voice/operations/" + encodeURIComponent(operation.operation_id))), generation); } catch (error) { if (voiceJob?.generation !== generation) return; voiceText("语音结果暂未取得，保留原操作继续核对…"); feedback(error.message, true); setTimeout(() => { if (voiceJob?.generation === generation) void observeVoice(operation, generation); }, 2000); } }, 800);
}
async function synthesize(message) { if (!voiceAvailable("tts") || voiceJob || recorder) return; const limit = state?.voice?.limits?.tts_characters || 2000; if (message.text.length > limit) { feedback("这条回复超过语音合成的 " + limit + " 字限制。可以请 Agent 给出简短版本后再朗读。", true); return; } await submitVoice("tts", {request_id: uid(), message_id: message.message_id}); }
async function cancelVoice() {
  if (recorder && !recorder.stopping) { await finishRecording(true); return; }
  if (!voiceJob) return;
  if (!voiceJob.operation_id) { feedback("语音请求仍在提交，取得操作标识后才能核对取消。", true); return; }
  const generation = voiceJob.generation, operationId = voiceJob.operation_id;
  try { await request("/api/voice/operations/" + encodeURIComponent(operationId) + "/cancel", {}); if (voiceJob?.generation === generation) voiceText("取消请求已提交，正在核对实际结果…"); } catch (error) { if (voiceJob?.generation === generation) feedback(error.message, true); }
}

$("input-text").addEventListener("input", resizeComposer);
$("input-text").addEventListener("keydown", (event) => { if (event.key === "Enter" && !event.shiftKey && !event.isComposing && event.keyCode !== 229) { event.preventDefault(); if (!$("send-button").disabled) $("input-form").requestSubmit(); } });
$("input-form").addEventListener("submit", (event) => { event.preventDefault(); void sendInput(); });
$("upload-button").addEventListener("click", () => $("file-input").click());
$("starter-upload").addEventListener("click", () => $("file-input").click());
$("file-input").addEventListener("change", () => void uploadSelected($("file-input").files));
$("files-button").addEventListener("click", () => toggleFiles($("files-panel").hidden));
$("close-files").addEventListener("click", () => { toggleFiles(false); $("files-button").focus(); });
$("menu-button").addEventListener("click", () => { const open = $("sidebar").classList.toggle("open"); $("menu-button").setAttribute("aria-expanded", String(open)); });
document.addEventListener("click", (event) => { if ($( "sidebar").classList.contains("open") && !$("sidebar").contains(event.target) && !$("menu-button").contains(event.target)) { $("sidebar").classList.remove("open"); $("menu-button").setAttribute("aria-expanded", "false"); } });
document.addEventListener("keydown", (event) => { if (event.key === "Escape") { toggleFiles(false); $("sidebar").classList.remove("open"); $("menu-button").setAttribute("aria-expanded", "false"); } });
for (const button of document.querySelectorAll("[data-prompt]")) button.addEventListener("click", () => { $("input-text").value = button.dataset.prompt; resizeComposer(); $("input-text").focus(); });
$("record-button").addEventListener("click", () => { if (recorder && !recorder.stopping) void finishRecording(false); else void beginRecording(); });
$("voice-cancel").addEventListener("click", () => void cancelVoice());
$("interrupt-button").addEventListener("click", async () => { if (interrupting) return; interrupting = true; updateControls(); try { const result = await request("/api/interrupt", {}); feedback(result.interrupted ? "已请求中断当前主体运行。已经发生的执行效果会保留。" : "当前没有可中断的主体运行。"); } catch (error) { feedback(error.message, true); } finally { interrupting = false; updateControls(); } });
window.addEventListener("pagehide", () => { clearTimeout(pollTimer); if (audioURL) URL.revokeObjectURL(audioURL); if (recorder) { clearInterval(recorder.timer); recorder.stream.getTracks().forEach((track) => track.stop()); void recorder.context.close(); } });
resizeComposer(); void poll();
