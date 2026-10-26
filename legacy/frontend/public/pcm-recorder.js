/**
 * Microphone -> PCM16 at 24 kHz, in ~40 ms chunks.
 *
 * The Realtime API wants raw 16-bit mono at 24 kHz. An AudioContext is usually
 * happy to be created at that rate and resample the microphone itself, but not
 * every browser and device combination obliges -- so this resamples too when
 * the context ended up somewhere else, rather than sending audio at the wrong
 * speed and blaming the model for mishearing.
 *
 * Loaded as an AudioWorklet module, so it runs on the audio thread and the
 * main thread's work never shows up as a gap in the recording.
 */

const TARGET_RATE = 24000;
const CHUNK_SAMPLES = 960; // 40 ms at 24 kHz

class PcmRecorder extends AudioWorkletProcessor {
  constructor(options) {
    super();
    const target = (options && options.processorOptions && options.processorOptions.targetRate) || TARGET_RATE;
    this.ratio = sampleRate / target;
    this.buffer = new Float32Array(CHUNK_SAMPLES);
    this.filled = 0;
    // Fractional read position into the incoming block, carried across blocks
    // so resampling does not click at every boundary.
    this.position = 0;
  }

  process(inputs) {
    const input = inputs[0];
    if (!input || !input[0]) return true;
    const channel = input[0];

    if (this.ratio === 1) {
      for (let i = 0; i < channel.length; i++) this.push(channel[i]);
      return true;
    }

    // Linear interpolation is plenty for speech at these rates.
    while (this.position < channel.length) {
      const index = Math.floor(this.position);
      const frac = this.position - index;
      const a = channel[index];
      const b = index + 1 < channel.length ? channel[index + 1] : a;
      this.push(a + (b - a) * frac);
      this.position += this.ratio;
    }
    this.position -= channel.length;
    return true;
  }

  push(sample) {
    this.buffer[this.filled++] = sample;
    if (this.filled < CHUNK_SAMPLES) return;

    const pcm = new Int16Array(CHUNK_SAMPLES);
    for (let i = 0; i < CHUNK_SAMPLES; i++) {
      const clamped = Math.max(-1, Math.min(1, this.buffer[i]));
      pcm[i] = clamped < 0 ? clamped * 0x8000 : clamped * 0x7fff;
    }
    this.port.postMessage(pcm.buffer, [pcm.buffer]);
    this.filled = 0;
  }
}

registerProcessor("pcm-recorder", PcmRecorder);
