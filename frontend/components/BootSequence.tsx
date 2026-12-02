"use client";

import { useCallback, useEffect, useRef, useState } from "react";

// SYRAX wakes (2026-12-02, second design: the owner wanted something entirely different from the interface's orb).
// About five seconds of line art, SYRAX's own sigil, nobody else's face:
//   0.0  black; one scan line crosses the screen
//   0.4  the sigil (an angular mask) draws itself, line by line
//   2.4  the eye slits ignite: a flash and a low hit
//   2.7  the whole sigil glitches (sliced, colour-split)
//   3.0  the name decodes from scrambled glyphs, then the tagline
//   4.5  a hard cut into the interface
// Sound is synthesized (Web Audio, no files) and plays only when the browser allows it. Reduced motion: the sigil and
// the name, still. Any key or click skips.

const LENGTH_MS = 5000;
const NAME = "SYRAX";
const GLYPHS = "ABCDEFGHJKLMNPQRSTUVWXYZ0123456789#%&*+<>/";

// the sigil, in a 200 x 240 box: outline, crown, brow, ridge, cheeks, jaw lines (drawn in this order)
const LINES = [
  "M100 10 L160 40 L178 110 L160 170 L128 222 L100 232 L72 222 L40 170 L22 110 L40 40 Z",
  "M70 30 L100 50 L130 30",
  "M100 50 L100 78",
  "M48 96 L100 80 L152 96",
  "M40 170 L80 158 L100 176 L120 158 L160 170",
  "M100 176 L100 232",
  "M76 194 L124 194",
  "M84 207 L116 207",
  "M22 110 L52 128",
  "M178 110 L148 128",
];
const EYES = ["M56 110 L93 117 L90 127 L60 122 Z", "M144 110 L107 117 L110 127 L140 122 Z"];

/** Sweep, ticks while it draws, the hit when the eyes ignite. Silent when audio is not allowed yet. */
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
      g.gain.exponentialRampToValueAtTime(peak, t0 + start + Math.min(0.2, dur / 3));
      g.gain.exponentialRampToValueAtTime(0.0001, t0 + start + dur);
      o.connect(g);
      g.connect(out);
      o.start(t0 + start);
      o.stop(t0 + start + dur + 0.05);
    };
    tone("sine", 900, 2400, 0, 0.35, 0.05); // the scan line
    tone("sine", 38, 46, 0.3, 4.4, 0.4); // a drone under the drawing
    LINES.forEach((_, i) => tone("square", 1800 - i * 60, 1700 - i * 60, 0.45 + i * 0.19, 0.04, 0.035)); // each line lands
    tone("sine", 140, 34, 2.4, 1.3, 1.0); // the hit
    tone("sawtooth", 220, 110, 2.4, 0.5, 0.07); // its edge
    tone("square", 300, 60, 2.7, 0.25, 0.04); // the glitch
  };
  if (ac.state === "running") go();
  else ac.resume().then(go).catch(() => {});
  return { stop: () => void ac.close().catch(() => {}) };
}

export default function BootSequence({ onDone, theme = "ultron" }: { onDone: () => void; theme?: "ultron" | "jarvis" }) {
  const doneRef = useRef(false);
  const [leaving, setLeaving] = useState(false);
  const [name, setName] = useState("");
  const [still, setStill] = useState(false);

  const finish = useCallback(() => {
    if (doneRef.current) return;
    doneRef.current = true;
    setLeaving(true);
    setTimeout(onDone, 350);
  }, [onDone]);

  useEffect(() => {
    const reduced = window.matchMedia?.("(prefers-reduced-motion: reduce)").matches ?? false;
    const timers: ReturnType<typeof setTimeout>[] = [];
    if (reduced) {
      timers.push(setTimeout(() => (setStill(true), setName(NAME)), 0));
      timers.push(setTimeout(finish, 1200));
      return () => timers.forEach(clearTimeout);
    }
    const sound = bootAudio();
    let tick: ReturnType<typeof setInterval> | null = null;
    const started = performance.now();
    timers.push(
      setTimeout(() => {
        tick = setInterval(() => {
          const s = (performance.now() - started) / 1000;
          const out = NAME.split("")
            .map((ch, i) => (s >= 3.2 + i * 0.13 ? ch : GLYPHS[Math.floor(Math.random() * GLYPHS.length)]))
            .join("");
          setName(out);
          if (out === NAME && tick) clearInterval(tick);
        }, 45);
      }, 3000),
    );
    timers.push(setTimeout(finish, LENGTH_MS));
    return () => {
      timers.forEach(clearTimeout);
      if (tick) clearInterval(tick);
      sound.stop();
    };
  }, [finish]);

  useEffect(() => {
    const skip = () => finish();
    window.addEventListener("keydown", skip);
    return () => window.removeEventListener("keydown", skip);
  }, [finish]);

  const tagline = theme === "jarvis" ? "AT YOUR SERVICE" : "AWAKE";
  return (
    <div className={`boot${leaving ? " leaving" : ""}${still ? " still" : ""}`} onClick={finish} role="presentation">
      <div className="boot-scan" aria-hidden="true" />
      <svg className="boot-sigil" viewBox="0 0 200 240" aria-hidden="true">
        <g className="boot-sigil-lines">
          {LINES.map((d, i) => (
            <path key={d} d={d} pathLength={1} className="boot-stroke" style={{ animationDelay: `${0.4 + i * 0.19}s` }} />
          ))}
        </g>
        <g className="boot-eyes-slits">
          {EYES.map((d) => (
            <path key={d} d={d} className="boot-eye" />
          ))}
        </g>
      </svg>
      <div className="boot-flash" aria-hidden="true" />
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
