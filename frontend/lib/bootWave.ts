// The shape of SYRAX's boot (third design, 2026-12-20): one line that speaks. No face, no ring.
// Pure numbers, so the timing can be tested without a browser. `s` is seconds since the boot began.

export const BOOT_MS = 4000;
/** When the name appears. */
export const NAME_AT = 2.15;
/** How wide the line stays under the name, as a part of its full width. */
export const REST = 0.34;

const clamp = (v: number) => Math.min(1, Math.max(0, v));
const smooth = (v: number) => {
  const t = clamp(v);
  return t * t * (3 - 2 * t);
};

/** One spoken syllable: quick rise, slower fall. */
function syllable(s: number, start: number, length: number): number {
  const t = (s - start) / length;
  if (t <= 0 || t >= 1) return 0;
  return Math.sin(Math.PI * Math.pow(t, 0.6));
}

/** How loud the line is, 0..1: silence, two syllables ("SY", "RAX"), silence again before the name. */
export function loudness(s: number): number {
  return clamp(0.72 * syllable(s, 0.65, 0.55) + syllable(s, 1.22, 0.85));
}

/** How far the line reaches from the centre, 0..1: it opens, holds, then draws in to rest under the name. */
export function reach(s: number): number {
  if (s < 2.0) return smooth((s - 0.1) / 0.5);
  return 1 - (1 - REST) * smooth((s - 2.0) / 0.45);
}

/** The height of the line at `x` (-1 left edge .. 1 right edge), -1..1. Still at both ends. */
export function wave(x: number, s: number, layer = 0): number {
  if (x <= -1 || x >= 1) return 0;
  const window = Math.pow(Math.cos((x * Math.PI) / 2), 2);
  const p = s * (5 + layer * 1.3) + layer * 1.7;
  const voice = 0.55 * Math.sin(x * 9 + p) + 0.3 * Math.sin(x * 21 - p * 1.6) + 0.15 * Math.sin(x * 43 + p * 2.3);
  return loudness(s) * window * voice;
}
