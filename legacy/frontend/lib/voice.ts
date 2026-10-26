/**
 * The browser half of the voice interview.
 *
 * Microphone -> WebSocket -> our server -> OpenAI, and back the same way. The
 * page never talks to OpenAI and never holds a key: it sends 40 ms chunks of
 * PCM16 up as binary frames and plays back whatever binary frames come down.
 * Everything else on the socket is JSON.
 */

import { API_BASE } from "./api";

const SAMPLE_RATE = 24000;

export type Role = "user" | "assistant";

export interface Line {
  id: string;
  role: Role;
  text: string;
  final: boolean;
}

/**
 * Stage id -> how it was established: "" when it has not been, otherwise
 * "stated" / "estimated" / "inferred", or "confirmed" / "unconfirmed" for the
 * playback. Not a boolean, because a guess and an answer are not the same tick.
 */
export type Coverage = Record<string, string>;

export interface ClosedEvent {
  reason: string;
  status?: string;
  seconds?: number;
  coverage?: Coverage;
}

export interface VoiceCallHandlers {
  onReady?: (info: { maxSeconds: number; tier: string }) => void;
  onLine?: (line: Line) => void;
  onCoverage?: (coverage: Coverage) => void;
  onNotice?: (message: string) => void;
  onLevel?: (level: number) => void;
  onClosed?: (event: ClosedEvent) => void;
  onError?: (message: string) => void;
}

export function websocketUrl(path: string, ticket: string): string {
  const base = API_BASE.replace(/^http/, "ws").replace(/\/$/, "");
  return `${base}${path}?ticket=${encodeURIComponent(ticket)}`;
}

export class VoiceCall {
  private socket: WebSocket | null = null;
  private capture: AudioContext | null = null;
  private playback: AudioContext | null = null;
  private stream: MediaStream | null = null;
  private worklet: AudioWorkletNode | null = null;
  private analyser: AnalyserNode | null = null;
  private meter: number | null = null;
  /** When the next chunk of the agent's speech should start playing. */
  private playhead = 0;
  private sources = new Set<AudioBufferSourceNode>();
  private closed = false;
  private muted = false;

  constructor(private handlers: VoiceCallHandlers) {}

  /** Ask for the microphone, then open the call. Must follow a user gesture. */
  async start(wsPath: string, ticket: string): Promise<void> {
    this.stream = await navigator.mediaDevices.getUserMedia({
      audio: {
        echoCancellation: true,
        noiseSuppression: true,
        autoGainControl: true,
      },
    });

    this.capture = new AudioContext({ sampleRate: SAMPLE_RATE });
    await this.capture.resume();
    await this.capture.audioWorklet.addModule("/pcm-recorder.js");

    this.playback = new AudioContext({ sampleRate: SAMPLE_RATE });
    await this.playback.resume();
    this.playhead = this.playback.currentTime;

    await this.connect(wsPath, ticket);

    const source = this.capture.createMediaStreamSource(this.stream);
    this.worklet = new AudioWorkletNode(this.capture, "pcm-recorder", {
      processorOptions: { targetRate: SAMPLE_RATE },
    });
    this.worklet.port.onmessage = (event: MessageEvent<ArrayBuffer>) => {
      if (this.muted) return;
      if (this.socket?.readyState === WebSocket.OPEN) this.socket.send(event.data);
    };

    this.analyser = this.capture.createAnalyser();
    this.analyser.fftSize = 512;
    source.connect(this.analyser);
    source.connect(this.worklet);
    // A worklet with no destination is allowed to be starved of callbacks in
    // some browsers, so give it a silent sink.
    const sink = this.capture.createGain();
    sink.gain.value = 0;
    this.worklet.connect(sink).connect(this.capture.destination);

    this.startMeter();
  }

  private connect(wsPath: string, ticket: string): Promise<void> {
    return new Promise((resolve, reject) => {
      const socket = new WebSocket(websocketUrl(wsPath, ticket));
      socket.binaryType = "arraybuffer";
      this.socket = socket;

      socket.onopen = () => resolve();
      socket.onerror = () => {
        if (!this.closed) this.handlers.onError?.("The connection to the call dropped.");
        reject(new Error("Could not open the call."));
      };
      socket.onmessage = (event) => this.onMessage(event);
      socket.onclose = (event) => {
        // A refusal (bad ticket, call already held) arrives as a close reason
        // and nothing else, so it has to be surfaced from here.
        if (!this.closed) {
          this.closed = true;
          if (event.reason) this.handlers.onError?.(event.reason);
          this.handlers.onClosed?.({ reason: event.reason || "disconnected" });
        }
        this.teardown();
      };
    });
  }

  private onMessage(event: MessageEvent): void {
    if (event.data instanceof ArrayBuffer) {
      this.play(event.data);
      return;
    }

    let message: Record<string, unknown>;
    try {
      message = JSON.parse(String(event.data));
    } catch {
      return;
    }

    switch (message.type) {
      case "ready":
        this.handlers.onReady?.({
          maxSeconds: Number(message.max_seconds ?? 0),
          tier: String(message.tier ?? "taster"),
        });
        break;
      case "transcript":
        this.handlers.onLine?.({
          id: String(message.id),
          role: message.role === "assistant" ? "assistant" : "user",
          text: String(message.text ?? ""),
          final: Boolean(message.final),
        });
        break;
      case "coverage":
        this.handlers.onCoverage?.((message.stages ?? {}) as Coverage);
        break;
      case "notice":
        this.handlers.onNotice?.(String(message.message ?? ""));
        break;
      case "speech_started":
        // They have started talking over the agent. Whatever is queued is
        // already stale, so drop it rather than talking across them.
        this.stopPlayback();
        break;
      case "closed":
        this.closed = true;
        this.handlers.onClosed?.({
          reason: String(message.reason ?? "ended"),
          status: message.status ? String(message.status) : undefined,
          seconds: Number(message.seconds ?? 0),
          coverage: (message.coverage ?? {}) as Coverage,
        });
        break;
      case "error":
        this.handlers.onError?.(String(message.message ?? "Something went wrong."));
        break;
    }
  }

  private play(pcm: ArrayBuffer): void {
    const context = this.playback;
    if (!context) return;

    const samples = new Int16Array(pcm);
    if (!samples.length) return;

    const buffer = context.createBuffer(1, samples.length, SAMPLE_RATE);
    const channel = buffer.getChannelData(0);
    for (let i = 0; i < samples.length; i++) channel[i] = samples[i] / 0x8000;

    const source = context.createBufferSource();
    source.buffer = buffer;
    source.connect(context.destination);

    // Chunks arrive faster than they play, so each one is scheduled after the
    // last rather than at "now" -- otherwise they overlap into noise.
    const startAt = Math.max(context.currentTime + 0.05, this.playhead);
    source.start(startAt);
    this.playhead = startAt + buffer.duration;

    this.sources.add(source);
    source.onended = () => this.sources.delete(source);
  }

  private stopPlayback(): void {
    for (const source of this.sources) {
      try {
        source.stop();
      } catch {
        /* already finished */
      }
    }
    this.sources.clear();
    this.playhead = this.playback?.currentTime ?? 0;
  }

  private startMeter(): void {
    const analyser = this.analyser;
    if (!analyser || !this.handlers.onLevel) return;
    const samples = new Uint8Array(analyser.fftSize);

    this.meter = window.setInterval(() => {
      analyser.getByteTimeDomainData(samples);
      let peak = 0;
      for (const sample of samples) peak = Math.max(peak, Math.abs(sample - 128));
      this.handlers.onLevel?.(Math.min(1, peak / 64));
    }, 100);
  }

  /** Type instead of talking. Useful without a microphone, and for testing. */
  say(text: string): void {
    if (this.socket?.readyState === WebSocket.OPEN) {
      this.socket.send(JSON.stringify({ type: "text", text }));
    }
  }

  setMuted(muted: boolean): void {
    this.muted = muted;
    this.stream?.getAudioTracks().forEach((track) => (track.enabled = !muted));
  }

  /** End the call. The server stores the transcript and closes the socket. */
  end(): void {
    if (this.socket?.readyState === WebSocket.OPEN) {
      this.socket.send(JSON.stringify({ type: "end" }));
    } else {
      this.teardown();
    }
  }

  private teardown(): void {
    if (this.meter !== null) {
      window.clearInterval(this.meter);
      this.meter = null;
    }
    this.stopPlayback();
    this.worklet?.port.close();
    this.worklet?.disconnect();
    this.worklet = null;
    this.stream?.getTracks().forEach((track) => track.stop());
    this.stream = null;
    this.capture?.close().catch(() => {});
    this.capture = null;
    this.playback?.close().catch(() => {});
    this.playback = null;
  }
}
