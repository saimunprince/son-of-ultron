"use client";

import { useEffect, useState } from "react";
import type { BrainScore, ClientMessage, Objective, ObjectiveCheck, ObjectiveStatus, Proposal, SkillRow, MemoryFact } from "@/lib/syraxClient";

/** What proves an objective done. A task's own words never do. */
const CHECKS: { kind: string; label: string; field: string | null }[] = [
  { kind: "change_released", label: "a commit is released", field: null },
  { kind: "file_present", label: "a file exists", field: "path" },
  { kind: "file_absent", label: "a file is gone", field: "path" },
  { kind: "tool_verified", label: "a tool works", field: "tool" },
  { kind: "quality_case_passes", label: "a quality case passes", field: "case" },
  { kind: "knowledge_stored", label: "it learned about", field: "topic" },
  { kind: "skill_verified", label: "a skill is verified", field: "name" },
];

export type MindTab = "briefing" | "objectives" | "proposals" | "skills" | "memory" | "brains";

export interface MindData {
  briefing: string | null;
  objectives: Objective[] | null;
  proposals: Proposal[] | null;
  skills: SkillRow[] | null;
  memories?: MemoryFact[] | null;
  scorecard: Record<string, BrainScore> | null;
  /** per kind of work: {kind: {brain: {graded, ok, quality}}} (Phase 7 routing evidence) */
  byKind?: Record<string, Record<string, { graded: number; ok: number; quality: number }>> | null;
}

interface Props {
  tab: MindTab;
  data: MindData;
  onTab: (tab: MindTab) => void;
  /** false when nothing was sent (the link is down): the forms keep what was typed */
  send: (msg: ClientMessage) => boolean;
  onClose: () => void;
}

const TABS: [MindTab, string][] = [
  ["briefing", "BRIEFING"],
  ["objectives", "OBJECTIVES"],
  ["proposals", "PROPOSALS"],
  ["skills", "SKILLS"],
  ["memory", "MEMORY"],
  ["brains", "BRAINS"],
];

/** What each tab asks the backend for. */
export function mindRequest(tab: MindTab): ClientMessage {
  switch (tab) {
    case "briefing":
      return { type: "briefing", hours: 24 };
    case "objectives":
      return { type: "objectives", limit: 50 };
    case "proposals":
      return { type: "proposals", limit: 10 };
    case "skills":
      return { type: "skills" };
    case "memory":
      return { type: "memories" };
    case "brains":
      return { type: "self_model", section: "brains" };
  }
}

const STATUS_ORDER: ObjectiveStatus[] = ["ACTIVE", "OPEN", "BLOCKED", "DONE", "DROPPED"];

function ago(ts: number | null | undefined): string {
  if (!ts) return "never";
  const s = Math.max(0, Math.round(Date.now() / 1000 - ts));
  if (s < 60) return `${s}s ago`;
  if (s < 3600) return `${Math.round(s / 60)}m ago`;
  if (s < 86400) return `${Math.round(s / 3600)}h ago`;
  return `${Math.round(s / 86400)}d ago`;
}

function pct(v: number | null | undefined): string {
  return v == null ? "—" : `${Math.round(v * 100)}%`;
}

/** SYRAX's own mind: what it did, is pursuing, proposes, has learned, and how its brains perform.
 *  The frontend draws and forwards the human's decisions; the backend judges. */
export default function MindPanel({ tab, data, onTab, send, onClose }: Props) {
  const [showClosed, setShowClosed] = useState(false);
  const [pending, setPending] = useState<{ id: number; status: "OPEN" | "DROPPED" } | null>(null);
  const [note, setNote] = useState("");
  const [goal, setGoal] = useState("");
  const [priority, setPriority] = useState(3);
  const [checkKind, setCheckKind] = useState(CHECKS[0].kind);
  const [checkArg, setCheckArg] = useState("");
  const check = CHECKS.find((c) => c.kind === checkKind) ?? CHECKS[0];
  const ready = goal.trim() !== "" && (check.field === null || checkArg.trim() !== "");

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  const refresh = () => send(mindRequest(tab));

  const decide = () => {
    if (!pending || !note.trim()) return;
    if (!send({ type: "objective_update", id: pending.id, status: pending.status, note: note.trim() })) return;
    setPending(null);
    setNote("");
    setTimeout(refresh, 400);
  };

  const addObjective = () => {
    if (!ready) return;
    const spec: ObjectiveCheck = check.field ? { kind: check.kind, [check.field]: checkArg.trim() } : { kind: check.kind };
    if (!send({ type: "objective_add", goal: goal.trim(), priority, check: spec })) return;
    setGoal("");
    setCheckArg("");
    setTimeout(refresh, 400);
  };

  const objectives = data.objectives ?? [];
  const live = objectives.filter((o) => !["DONE", "DROPPED"].includes(o.status));
  const closed = objectives.filter((o) => ["DONE", "DROPPED"].includes(o.status));
  const sorted = (rows: Objective[]) =>
    [...rows].sort((a, b) => STATUS_ORDER.indexOf(a.status) - STATUS_ORDER.indexOf(b.status) || b.priority - a.priority || b.updated - a.updated);

  const objectiveRow = (o: Objective) => (
    <li key={o.id} className={`mind-obj obj-${o.status.toLowerCase()}`}>
      <div className="mind-obj-main">
        <span className="mind-badge">{o.status}</span>
        <span className="mind-obj-goal">
          {objectiveLabel(o.id)} · {o.goal}
        </span>
        <span className="mind-obj-meta">
          P{o.priority} · {o.source} · {o.attempts} attempt{o.attempts === 1 ? "" : "s"} · {ago(o.updated)}
        </span>
      </div>
      {o.milestones && o.milestones.total > 0 && (
        <p className={o.milestones.stalled_days ? "self-warn" : "self-dim"}>
          plan {o.milestones.proven}/{o.milestones.total}
          {o.milestones.last_at ? ` · last step ${ago(o.milestones.last_at)}` : ""}
          {o.milestones.stalled_days ? ` · STALLED ${o.milestones.stalled_days} d` : ""}
        </p>
      )}
      {o.next_action && <p className="self-dim">next: {o.next_action}</p>}
      <div className="mind-actions">
        {(o.status === "OPEN" || o.status === "ACTIVE" || o.status === "BLOCKED") && (
          <button type="button" className="hud-link" onClick={() => setPending({ id: o.id, status: "DROPPED" })}>
            DROP
          </button>
        )}
        {(o.status === "DONE" || o.status === "BLOCKED" || o.status === "DROPPED") && (
          <button type="button" className="hud-link" onClick={() => setPending({ id: o.id, status: "OPEN" })}>
            REOPEN
          </button>
        )}
      </div>
      {pending?.id === o.id && (
        <div className="brain-inline mind-note">
          <input
            autoFocus
            value={note}
            placeholder={`why ${pending.status === "OPEN" ? "reopen" : "drop"}? (journaled)`}
            onChange={(e) => setNote(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter") decide();
              if (e.key === "Escape") {
                e.stopPropagation();
                setPending(null);
              }
            }}
          />
          <button type="button" className="hud-btn" disabled={!note.trim()} onClick={decide}>
            {pending.status === "OPEN" ? "REOPEN" : "DROP"}
          </button>
          <button type="button" className="hud-link" onClick={() => setPending(null)}>
            CANCEL
          </button>
        </div>
      )}
    </li>
  );

  let body: React.ReactNode;
  if (tab === "briefing") {
    body =
      data.briefing == null ? (
        <div className="brain-empty">Composing from the journal…</div>
      ) : (
        <pre className="mind-briefing">{data.briefing}</pre>
      );
  } else if (tab === "objectives") {
    body =
      data.objectives == null ? (
        <div className="brain-empty">Reading objectives…</div>
      ) : (
        <>
          <div className="brain-inline mind-add">
            <input
              value={goal}
              placeholder="ask SYRAX to learn or do something…"
              onChange={(e) => setGoal(e.target.value)}
              onKeyDown={(e) => e.key === "Enter" && addObjective()}
            />
            <select value={priority} onChange={(e) => setPriority(Number(e.target.value))} aria-label="priority">
              {[1, 2, 3, 4, 5, 6, 7, 8, 9].map((p) => (
                <option key={p} value={p}>
                  P{p}
                </option>
              ))}
            </select>
            <select value={checkKind} onChange={(e) => setCheckKind(e.target.value)} aria-label="done when">
              {CHECKS.map((c) => (
                <option key={c.kind} value={c.kind}>
                  done when: {c.label}
                </option>
              ))}
            </select>
            {check.field && (
              <input
                value={checkArg}
                placeholder={check.field}
                aria-label={check.field}
                onChange={(e) => setCheckArg(e.target.value)}
                onKeyDown={(e) => e.key === "Enter" && addObjective()}
              />
            )}
            <button type="button" className="hud-btn" disabled={!ready} onClick={addObjective}>
              ADD
            </button>
          </div>
          <ul className="brain-list mind-list">
            {live.length === 0 && <li className="brain-empty">No open objectives. SYRAX is caught up.</li>}
            {sorted(live).map(objectiveRow)}
            {closed.length > 0 && (
              <li>
                <button type="button" className="hud-link mind-toggle" onClick={() => setShowClosed((v) => !v)}>
                  {showClosed ? "▾" : "▸"} {closed.length} closed (done / dropped)
                </button>
              </li>
            )}
            {showClosed && sorted(closed).map(objectiveRow)}
          </ul>
        </>
      );
  } else if (tab === "proposals") {
    body =
      data.proposals == null ? (
        <div className="brain-empty">Reading proposals…</div>
      ) : data.proposals.length === 0 ? (
        <div className="brain-empty">No proposals yet. They come from SYRAX&rsquo;s research and the radar.</div>
      ) : (
        <ul className="brain-list mind-list">
          {data.proposals.map((p, i) => (
            <li key={`${p.ts}-${i}`} className="mind-card">
              <div className="mind-obj-main">
                <span className="mind-badge">{(p.kind ?? "proposal").toUpperCase()}</span>
                <span className="mind-obj-meta">{ago(p.ts)}</span>
              </div>
              {p.limitation && <p className="self-dim">limitation: {p.limitation}</p>}
              <p>{p.proposal}</p>
              {p.sources && p.sources.length > 0 && (
                <p className="mind-sources">
                  {p.sources.slice(0, 4).map((s) => (
                    <a key={s} href={s} target="_blank" rel="noreferrer">
                      {s.replace(/^https?:\/\//, "").slice(0, 48)}
                    </a>
                  ))}
                </p>
              )}
            </li>
          ))}
        </ul>
      );
  } else if (tab === "memory") {
    // EDIT rewrites one fact in place (memory_correct: the old text stays in the journal); EXPORT writes the whole
    // memory to backend/config/exports and the path comes back as a notice (memory_exported).
    const correct = (f: MemoryFact) => {
      const next = window.prompt("Correct this memory (the old text stays in the journal):", f.text);
      const text = (next ?? "").trim();
      if (text && text !== f.text) send({ type: "memory_correct", id: f.id, text });
    };
    body =
      data.memories == null ? (
        <div className="brain-empty">Reading memory…</div>
      ) : (
        <>
          <div className="mind-obj-main">
            <span className="mind-obj-meta">{data.memories.length} remembered</span>
            <button type="button" className="hud-link" onClick={() => send({ type: "memory_export" })}>
              EXPORT
            </button>
          </div>
          {data.memories.length === 0 ? (
            <div className="brain-empty">Nothing remembered yet. Say &quot;remember that …&quot; and it appears here.</div>
          ) : (
            <ul className="brain-list mind-list">
              {data.memories.map((f) => (
                <li key={f.id} className="mind-card">
                  <div className="mind-obj-main">
                    <span className="mind-obj-goal">{f.text}</span>
                    <span className="mind-obj-meta">since {ago(f.created ?? null)}</span>
                    <button type="button" className="hud-link" onClick={() => correct(f)}>
                      EDIT
                    </button>
                    <button type="button" className="hud-link" onClick={() => send({ type: "memory_forget", id: f.id })}>
                      FORGET
                    </button>
                  </div>
                  <p className="mind-obj-meta">
                    {f.type ?? "fact"} · {typeof f.confidence === "number" ? f.confidence.toFixed(1) : "?"} ·{" "}
                    {f.basis ?? "basis unknown"}
                    {f.uses ? ` · used ${f.uses}×` : ""}
                  </p>
                </li>
              ))}
            </ul>
          )}
        </>
      );
  } else if (tab === "skills") {
    body =
      data.skills == null ? (
        <div className="brain-empty">Reading skills…</div>
      ) : data.skills.length === 0 ? (
        <div className="brain-empty">No skills yet. Add an objective and SYRAX will build one.</div>
      ) : (
        <ul className="brain-list mind-list">
          {data.skills.map((s) => (
            <li key={s.name} className={`mind-card skill-${s.status.toLowerCase()}`}>
              <div className="mind-obj-main">
                <span className="mind-badge">{s.status}</span>
                <span className="mind-obj-goal">
                  {s.name} v{s.version}
                </span>
                <span className="mind-obj-meta">
                  {s.code_version != null ? `code v${s.code_version}${s.content_hash ? ` ${s.content_hash.slice(0, 8)}` : ""} · ` : ""}
                  {s.tests_passed}✓ {s.tests_failed > 0 ? `${s.tests_failed}✗ ` : ""}· verified {ago(s.last_verified)}
                </span>
              </div>
              <p className="self-dim">{s.purpose}</p>
              {(s.status === "DISABLED" || (s.kept_versions?.length ?? 0) > 0) && (
                <div className="mind-actions">
                  {s.status === "DISABLED" && (
                    <button type="button" className="hud-link" title="Re-test and register this skill again" onClick={() => send({ type: "skill_enable", name: s.name })}>
                      ENABLE
                    </button>
                  )}
                  {(s.kept_versions?.length ?? 0) > 0 && (
                    <button
                      type="button"
                      className="hud-link"
                      title={`kept: code v${(s.kept_versions ?? []).join(", v")}`}
                      onClick={() => {
                        const back = (s.kept_versions ?? [])[(s.kept_versions ?? []).length - 1];
                        if (window.confirm(`Roll ${s.name} back to code v${back}? Its tests run again before it is registered; the current code is kept.`)) {
                          send({ type: "skill_rollback", name: s.name });
                        }
                      }}
                    >
                      ROLLBACK
                    </button>
                  )}
                </div>
              )}
              {s.real_use && (
                <p className={s.real_use.failures > 0 ? "self-warn" : "self-dim"}>
                  real use: {s.real_use.uses} call{s.real_use.uses === 1 ? "" : "s"}
                  {s.real_use.failures > 0 ? `, ${s.real_use.failures} failed` : ""}
                </p>
              )}
            </li>
          ))}
        </ul>
      );
  } else {
    const rows = Object.entries(data.scorecard ?? {}).sort((a, b) => b[1].tasks - a[1].tasks);
    body =
      data.scorecard == null ? (
        <div className="brain-empty">Scoring brains from the journal…</div>
      ) : rows.length === 0 ? (
        <div className="brain-empty">No brain has answered a task yet.</div>
      ) : (
        <div className="brain-list">
          <p className="self-dim">Each task is credited to the brain that answered most of its steps. Quality comes from graded quality runs.</p>
          {rows.map(([id, c]) => (
            <div key={id} className="mind-score">
              <span className="mind-score-name">{id.toUpperCase()}</span>
              <span className="mind-bar" title={`quality ${pct(c.quality)} over ${c.graded} graded`}>
                <span style={{ width: `${Math.round(c.quality * 100)}%` }} />
              </span>
              <span className="mind-obj-meta">
                quality {pct(c.quality)} ({c.graded} graded) · {c.tasks} tasks · success {pct(c.success_rate)} · {c.avg_steps ?? "—"} steps
              </span>
            </div>
          ))}
          {data.byKind && Object.keys(data.byKind).length > 0 && (
            <>
              <h4>BY KIND OF WORK (routing evidence)</h4>
              <p className="self-dim">A brain is tried first for a kind only when both it and the first brain have 5+ graded tasks of that kind and it is 15+ points better.</p>
              <table className="self-table">
                <tbody>
                  {Object.entries(data.byKind).map(([kind, brains]) => (
                    <tr key={kind}>
                      <td>{kind}</td>
                      <td>
                        {Object.entries(brains)
                          .sort((a, b) => b[1].quality - a[1].quality)
                          .map(([id, s]) => `${id} ${pct(s.quality)} (${s.graded})`)
                          .join(" · ")}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </>
          )}
        </div>
      );
  }

  return (
    <div className="brain-backdrop" onClick={onClose}>
      <div className="brain-panel self-panel mind-panel" onClick={(e) => e.stopPropagation()}>
        <div className="brain-head">
          <span>// MIND</span>
          <div className="console-tabs" role="tablist">
            {TABS.map(([id, label]) => (
              <button
                key={id}
                type="button"
                role="tab"
                aria-selected={tab === id}
                className="hud-link console-tab"
                onClick={() => onTab(id)}
              >
                {label}
              </button>
            ))}
          </div>
        </div>
        <div className="self-body mind-body">{body}</div>
        <div className="brain-foot">
          <button type="button" className="hud-btn" onClick={refresh}>
            REFRESH
          </button>
          <button type="button" className="hud-btn" onClick={onClose}>
            CLOSE
          </button>
        </div>
      </div>
    </div>
  );
}

/** An objective's number. Rows merged from the Windows journal keep ids shifted below zero (import_windows_journal:
 * id - 10,000,000); they read as W#333, not #-9999667 (live look, 2026-11-04). */
function objectiveLabel(id: number): string {
  return id < 0 && id > -10_000_000 ? `W#${id + 10_000_000}` : `#${id}`;
}

