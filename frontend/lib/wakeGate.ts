/* The local wake word (2026-12-16): with it on, a sentence is read on this computer first and goes to an online
 * recogniser only once the name SYRAX was heard in it (backend: /stt?gate=name, voice.transcribe).
 * Pure and dependency-free so it can be tested without a browser. */

export interface GateContext {
  /** the local wake word is switched on (WAKE: ON and LOCAL: ON) */
  local: boolean;
  /** a held push-to-talk key: the human is addressing SYRAX */
  pushed: boolean;
  /** inside the follow-up window or SYRAX waits for an answer: the human is addressing SYRAX */
  armed: boolean;
  /** SYRAX's voice is playing: a word said over it is most likely "stop", and a short "stop" is the word a small
   * local model mishears most (measured: "Stop." read as "So."), so it is read the usual way */
  speaking?: boolean;
}

/** Where an utterance is sent to be read: through the local gate unless the human is already addressing SYRAX. */
export function sttPath(ctx: GateContext): string {
  return ctx.local && !ctx.pushed && !ctx.armed && !ctx.speaking ? "/stt?gate=name" : "/stt";
}

/** Whether the browser's own speech recognition may listen: it sends every sound to its maker's servers, so
 * never while the local wake word is on. */
export function browserEarAllowed(local: boolean, available: boolean, failed: boolean): boolean {
  return !local && available && !failed;
}

export const LOCAL_WAKE_NOTE = 'Local wake word: speech is read on this computer; nothing is sent until you say "SYRAX" (or talk over its voice).';
