// Collects mono mic samples into 20 ms frames and posts them to the main thread.
class CaptureProcessor extends AudioWorkletProcessor {
  constructor() {
    super();
    this.frame = Math.round(sampleRate * 0.02);
    this.buf = new Float32Array(this.frame);
    this.n = 0;
  }
  process(inputs) {
    // no connected source (e.g. an injected clip just ended) still means time passes: count it as silence
    const ch = (inputs[0] && inputs[0][0]) || new Float32Array(128);
    {
      for (let i = 0; i < ch.length; i++) {
        this.buf[this.n++] = ch[i];
        if (this.n === this.frame) {
          this.port.postMessage({ t: currentTime, samples: this.buf });
          this.buf = new Float32Array(this.frame);
          this.n = 0;
        }
      }
    }
    return true;
  }
}
registerProcessor('capture-processor', CaptureProcessor);
