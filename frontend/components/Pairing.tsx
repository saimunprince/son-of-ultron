"use client";

// The pairing screen (audit 2026-12-24, lib/pairing.ts): shown instead of the HUD while this browser has no token
// for the core, or has one the core refuses. It is not the offline state: there the core does not answer at all.

import { useState, type FormEvent } from "react";

import { tokenFromPaste } from "@/lib/pairing";
import type { UnpairedReason } from "@/lib/syraxClient";

interface Props {
  reason: UnpairedReason;
  /** a token was just sent and the core has not answered yet */
  checking: boolean;
  /** the core does not answer at all: the token could not be checked, which is not a refusal */
  offline: boolean;
  onToken: (token: string) => void;
}

export default function Pairing({ reason, checking, offline, onToken }: Props) {
  const [pasted, setPasted] = useState("");
  const [problem, setProblem] = useState<string | null>(null);

  const submit = (e: FormEvent) => {
    e.preventDefault();
    const token = tokenFromPaste(pasted);
    if (!token) {
      setProblem("That is not a token: paste what python syrax.py --token printed, on one line.");
      return;
    }
    setProblem(null);
    setPasted("");
    onToken(token);
  };

  return (
    <div className="brain-backdrop pairing">
      <div className="brain-panel" role="dialog" aria-modal="true" aria-label="Pair this browser with SYRAX">
        <div className="brain-head">
          <span>{"// PAIRING"}</span>
        </div>
        <p className="brain-intro">
          {reason === "refused"
            ? "SYRAX did not accept this browser's token, so this browser is not paired with it."
            : "This browser is not paired with SYRAX."}{" "}
          Run this on the computer SYRAX runs on; it opens this page, paired:
        </p>
        <p className="brain-intro">
          <code className="pairing-command">python syrax.py --open</code>
        </p>
        <form className="pairing-form" onSubmit={submit}>
          <label className="brain-intro" htmlFor="pairing-token">
            Or paste the token here (<code>python syrax.py --token</code> prints it):
          </label>
          <div className="command-row">
            <input
              id="pairing-token"
              className="command-input"
              type="password"
              autoComplete="off"
              spellCheck={false}
              placeholder="token"
              value={pasted}
              onChange={(e) => setPasted(e.target.value)}
            />
            <button type="submit" className="hud-btn" disabled={checking || !pasted.trim()}>
              {checking ? "CHECKING…" : "PAIR"}
            </button>
          </div>
        </form>
        {problem && <div className="hud-error" role="alert">{problem}</div>}
        {offline && !problem && (
          <div className="hud-error" role="status">SYRAX is not answering. Start it (python syrax.py); the token is kept and tried again.</div>
        )}
      </div>
    </div>
  );
}
