"use client";

// Audit 2026-12-24: an error in the root layout itself has no boundary above it but this one (app/error.tsx covers
// the page under the layout). Next renders this as its own document, without the layout's stylesheet or theme, so
// the few colours it needs are written here: the default theme's own values from app/globals.css.

import { useEffect } from "react";

const BG = "#0c0202";
const TEXT = "#fccdcd";
const DIM = "#b86d6d";
const DANGER = "#ff4d4d";

export default function GlobalError({ error, retry }: { error: unknown; retry: () => void }) {
  useEffect(() => {
    console.error("SYRAX: the page stopped after an error; the core keeps running.", error);
  }, [error]);
  const message = error instanceof Error ? error.message : String(error);
  return (
    <html lang="en">
      <body
        role="alert"
        style={{
          margin: 0, minHeight: "100vh", display: "grid", placeContent: "center", justifyItems: "center", gap: 14, padding: 24,
          textAlign: "center", background: BG, color: TEXT, fontFamily: '"Chakra Petch", "Segoe UI", system-ui, sans-serif',
        }}
      >
        <title>SYRAX</title>
        <h1 style={{ margin: 0, color: DANGER, fontSize: 15, fontWeight: 600, letterSpacing: "0.18em", textTransform: "uppercase" }}>
          The page stopped after an error
        </h1>
        <p style={{ margin: 0, maxWidth: 640, fontFamily: '"JetBrains Mono", "Courier New", monospace', fontSize: 12, color: DIM, overflowWrap: "anywhere" }}>
          {message || "No message."}
        </p>
        <p style={{ margin: 0, fontSize: 13 }}>The core keeps running. Only this page stopped.</p>
        <button
          type="button"
          onClick={() => retry()}
          style={{
            padding: "8px 18px", background: "transparent", color: TEXT, border: `1px solid ${DANGER}`, cursor: "pointer",
            font: "inherit", fontSize: 12, letterSpacing: "0.14em",
          }}
        >
          RELOAD
        </button>
      </body>
    </html>
  );
}
