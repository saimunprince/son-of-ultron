"use client";

import { useCallback, useEffect, useRef, useState } from "react";

// SYRAX wakes (redesigned 2026-12-02: the owner did not like the old one, a terminal list, Ultron's eyes and his lines).
// About five seconds, drawn on one canvas, every beat SYRAX's own:
//   0.0  dark, one point of light and a low hum
//   0.5  shards fly in from every edge and lock into a ring (a rising sweep)
//   1.9  the ring turns into a core: hexagon, counter-rotating arcs, a sweep of light
//   3.0  the name resolves from scrambled glyphs, a shockwave and a low hit
//   4.6  the core draws in and the interface takes over
// Sound is synthesized (Web Audio, no files) and only plays when the browser allows it. Reduced motion: the name, briefly.
// Any key or click skips.

const LENGTH_MS = 5200;
const NAME = "SYRAX";
const GLYPHS = "ABCDEFGHJKLMNPQRSTUVWXYZ0123456789#%&*+<>/";
const STATUS = ["CORE", "MEMORY", "VOICE", "SENSES", "WILL"];

type Shard = { a: number; r0: number; len: number; delay: number; spin: number };

function accentRGB(): [number, number, number] {
  const raw = getComputedStyle(document.documentElement).getPropertyValue("--accent-rgb").trim();
  const parts = raw.split(/[\s,]+/).map(Number).filter((n) => !Number.isNaN(n));
  return parts.length >= 3 ? [parts[0], parts[1], parts[2]] : [255, 40, 40];
}

const clamp01 = (t: number) => Math.min(1, Math.max(0, t));
const ease = (t: number) => 1 - Math.pow(1 - clamp01(t), 3);

/** The boot's sound: hum, rising sweep, lock ticks, the hit under the name. Silent when audio is not allowed yet. */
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
    out.gain.value = 0.22;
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
    tone("sine", 42, 55, 0, 4.8, 0.5); // the hum under everything
    tone("sawtooth", 90, 880, 0.5, 1.5, 0.08); // shards rushing in
    [1.9, 2.05, 2.2, 2.35, 2.5].forEach((s, i) => tone("square", 1400 + i * 180, 1200 + i * 180, s, 0.06, 0.05)); // locks
    tone("sine", 120, 38, 3.0, 1.2, 0.9); // the hit under the name
    tone("triangle", 660, 990, 3.0, 0.9, 0.06); // its shimmer
  };
  if (ac.state === "running") go();
  else ac.resume().then(go).catch(() => {});
  return { stop: () => void ac.close().catch(() => {}) };
}

export default function BootSequence({ onDone, theme = "ultron" }: { onDone: () => void; theme?: "ultron" | "jarvis" }) {
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const doneRef = useRef(false);
  const [leaving, setLeaving] = useState(false);
  const [name, setName] = useState("");
  const [status, setStatus] = useState(0);

  const finish = useCallback(() => {
    if (doneRef.current) return;
    doneRef.current = true;
    setLeaving(true);
    setTimeout(onDone, 600);
  }, [onDone]);

  // the drawing: one requestAnimationFrame loop, time-based so a slow frame never slows the boot
  useEffect(() => {
    const reduced = window.matchMedia?.("(prefers-reduced-motion: reduce)").matches ?? false;
    const canvas = canvasRef.current;
    const ctx = canvas?.getContext("2d");
    if (reduced || !canvas || !ctx) {
      const t0 = setTimeout(() => setName(NAME), 0);
      const t1 = setTimeout(finish, 900);
      return () => {
        clearTimeout(t0);
        clearTimeout(t1);
      };
    }
    const [R, G, B] = accentRGB();
    const col = (a: number) => `rgba(${R},${G},${B},${a})`;
    const shards: Shard[] = Array.from({ length: 72 }, (_, i) => ({
      a: (i / 72) * Math.PI * 2 + (Math.random() - 0.5) * 0.08,
      r0: 0.75 + Math.random() * 0.5,
      len: 0.03 + Math.random() * 0.05,
      delay: Math.random() * 0.45,
      spin: (Math.random() - 0.5) * 2,
    }));
    const sound = bootAudio();
    const started = performance.now();
    let raf = 0;
    let shownName = "";

    const draw = (now: number) => {
      const ms = now - started;
      const s = ms / 1000;
      const dpr = window.devicePixelRatio || 1;
      const w = canvas.clientWidth;
      const h = canvas.clientHeight;
      if (canvas.width !== Math.round(w * dpr) || canvas.height !== Math.round(h * dpr)) {
        canvas.width = Math.round(w * dpr);
        canvas.height = Math.round(h * dpr);
      }
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      ctx.clearRect(0, 0, w, h);
      const cx = w / 2;
      const cy = h * 0.42;
      const unit = Math.min(w, h);
      const ring = unit * 0.16;
      const exit = ease((s - 4.6) / 0.5); // the core drawing in at the end
      const scale = 1 - exit * 0.85;

      // 1. the first light
      const spark = clamp01(s / 0.5) * (1 - clamp01((s - 1.6) / 0.6));
      if (spark > 0) {
        const g = ctx.createRadialGradient(cx, cy, 0, cx, cy, unit * 0.08);
        g.addColorStop(0, col(0.9 * spark));
        g.addColorStop(1, col(0));
        ctx.fillStyle = g;
        ctx.beginPath();
        ctx.arc(cx, cy, unit * 0.08, 0, Math.PI * 2);
        ctx.fill();
      }

      // 2. shards fly in and lock into the ring
      ctx.lineCap = "round";
      for (const sh of shards) {
        const p = ease((s - 0.5 - sh.delay) / 1.0);
        if (p <= 0) continue;
        const r = (sh.r0 * unit * (1 - p) + ring * p) * scale;
        const a = sh.a + sh.spin * (1 - p) + s * 0.15 * p;
        const len = sh.len * unit * (1 - p * 0.6) * scale;
        const x = cx + Math.cos(a) * r;
        const y = cy + Math.sin(a) * r;
        ctx.strokeStyle = col((0.25 + 0.65 * p) * (1 - exit));
        ctx.lineWidth = 1 + p * 1.5;
        ctx.beginPath();
        ctx.moveTo(x, y);
        ctx.lineTo(x + Math.cos(a + Math.PI / 2) * len, y + Math.sin(a + Math.PI / 2) * len);
        ctx.stroke();
      }

      // 3. the core: hexagon, counter-rotating arcs, a sweep of light
      const core = ease((s - 1.9) / 0.9) * (1 - exit);
      if (core > 0) {
        ctx.save();
        ctx.translate(cx, cy);
        ctx.shadowColor = col(0.8);
        ctx.shadowBlur = 18;
        ctx.strokeStyle = col(0.85 * core);
        ctx.lineWidth = 2;
        ctx.beginPath();
        for (let i = 0; i <= 6; i++) {
          const a = (i / 6) * Math.PI * 2 + s * 0.4;
          const r = ring * 0.62 * core * scale;
          if (i === 0) ctx.moveTo(Math.cos(a) * r, Math.sin(a) * r);
          else ctx.lineTo(Math.cos(a) * r, Math.sin(a) * r);
        }
        ctx.stroke();
        for (let k = 0; k < 3; k++) {
          const r = ring * (1.12 + k * 0.16) * scale;
          const dir = k % 2 ? -1 : 1;
          const a0 = s * (0.9 - k * 0.25) * dir + k;
          ctx.strokeStyle = col((0.6 - k * 0.15) * core);
          ctx.lineWidth = 2 - k * 0.5;
          ctx.beginPath();
          ctx.arc(0, 0, r, a0, a0 + Math.PI * (0.55 + 0.25 * k) * core);
          ctx.stroke();
          ctx.beginPath();
          ctx.arc(0, 0, r, a0 + Math.PI, a0 + Math.PI + Math.PI * 0.3 * core);
          ctx.stroke();
        }
        if (typeof ctx.createConicGradient === "function") {
          const sg = ctx.createConicGradient(s * 2.4, 0, 0);
          sg.addColorStop(0, col(0.35 * core));
          sg.addColorStop(0.12, col(0));
          sg.addColorStop(1, col(0));
          ctx.fillStyle = sg;
          ctx.beginPath();
          ctx.arc(0, 0, ring * 0.98 * scale, 0, Math.PI * 2);
          ctx.fill();
        }
        const heart = 0.5 + 0.5 * Math.sin(s * 6);
        const hg = ctx.createRadialGradient(0, 0, 0, 0, 0, ring * 0.45 * scale);
        hg.addColorStop(0, `rgba(255,255,255,${0.55 * core})`);
        hg.addColorStop(0.3, col((0.5 + 0.3 * heart) * core));
        hg.addColorStop(1, col(0));
        ctx.fillStyle = hg;
        ctx.beginPath();
        ctx.arc(0, 0, ring * 0.45 * scale, 0, Math.PI * 2);
        ctx.fill();
        ctx.restore();
      }

      // 4. the shockwave and flash under the name
      const wave = (s - 3.0) / 1.1;
      if (wave > 0 && wave < 1) {
        ctx.strokeStyle = col(0.6 * (1 - wave));
        ctx.lineWidth = 3 * (1 - wave) + 0.5;
        ctx.beginPath();
        ctx.arc(cx, cy, ring + ease(wave) * unit * 0.7, 0, Math.PI * 2);
        ctx.stroke();
      }
      if (s > 2.95 && s < 3.12) {
        ctx.fillStyle = `rgba(255,255,255,${0.18 * (1 - (s - 2.95) / 0.17)})`;
        ctx.fillRect(0, 0, w, h);
      }

      // the name decodes: each letter settles from scrambled glyphs, left to right
      if (s >= 3.0 && shownName !== NAME) {
        shownName = NAME.split("")
          .map((ch, i) => (s >= 3.25 + i * 0.14 ? ch : GLYPHS[Math.floor(Math.random() * GLYPHS.length)]))
          .join("");
        setName(shownName);
      }
      setStatus(Math.min(STATUS.length, Math.max(0, Math.floor((s - 1.9) / 0.15) + 1)));

      if (ms >= LENGTH_MS) {
        finish();
        return;
      }
      raf = requestAnimationFrame(draw);
    };
    raf = requestAnimationFrame(draw);
    return () => {
      cancelAnimationFrame(raf);
      sound.stop();
    };
  }, [finish]);

  // any key or click: straight to the end
  useEffect(() => {
    const skip = () => finish();
    window.addEventListener("keydown", skip);
    return () => window.removeEventListener("keydown", skip);
  }, [finish]);

  const tagline = theme === "jarvis" ? "AT YOUR SERVICE" : "AWAKE";
  return (
    <div className={`boot${leaving ? " leaving" : ""}`} onClick={finish} role="presentation">
      <canvas ref={canvasRef} className="boot-canvas" aria-hidden="true" />
      <div className="boot-status" aria-hidden="true">
        {STATUS.slice(0, status).map((l) => (
          <span key={l} className="boot-status-item">
            {l}
          </span>
        ))}
      </div>
      {name && (
        <div className="boot-reveal" aria-label="SYRAX">
          <div className="boot-name">{name}</div>
          {name === NAME && <div className="boot-tagline">{tagline}</div>}
        </div>
      )}
      <div className="boot-skip">click or press any key to skip</div>
    </div>
  );
}
