"use client";

import { useCallback, useEffect, useRef, useState } from "react";

import { BOOT_MS, NAME_AT, reach, wave } from "@/lib/bootWave";

// SYRAX wakes (third design, 2026-12-20: the owner did not like the mask, it looked like a robot).
// No face and no ring: a voice. About four seconds:
//   0.0  black; a point of light in the centre
//   0.1  the point opens into one thin line across the screen
//   0.65 the line speaks: two syllables of a waveform
//   2.0  it falls silent and draws in
//   2.15 the name comes into focus above the line, then the tagline below it
//   4.0  a soft fade into the interface
// Sound is synthesized (Web Audio, no files) and plays only when the browser allows it. Reduced motion: the name
// over the line, still. Any key or click skips.

const NAME = "SYRAX";
const LAYERS = [
  { alpha: 0.22, gain: 1.25, width: 1 },
  { alpha: 0.45, gain: 0.8, width: 1 },
  { alpha: 1, gain: 1, width: 1.6 },
];

/** A low breath under the line, two soft voiced tones, a quiet chord when the name appears. */
function bootAudio(): { stop: () => void } {
  const w = window as unknown as { AudioContext?: typeof AudioContext; webkitAudioContext?: typeof AudioContext };
  const AC = w.AudioContext || w.webkitAudioContext;
  if (!AC) return { stop: () => {} };
  let ac: AudioContext;
  try {
    ac = new AC();
  } catch {
    return { stop: () => {} };
  }
  const go = () => {
    if (ac.state !== "running") return;
    const t0 = ac.currentTime + 0.02;
    const out = ac.createGain();
    out.gain.value = 0.18;
    out.connect(ac.destination);
    const tone = (type: OscillatorType, f0: number, f1: number, start: number, dur: number, peak: number) => {
      const o = ac.createOscillator();
      const g = ac.createGain();
      o.type = type;
      o.frequency.setValueAtTime(f0, t0 + start);
      o.frequency.exponentialRampToValueAtTime(f1, t0 + start + dur);
      g.gain.setValueAtTime(0.0001, t0 + start);
      g.gain.exponentialRampToValueAtTime(peak, t0 + start + Math.min(0.25, dur / 3));
      g.gain.exponentialRampToValueAtTime(0.0001, t0 + start + dur);
      o.connect(g);
      g.connect(out);
      o.start(t0 + start);
      o.stop(t0 + start + dur + 0.05);
    };
    tone("sine", 52, 60, 0.1, 3.6, 0.35); // the breath
    tone("triangle", 196, 174, 0.65, 0.55, 0.16); // "SY"
    tone("triangle", 174, 130, 1.22, 0.85, 0.22); // "RAX"
    tone("sine", 523, 523, NAME_AT, 1.5, 0.09); // the name: a fifth, held
    tone("sine", 784, 784, NAME_AT + 0.05, 1.4, 0.05);
  };
  if (ac.state === "running") go();
  else ac.resume().then(go).catch(() => {});
  return { stop: () => void ac.close().catch(() => {}) };
}

/** The theme's colour as "r g b". */
function accent(): string {
  return getComputedStyle(document.documentElement).getPropertyValue("--accent-rgb").trim() || "255 0 0";
}

/** Draws the line as it is `s` seconds into the boot. */
function draw(canvas: HTMLCanvasElement, s: number, color: string) {
  const ratio = Math.min(2, window.devicePixelRatio || 1);
  const width = canvas.clientWidth;
  const height = canvas.clientHeight;
  if (canvas.width !== Math.round(width * ratio) || canvas.height !== Math.round(height * ratio)) {
    canvas.width = Math.round(width * ratio);
    canvas.height = Math.round(height * ratio);
  }
  const g = canvas.getContext("2d");
  if (!g) return;
  g.setTransform(ratio, 0, 0, ratio, 0, 0);
  g.clearRect(0, 0, width, height);
  const half = (Math.min(width * 0.86, 1500) / 2) * reach(s);
  const mid = height / 2;
  const tall = height * 0.42;
  if (half < 1) {
    g.fillStyle = `rgb(${color})`;
    g.beginPath();
    g.arc(width / 2, mid, 1.6, 0, Math.PI * 2);
    g.fill();
    return;
  }
  g.lineJoin = "round";
  g.shadowColor = `rgb(${color} / 0.8)`;
  LAYERS.forEach((layer, i) => {
    const fade = g.createLinearGradient(width / 2 - half, 0, width / 2 + half, 0);
    fade.addColorStop(0, `rgb(${color} / 0)`);
    fade.addColorStop(0.18, `rgb(${color} / ${layer.alpha})`);
    fade.addColorStop(0.82, `rgb(${color} / ${layer.alpha})`);
    fade.addColorStop(1, `rgb(${color} / 0)`);
    g.strokeStyle = fade;
    g.lineWidth = layer.width;
    g.shadowBlur = i === LAYERS.length - 1 ? 14 : 0;
    g.beginPath();
    const steps = Math.max(48, Math.round(half / 2));
    for (let n = 0; n <= steps; n++) {
      const x = (n / steps) * 2 - 1;
      const px = width / 2 + x * half;
      const py = mid + wave(x, s, i) * layer.gain * tall;
      if (n === 0) g.moveTo(px, py);
      else g.lineTo(px, py);
    }
    g.stroke();
  });
}

export default function BootSequence({ onDone, theme = "ultron" }: { onDone: () => void; theme?: "ultron" | "jarvis" }) {
  const doneRef = useRef(false);
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const [leaving, setLeaving] = useState(false);
  const [named, setNamed] = useState(false);
  const [still, setStill] = useState(false);

  const finish = useCallback(() => {
    if (doneRef.current) return;
    doneRef.current = true;
    setLeaving(true);
    setTimeout(onDone, 450);
  }, [onDone]);

  useEffect(() => {
    const canvas = canvasRef.current;
    const reduced = window.matchMedia?.("(prefers-reduced-motion: reduce)").matches ?? false;
    const timers: ReturnType<typeof setTimeout>[] = [];
    if (reduced) {
      timers.push(
        setTimeout(() => {
          setStill(true);
          setNamed(true);
        }, 0),
      );
      timers.push(setTimeout(finish, 1200));
      return () => timers.forEach(clearTimeout);
    }
    const sound = bootAudio();
    const started = performance.now();
    let frame = 0;
    const step = () => {
      if (canvas) draw(canvas, (performance.now() - started) / 1000, accent()); // the saved theme arrives after the first frame
      frame = requestAnimationFrame(step);
    };
    frame = requestAnimationFrame(step);
    timers.push(setTimeout(() => setNamed(true), NAME_AT * 1000));
    timers.push(setTimeout(finish, BOOT_MS));
    return () => {
      timers.forEach(clearTimeout);
      cancelAnimationFrame(frame);
      sound.stop();
    };
  }, [finish]);

  // reduced motion: one still frame, drawn again when the saved theme arrives
  useEffect(() => {
    if (!still) return;
    // on the next frame: the page takes the theme's colours in an effect that runs after this one
    const frame = requestAnimationFrame(() => {
      if (canvasRef.current) draw(canvasRef.current, BOOT_MS / 1000, accent());
    });
    return () => cancelAnimationFrame(frame);
  }, [still, theme]);

  useEffect(() => {
    const skip = () => finish();
    window.addEventListener("keydown", skip);
    return () => window.removeEventListener("keydown", skip);
  }, [finish]);

  const tagline = theme === "jarvis" ? "AT YOUR SERVICE" : "AWAKE";
  return (
    <div className={`boot${leaving ? " leaving" : ""}${still ? " still" : ""}`} onClick={finish} role="presentation">
      <canvas ref={canvasRef} className="boot-wave" aria-hidden="true" />
      {named && (
        <>
          <div className="boot-name" aria-label="SYRAX">
            {NAME}
          </div>
          <div className="boot-tagline">{tagline}</div>
        </>
      )}
      <div className="boot-skip">click or press any key to skip</div>
    </div>
  );
}
