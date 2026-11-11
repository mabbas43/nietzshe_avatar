/**
 * Browser audio for the voice channel (SPEC section 11-12).
 *
 * Both directions use raw PCM16 mono at 16 kHz: the mic is captured at the device rate,
 * downsampled and sent in 40ms frames; TTS audio from the server is queued and played back
 * gaplessly, and the queue can be flushed instantly when the server sends `interrupt`.
 */

export const SAMPLE_RATE = 16_000;
const FRAME_SAMPLES = 640; // 40ms at 16 kHz

/** Linear-interpolation resample from `fromRate` to `toRate`. */
export function downsample(
  input: Float32Array,
  fromRate: number,
  toRate: number,
): Float32Array {
  if (fromRate === toRate) {
    return input;
  }
  const ratio = fromRate / toRate;
  const length = Math.floor(input.length / ratio);
  const output = new Float32Array(length);
  for (let i = 0; i < length; i++) {
    const position = i * ratio;
    const left = Math.floor(position);
    const right = Math.min(left + 1, input.length - 1);
    const weight = position - left;
    output[i] = input[left] * (1 - weight) + input[right] * weight;
  }
  return output;
}

export function floatToPcm16(input: Float32Array): Int16Array {
  const output = new Int16Array(input.length);
  for (let i = 0; i < input.length; i++) {
    const s = Math.max(-1, Math.min(1, input[i]));
    output[i] = s < 0 ? s * 0x8000 : s * 0x7fff;
  }
  return output;
}

export function pcm16ToFloat(buffer: ArrayBuffer): Float32Array {
  const input = new Int16Array(buffer, 0, Math.floor(buffer.byteLength / 2));
  const output = new Float32Array(input.length);
  for (let i = 0; i < input.length; i++) {
    output[i] = input[i] / 0x8000;
  }
  return output;
}

/** Root-mean-square level of a float buffer, 0..1, for the mic meter. */
export function level(input: Float32Array): number {
  let sum = 0;
  for (let i = 0; i < input.length; i++) {
    sum += input[i] * input[i];
  }
  return input.length ? Math.sqrt(sum / input.length) : 0;
}

// Runs on the audio thread and posts raw float chunks to the main thread.
const WORKLET_SOURCE = `
class CaptureProcessor extends AudioWorkletProcessor {
  process(inputs) {
    const channel = inputs[0] && inputs[0][0];
    if (channel) this.port.postMessage(channel.slice(0));
    return true;
  }
}
registerProcessor("capture-processor", CaptureProcessor);
`;

export class MicError extends Error {}

export class MicCapture {
  private context: AudioContext | null = null;
  private stream: MediaStream | null = null;
  private node: AudioWorkletNode | null = null;
  private pending: number[] = [];

  async start(
    onFrame: (pcm: ArrayBuffer) => void,
    onLevel?: (value: number) => void,
  ) {
    try {
      this.stream = await navigator.mediaDevices.getUserMedia({
        audio: {
          channelCount: 1,
          // Echo cancellation keeps the assistant's own voice from triggering barge-in.
          echoCancellation: true,
          noiseSuppression: true,
          autoGainControl: true,
        },
      });
    } catch (error) {
      throw new MicError(
        error instanceof Error ? error.message : "microphone unavailable",
      );
    }
    this.context = new AudioContext();
    const url = URL.createObjectURL(
      new Blob([WORKLET_SOURCE], { type: "text/javascript" }),
    );
    try {
      await this.context.audioWorklet.addModule(url);
    } finally {
      URL.revokeObjectURL(url);
    }
    const source = this.context.createMediaStreamSource(this.stream);
    this.node = new AudioWorkletNode(this.context, "capture-processor");
    const rate = this.context.sampleRate;
    this.node.port.onmessage = (event: MessageEvent<Float32Array>) => {
      onLevel?.(level(event.data));
      const resampled = downsample(event.data, rate, SAMPLE_RATE);
      for (let i = 0; i < resampled.length; i++) {
        this.pending.push(resampled[i]);
      }
      while (this.pending.length >= FRAME_SAMPLES) {
        const frame = Float32Array.from(this.pending.splice(0, FRAME_SAMPLES));
        onFrame(floatToPcm16(frame).buffer as ArrayBuffer);
      }
    };
    source.connect(this.node);
  }

  stop() {
    this.node?.disconnect();
    this.stream?.getTracks().forEach((track) => track.stop());
    void this.context?.close().catch(() => undefined);
    this.node = null;
    this.stream = null;
    this.context = null;
    this.pending = [];
  }
}

/** Gapless playback of PCM16 chunks, with an instant flush for barge-in. */
export class PcmPlayer {
  private context: AudioContext | null = null;
  private nextTime = 0;
  private sources = new Set<AudioBufferSourceNode>();

  private ensure(): AudioContext {
    if (!this.context) {
      this.context = new AudioContext({ sampleRate: SAMPLE_RATE });
    }
    return this.context;
  }

  /** Call from a user gesture so the browser allows audio. */
  async resume() {
    await this.ensure().resume();
  }

  enqueue(chunk: ArrayBuffer) {
    const context = this.ensure();
    const samples = pcm16ToFloat(chunk);
    if (samples.length === 0) {
      return;
    }
    const buffer = context.createBuffer(1, samples.length, SAMPLE_RATE);
    buffer.copyToChannel(samples as Float32Array<ArrayBuffer>, 0);
    const source = context.createBufferSource();
    source.buffer = buffer;
    source.connect(context.destination);
    const startAt = Math.max(context.currentTime + 0.02, this.nextTime);
    source.start(startAt);
    this.nextTime = startAt + buffer.duration;
    this.sources.add(source);
    source.onended = () => this.sources.delete(source);
  }

  get playing(): boolean {
    return this.sources.size > 0;
  }

  /** Stop everything now and drop whatever is queued. */
  clear() {
    for (const source of this.sources) {
      try {
        source.stop();
      } catch {
        // Already stopped.
      }
    }
    this.sources.clear();
    this.nextTime = 0;
  }

  close() {
    this.clear();
    void this.context?.close().catch(() => undefined);
    this.context = null;
  }
}
