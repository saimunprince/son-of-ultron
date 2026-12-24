"use client";

// Audit 2026-12-24: a render error outside the five Guard-wrapped HUD parts (components/Guard.tsx) blanked the whole
// page, and nothing said that only the page had stopped. Next shows this in place of the page; the root layout, its
// fonts and the theme stay. The core is another process: it keeps running and nothing it does is lost.

import { useEffect } from "react";

export default function PageError({ error, retry }: { error: unknown; retry: () => void }) {
  useEffect(() => {
    console.error("SYRAX: the page stopped after an error; the core keeps running.", error);
  }, [error]);
  // a value thrown in the browser arrives as it was thrown: it may not be an Error
  const message = error instanceof Error ? error.message : String(error);
  return (
    <main
      role="alert"
      style={{ height: "100%", display: "grid", placeContent: "center", justifyItems: "center", gap: 14, padding: "var(--gutter)", textAlign: "center" }}
    >
      <h1 style={{ color: "var(--danger)", fontSize: 15, fontWeight: 600, letterSpacing: "0.18em", textTransform: "uppercase" }}>
        The page stopped after an error
      </h1>
      <p style={{ maxWidth: 640, fontFamily: "var(--font-code)", fontSize: 12, color: "var(--text-dim)", overflowWrap: "anywhere" }}>
        {message || "No message."}
      </p>
      <p style={{ fontSize: 13 }}>The core keeps running. Only this page stopped.</p>
      <button type="button" className="hud-btn" onClick={() => retry()}>
        RELOAD
      </button>
    </main>
  );
}
