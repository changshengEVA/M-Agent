"use strict";

// PCM from the actual microphone. Outputs remain silent to avoid local feedback.
class MAgentRecorder extends AudioWorkletProcessor {
  constructor() {
    super(); this.buffer = new Float32Array(4096); this.offset = 0; this.capturing = true;
    this.port.onmessage = (event) => {
      if (event.data.command === "stop") { this.capturing = false; this.flush(); this.port.postMessage({type: "stopped"}); }
    };
  }
  flush() {
    if (!this.offset) return;
    const samples = this.buffer.slice(0, this.offset);
    this.port.postMessage({type: "samples", buffer: samples.buffer}, [samples.buffer]); this.offset = 0;
  }
  process(inputs) {
    const channels = inputs[0];
    if (this.capturing && channels && channels.length) {
      for (let frame = 0; frame < channels[0].length; frame++) {
        let sample = 0; for (const channel of channels) sample += channel[frame] || 0;
        this.buffer[this.offset++] = sample / channels.length;
        if (this.offset === this.buffer.length) this.flush();
      }
    }
    return true;
  }
}
registerProcessor("m-agent-recorder", MAgentRecorder);
