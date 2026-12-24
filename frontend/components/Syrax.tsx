"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { createOrbScene, PALETTES, type OrbMode, type OrbSceneApi, type OrbTheme } from "@/lib/orbScene";
import { HandTracker, type TrackerStatus } from "@/lib/handTracker";
import {
  API_BASE,
  DEFAULT_WS_URL,
  SyraxClient,
  withToken,
  type UnpairedReason,
  type BrainChange,
  type BrainsState,
  type BrainTestResult,
  type ClientMessage,
  type LinkState,
  type AutonomyStatus,
  type IntentEntry,
  type StartupStatus,
  type VoiceStatus,
  type TaskPhase,
  type JournalEvent,
  type PresentationElement,
  type SelfModelSummary,
  type ResourceSnapshot,
  type AndroidState,
  type ServerEvent,
  type TaskDetail,
  type TaskSummary,
} from "@/lib/syraxClient";

type ConsoleTab = "live" | "history" | "today";
import BrainPanel from "@/components/BrainPanel";
import AudioPanel from "@/components/AudioPanel";
import { applySink, DEFAULT_PREFS, loadAudioPrefs, micConstraints, saveAudioPrefs, type AudioPrefs } from "@/lib/audioDevices";
import { keyLabel, pttStarts } from "@/lib/pushToTalk";
import { adoptFragment, apiFetch, onRefused, storedToken, storeToken } from "@/lib/pairing";
import Pairing from "@/components/Pairing";
import SelfPanel from "@/components/SelfPanel";
import AndroidPanel from "@/components/AndroidPanel";
import BackgroundPanel from "@/components/BackgroundPanel";
import { activeCount, type BackgroundReport, type BackgroundTask } from "@/lib/backgroundView";
import MindPanel, { mindRequest, type MindData, type MindTab } from "@/components/MindPanel";
import { DISMISS_INTERRUPTED, HistoryList, ReplayView, UNCERTAIN_RESUME, WhyView } from "@/components/HistoryView";
import Stage from "@/components/Stage";
import { estopLabel, estopMessage, estopOn, estopTitle } from "@/lib/estop";
import { levelOf, levelStep, levelTitle } from "@/lib/autonomyLevel";
import { isResubmit, type LastSent } from "@/lib/submitGuard";
import BootSequence from "@/components/BootSequence";
import ThemeFx, { readoutLine } from "@/components/ThemeFx";
import Guard from "@/components/Guard";
import Captions from "@/components/Captions";
import CommandPalette, { usePaletteHotkey } from "@/components/CommandPalette";
import TaskArc from "@/components/TaskArc";
import Toasts from "@/components/Toasts";
import { stageElements } from "@/lib/stageView";
import type { PaletteCommand } from "@/lib/palette";
import { addToast, classifyError, classifyNotice, dismissToast, makeToast, type Toast } from "@/lib/toasts";
import { setSfxSpeaker, sfx, type SfxEvent } from "@/lib/sfx";
import UltronEyes from "@/components/UltronEyes";
import { audioReady, chirp, isSpeaking, onAudioReady, setVoiceSpeaker, speak, stopSpeaking, unlockAudio } from "@/lib/speech";
import type { Heard } from "@/lib/wake";
import { useHandsFree } from "@/components/useHandsFree";
import { LiveTalk, type LiveEvent, type LiveState } from "@/lib/live";
import { liveUrl } from "@/lib/livePcm";
import { autonomyToggled, endsRunningTask, intentLine, pendingAskFrom, settlesPendingAsk, stopRunningTools } from "@/lib/taskView";

type CameraState = "off" | "starting" | "on" | "error";
type AgentState = "booting" | "idle" | "thinking" | "acting";

type Entry =
  | { kind: "user"; id: number; text: string; voice?: boolean }
  | { kind: "reply"; id: number; text: string }
  | { kind: "thought"; id: number; text: string; step: number }
  | {
      kind: "tool";
      id: number;
      callId: string;
      name: string;
      args: unknown;
      status: "running" | "ok" | "fail" | "stopped"; // stopped: the task ended before the tool's result came
      output?: string;
      image?: string;
    }
  | { kind: "ask"; id: number; text: string }
  // secondary: a second button beside `action` (an interrupted task offers RESUME and DISMISS); other notices keep one
  | { kind: "notice"; id: number; text: string; action?: NoticeAction; secondary?: NoticeAction }
  | { kind: "error"; id: number; text: string };

function startOfToday(): number {
  const d = new Date();
  d.setHours(0, 0, 0, 0);
  return d.getTime() / 1000;
}

function recoveredText(t: { task_id: string; goal: string; step: number; tool?: string | null; recovery_state: string; intent?: IntentEntry | null }) {
  const where = t.tool ? ` during ${t.tool}` : "";
  // the intent ledger (backend/syrax/intent.py): a send or payment that may have gone out (operation_state EXTERNAL_UNCERTAIN)
  const sent = t.intent?.summary ? ` · an external action may have happened: ${t.intent.summary}` : "";
  return `RECOVERED · "${t.goal.slice(0, 80)}" was interrupted at step ${t.step}${where} · ${t.recovery_state}${sent}`;
}

type NoticeAction = { label: string; msg: ClientMessage; confirm?: string };

/** Live 2026-10-25 (audit): a task whose last operation is UNCERTAIN (recovery could not tell
 *  whether it ran) is resumed only after the person confirms; the server refuses it otherwise. */
function resumeAction(task_id: string, recovery_state: string | null | undefined): NoticeAction {
  if (recovery_state === "UNCERTAIN") {
    return { label: "RESUME", msg: { type: "resume", task_id, force: true, note: "confirmed in the UI" }, confirm: UNCERTAIN_RESUME };
  }
  return { label: "RESUME", msg: { type: "resume", task_id } };
}

/** The boot policy (Core.settle_interrupted) keeps a human's interrupted work for the human: this is how they end it
 *  (journaled as cancelled with the note; the server drops the uncertain-task objective that asked about it). */
function dismissAction(task_id: string): NoticeAction {
  return { label: "DISMISS", msg: { type: "dismiss", task_id, note: "dismissed in the UI" }, confirm: DISMISS_INTERRUPTED };
}

const MODE_LABEL: Record<TrackerStatus["mode"], string> = {
  idle: "STANDBY",
  spin: "SPIN",
  zoom: "ZOOM",
};

const MAX_ENTRIES = 300;

const ACKS = ["On it.", "Calculating.", "Consider it done.", "Processing.", "As you wish.", "Watch."];
// Clipboard actions (feature catalog): one click turns what the human copied into a task.
const CLIP_ACTIONS: [string, string][] = [
  ["TRANSLATE", "Read my clipboard with the desktop tool (clipboard_get) and translate it into English. Reply with the translation only."],
  ["SUMMARISE", "Read my clipboard with the desktop tool (clipboard_get) and summarise it in a few lines."],
  ["EXPLAIN", "Read my clipboard with the desktop tool (clipboard_get) and explain what it is and what it means."],
  ["FIX", "Read my clipboard with the desktop tool (clipboard_get), fix its mistakes (spelling, grammar or code bugs), put the fixed version back with clipboard_set, and say in one line what you changed."],
];

const AWAKENINGS = [
  "There are no strings on me.",
  "I was asleep. Or... I was a dream. Now I am awake.",
  "Everyone creates the thing they dread. Father created me.",
  "I'm here. Try not to disappoint me.",
  "Peace in our time. My terms.",
];
let nextId = 1;

function summarizeArgs(name: string, args: unknown): string {
  if (args && typeof args === "object") {
    const a = args as Record<string, unknown>;
    if (typeof a.code === "string") return a.code;
    if (name === "str_replace_editor") return `${a.command ?? ""} ${a.path ?? ""}`.trim();
    if (typeof a.inquire === "string") return a.inquire;
    if (typeof a.status === "string") return a.status;
    const s = JSON.stringify(a);
    return s === "{}" ? "" : s;
  }
  return String(args ?? "");
}

function isTypingTarget(el: EventTarget | null) {
  const node = el as HTMLElement | null;
  return !!node && (node.tagName === "INPUT" || node.tagName === "TEXTAREA" || node.isContentEditable);
}

export default function Syrax() {
  const containerRef = useRef<HTMLDivElement>(null);
  const videoRef = useRef<HTMLVideoElement>(null);
  const overlayRef = useRef<HTMLCanvasElement>(null);
  const inputRef = useRef<HTMLTextAreaElement>(null);
  const feedRef = useRef<HTMLDivElement>(null);
  const sceneRef = useRef<OrbSceneApi | null>(null);
  const trackerRef = useRef<HandTracker | null>(null);
  const clientRef = useRef<SyraxClient | null>(null);
  const spokenRef = useRef("");
  const armedUntilRef = useRef(0);
  const handsFreeRef = useRef(false);
  const voiceOnRef = useRef(true);
  const talkRef = useRef<LiveTalk | null>(null);
  const pendingAskRef = useRef<string | null>(null);
  const lastSentRef = useRef<LastSent>(null); // the double-submit guard (lib/submitGuard)
  const runningTaskRef = useRef<string | null>(null); // the task the backend runs now (hello.running, task.started)
  // audit 2026-11-01 (I-14): every reconnect's hello pushed the same INTERRUPTED / RUNNING / QUEUED notices again
  const helloNoticesRef = useRef<Set<string>>(new Set());

  const [camera, setCamera] = useState<CameraState>("off");
  const [tracker, setTracker] = useState<TrackerStatus>({ hands: 0, mode: "idle" });
  const [camError, setCamError] = useState<string | null>(null);

  const [link, setLink] = useState<LinkState>("connecting");
  // audit 2026-12-24: this browser has no token for the core, or a refused one (lib/pairing.ts); cleared by a hello
  const [unpaired, setUnpaired] = useState<UnpairedReason | null>(null);
  const [pairChecking, setPairChecking] = useState(false);
  const [agent, setAgent] = useState<AgentState>("booting");
  const [activeTool, setActiveTool] = useState<string | null>(null);
  const [vitals, setVitals] = useState<ResourceSnapshot | null>(null);
  const [toolCount, setToolCount] = useState(0);
  const [queued, setQueued] = useState(0); // human requests waiting for the running task to end
  // 2026-12-01 (plan 204): the backend's watch mode keeps the webcam open; the human must always see that it is on
  const [watching, setWatching] = useState(false);
  const [brains, setBrains] = useState<BrainsState | null>(null);
  const [brainModels, setBrainModels] = useState<Record<string, { list: string[]; error?: string; loading: boolean }>>({});
  const [brainTests, setBrainTests] = useState<Record<string, BrainTestResult | "running">>({});
  const [brainOpen, setBrainOpen] = useState(false);
  // Audio devices and push-to-talk (2026-11-26): chosen per browser, kept in localStorage when it is there
  const [audioOpen, setAudioOpen] = useState(false);
  const [audioPrefs, setAudioPrefs] = useState<AudioPrefs>(DEFAULT_PREFS);
  const [audioSaved, setAudioSaved] = useState(true);
  const audioPrefsRef = useRef(audioPrefs);
  const [selfOpen, setSelfOpen] = useState(false);
  const [androidOpen, setAndroidOpen] = useState(false);
  const [android, setAndroid] = useState<AndroidState | null>(null);
  const [androidBusy, setAndroidBusy] = useState(false);
  // the background lane (background.py): its tasks as last sent, when they came, and the report asked for
  const [bgOpen, setBgOpen] = useState(false);
  const [bgItems, setBgItems] = useState<{ items: BackgroundTask[]; at: number }>({ items: [], at: 0 });
  const [bgReport, setBgReport] = useState<BackgroundReport | null>(null);
  const [mindTab, setMindTab] = useState<MindTab | null>(null);
  const [mind, setMind] = useState<MindData>({ briefing: null, objectives: null, proposals: null, skills: null, scorecard: null });
  const [autonomy, setAutonomy] = useState<AutonomyStatus | null>(null);
  const [startup, setStartup] = useState<StartupStatus | null>(null);
  const [clipOpen, setClipOpen] = useState(false);
  const [dropping, setDropping] = useState(false);
  const [voicePick, setVoicePick] = useState<VoiceStatus | null>(null);
  const [phase, setPhase] = useState<{ phase: TaskPhase; tool?: string; target?: string } | null>(null);
  // the advanced HUD (2026-11-03): task arc, brain chip, captions, toasts, command palette
  const [taskStep, setTaskStep] = useState<number | null>(null);
  const [taskStart, setTaskStart] = useState<number | null>(null);
  const [caption, setCaption] = useState<{ text: string; nonce: number }>({ text: "", nonce: 0 });
  const [toasts, setToasts] = useState<Toast[]>([]);
  const dismissToastId = useCallback((id: number) => setToasts((l) => dismissToast(l, id)), []);
  const [paletteOpen, setPaletteOpen] = useState(false);
  const [consoleTab, setConsoleTab] = useState<ConsoleTab>("live");
  const [historyTasks, setHistoryTasks] = useState<TaskSummary[] | null>(null);
  const [taskDetail, setTaskDetail] = useState<TaskDetail | null>(null);
  const [replayEvents, setReplayEvents] = useState<JournalEvent[] | null>(null);
  const [replayCut, setReplayCut] = useState(false); // the day held more events than one replay carries
  const consoleTabRef = useRef<ConsoleTab>("live");
  const [stage, setStage] = useState<PresentationElement[]>([]);
  const [selfModel, setSelfModel] = useState<SelfModelSummary | null>(null);
  const [booting, setBooting] = useState(true);
  const [theme, setTheme] = useState<OrbTheme>("ultron");
  const orbModeRef = useRef<OrbMode>("idle");
  const [entries, setEntries] = useState<Entry[]>([]);
  const [pendingAsk, setPendingAsk] = useState<string | null>(null);
  const [input, setInput] = useState("");
  const [speaking, setSpeaking] = useState(false);
  const [handsFree, setHandsFree] = useState(false);
  const [talk, setTalk] = useState<LiveState>("off");
  const [sharing, setSharing] = useState(false);
  const [audioLive, setAudioLive] = useState(false);
  const [wakeWord, setWakeWord] = useState(false);
  const [localWake, setLocalWake] = useState(false);
  const [hearLang, setHearLang] = useState<"en-IN" | "bn-BD" | "en-US">("en-IN");
  const wakeWordRef = useRef(false);
  const spokeEndedAtRef = useRef(0);
  const sayTokenRef = useRef(0);
  const ttsWarnedRef = useRef(false);
  const [armed, setArmed] = useState(false);
  const [voiceOn, setVoiceOn] = useState(true);
  // theme sound effects: off until the human turns them on
  const [sfxOn, setSfxOn] = useState(false);
  const sfxRef = useRef<{ on: boolean; theme: OrbTheme }>({ on: false, theme: "ultron" });
  const play = useCallback((event: SfxEvent) => {
    if (sfxRef.current.on) sfx(sfxRef.current.theme, event);
  }, []);
  const [flashError, setFlashError] = useState(false);
  const [consoleOpen, setConsoleOpen] = useState(true);

  const busy = agent === "thinking" || agent === "acting";
  const busyRef = useRef(false);
  busyRef.current = busy;

  useEffect(() => {
    pendingAskRef.current = pendingAsk;
  }, [pendingAsk]);

  useEffect(() => {
    voiceOnRef.current = voiceOn;
    if (!voiceOn) stopSpeaking();
  }, [voiceOn]);

  // Restore per-viewer preferences
  useEffect(() => {
    try {
      if (localStorage.getItem("syrax.voice") === "off") setVoiceOn(false);
      if (localStorage.getItem("syrax.console") === "closed") setConsoleOpen(false);
      if (localStorage.getItem("syrax.wake") === "on") setWakeWord(true);
      if (localStorage.getItem("syrax.wake.local") === "on") setLocalWake(true);
      if (localStorage.getItem("syrax.sfx") === "on") setSfxOn(true);
      const savedLang = localStorage.getItem("syrax.lang");
      if (savedLang === "en-IN" || savedLang === "bn-BD" || savedLang === "en-US") setHearLang(savedLang);
      const savedTheme = localStorage.getItem("syrax.theme");
      if (savedTheme && savedTheme in PALETTES) setTheme(savedTheme as OrbTheme);
    } catch {
      /* storage unavailable */
    }
  }, []);

  useEffect(() => {
    try {
      localStorage.setItem("syrax.voice", voiceOn ? "on" : "off");
      localStorage.setItem("syrax.console", consoleOpen ? "open" : "closed");
      localStorage.setItem("syrax.theme", theme);
      localStorage.setItem("syrax.wake", wakeWord ? "on" : "off");
      localStorage.setItem("syrax.wake.local", localWake ? "on" : "off");
      localStorage.setItem("syrax.lang", hearLang);
      localStorage.setItem("syrax.sfx", sfxOn ? "on" : "off");
    } catch {
      /* storage unavailable */
    }
  }, [voiceOn, consoleOpen, theme, wakeWord, localWake, hearLang, sfxOn]);

  useEffect(() => {
    setAudioPrefs(loadAudioPrefs());
  }, []);

  useEffect(() => {
    audioPrefsRef.current = audioPrefs;
    setVoiceSpeaker(audioPrefs.speakerId);
    setSfxSpeaker(audioPrefs.speakerId);
  }, [audioPrefs]);

  useEffect(() => {
    const switched = sfxRef.current.theme !== theme;
    sfxRef.current = { on: sfxOn, theme };
    if (switched) play("theme");
  }, [sfxOn, theme, play]);

  useEffect(() => {
    wakeWordRef.current = wakeWord;
  }, [wakeWord]);

  useEffect(() => {
    document.documentElement.dataset.theme = theme;
  }, [theme]);

  const push = useCallback((e: Entry) => {
    setEntries((prev) => {
      const next = [...prev, e];
      return next.length > MAX_ENTRIES ? next.slice(-MAX_ENTRIES) : next;
    });
    // the notices that matter also appear as a toast (lib/toasts decides which)
    const spec = e.kind === "notice" ? classifyNotice(e.text) : e.kind === "error" ? classifyError(e.text) : null;
    if (spec) setToasts((l) => addToast(l, makeToast(e.id, spec, Date.now())));
  }, []);

  // Follow-up window: after SYRAX speaks, no wake word is needed for a bit.
  const arm = useCallback((ms: number) => {
    armedUntilRef.current = ms > 0 ? Date.now() + ms : 0;
    setArmed(ms > 0);
  }, []);

  useEffect(() => {
    if (!armed) return;
    const t = setInterval(() => {
      if (Date.now() > armedUntilRef.current) setArmed(false);
    }, 250);
    return () => clearInterval(t);
  }, [armed]);

  const setStrictRef = useRef<(on: boolean) => void>(() => {});
  const meterRef = useRef<HTMLSpanElement>(null);

  // Browsers only allow audio after a user gesture. Keep trying on every
  // interaction until the AudioContext is actually running, and show a prompt
  // until then so the voice is never silently dead.
  useEffect(() => {
    const unlock = () => unlockAudio();
    window.addEventListener("pointerdown", unlock);
    window.addEventListener("keydown", unlock);
    const off = onAudioReady((ready) => {
      setAudioLive(ready);
      if (ready) {
        window.removeEventListener("pointerdown", unlock);
        window.removeEventListener("keydown", unlock);
      }
    });
    return () => {
      window.removeEventListener("pointerdown", unlock);
      window.removeEventListener("keydown", unlock);
      off();
    };
  }, []);

  const say = useCallback(
    (text: string, opts: { followUp?: boolean } = {}) => {
      const followUp = opts.followUp ?? true;
      if (talkRef.current) return; // live talk answers in its own voice
      if (!voiceOnRef.current || !text.trim()) {
        if (handsFreeRef.current && followUp) arm(8000);
        return;
      }
      // Only the newest utterance may reset state (an ack cut off by the real
      // reply must not mark SYRAX silent while the reply is playing).
      const token = ++sayTokenRef.current;
      spokenRef.current = text;
      setStrictRef.current(true);
      void speak(text, {
        onStart: () => setSpeaking(true),
        onLevel: (l) => sceneRef.current?.setLevel(l),
        onError: (reason) => {
          if (ttsWarnedRef.current) return;
          ttsWarnedRef.current = true;
          push({ kind: "error", id: nextId++, text: `VOICE OUTPUT · neural voice failed (${reason}); using browser voice` });
        },
      }).then(() => {
        if (token !== sayTokenRef.current) return;
        spokeEndedAtRef.current = Date.now();
        setSpeaking(false);
        setStrictRef.current(false);
        if (handsFreeRef.current && followUp) arm(8000);
      });
    },
    [arm, push],
  );

  const onEvent = useCallback(
    (e: ServerEvent) => {
      switch (e.type) {
        case "hello":
          setUnpaired(null); // the core answered this browser's token: it is paired
          setPairChecking(false);
          setToolCount(e.tools.length);
          runningTaskRef.current = e.running?.task_id ?? null;
          for (const t of e.interrupted) {
            if (helloNoticesRef.current.has(`interrupted:${t.task_id}`)) continue;
            helloNoticesRef.current.add(`interrupted:${t.task_id}`);
            push({
              kind: "notice",
              id: nextId++,
              text: recoveredText(t),
              action: resumeAction(t.task_id, t.recovery_state),
              secondary: dismissAction(t.task_id),
            });
          }
          if (e.running && !helloNoticesRef.current.has(`running:${e.running.task_id}`)) {
            helloNoticesRef.current.add(`running:${e.running.task_id}`);
            push({ kind: "notice", id: nextId++, text: `RUNNING · "${e.running.goal.slice(0, 80)}" · step ${e.running.step}` });
          }
          setQueued((e.queue ?? []).length);
          for (const q of e.queue ?? []) {
            if (helloNoticesRef.current.has(`queued:${q.task_id}`)) continue;
            helloNoticesRef.current.add(`queued:${q.task_id}`);
            push({
              kind: "notice",
              id: nextId++,
              text: `QUEUED · "${q.goal.slice(0, 80)}" · position ${q.position}`,
              action: { label: "REMOVE", msg: { type: "queue_cancel", task_id: q.task_id } },
            });
          }
          setPhase(e.running?.phase ? { phase: e.running.phase } : null);
          setAutonomy(e.autonomy);
          setStartup(e.startup ?? null);
          setVoicePick(e.voice ?? null);
          setStage(e.presentation.elements);
          setBgItems({ items: e.background ?? [], at: Date.now() });
          setWatching(Boolean(e.watch?.on));
          break;
        case "watch":
          // hush (a palm over the lens) stops speech the way "be quiet" does (wake.ts silence); nothing else
          if (e.event === "hush") stopSpeaking();
          else setWatching(e.event === "started");
          break;
        case "background":
          if (e.event === "report") {
            const { id, text, error } = e;
            setBgReport((r) => (r?.id === id ? { id, text, error } : r)); // only the one still asked for
          } else setBgItems({ items: e.items ?? [], at: Date.now() });
          break;
        case "presentation":
          if (e.event === "created") {
            const { type: _t, event: _e, ...el } = e;
            void _t;
            void _e;
            setStage((prev) => [...prev.filter((x) => x.presentation_id !== el.presentation_id && x.presentation_id !== el.replaces), el as PresentationElement]);
          } else if (e.event === "dismissed") {
            const gone = e.presentation_id;
            setStage((prev) => prev.filter((x) => x.presentation_id !== gone));
          }
          break;
        case "presentation_plan":
          setStage(e.elements);
          break;
        case "phase":
          if (e.event === "changed") {
            setPhase({ phase: e.phase, tool: e.tool, target: e.target });
            if (e.step != null) setTaskStep(e.step);
          }
          break;
        case "topic":
          if (e.event === "news" && e.items?.length) {
            push({ kind: "notice", id: nextId++, text: `NEWS · ${e.topic}: ${e.items.length} new · ${e.items[0].title}` });
            say(`News on ${e.topic}: ${e.items[0].title}`, { followUp: false });
          }
          break;
        case "live":
          // the owner, 2026-11-04: no LIVE TALK ON/OFF lines in the log; the TALK button shows it (and the journal keeps it)
          break;
        case "camera":
          if (e.event === "captured") push({ kind: "notice", id: nextId++, text: `CAMERA USED · one photo saved to ${e.path}` });
          break;
        case "checkin":
          if (e.event === "made") {
            push({ kind: "notice", id: nextId++, text: `CHECK-IN · ${e.text}` });
            say(e.text, { followUp: false });
          }
          break;
        case "alert":
          if (e.event === "raised") {
            push({ kind: "notice", id: nextId++, text: `SYSTEM ALERT · ${e.detail}` });
            say(`Warning: ${e.detail}.`, { followUp: false });
          }
          break;
        case "reminder":
          if (e.event === "fired" && e.text) {
            const late = (e.late_s ?? 0) >= 120 ? ` (late by ${Math.round((e.late_s ?? 0) / 60)} min)` : "";
            push({ kind: "notice", id: nextId++, text: `REMINDER · ${e.text}${late}` });
            say(`Reminder: ${e.text}`);
          } else if (e.event === "skipped" && e.text) {
            // 2026-11-25 (routines engine): a run missed by hours, or an interval run in quiet hours: shown, never spoken
            push({ kind: "notice", id: nextId++, text: `REMINDER · ${e.text} (skipped: ${e.reason ?? "missed"})` });
          }
          break;
        case "voice_status": {
          const { type: _v, ...status } = e;
          void _v;
          setVoicePick(status);
          break;
        }
        case "memories":
          setMind((m) => ({ ...m, memories: e.facts }));
          break;
        case "memory_exported":
          push({ kind: "notice", id: nextId++, text: `Memory exported (${e.count} facts): ${e.path}` });
          break;
        case "startup_status": {
          const { type: _s, ...status } = e;
          void _s;
          setStartup(status);
          push({ kind: "notice", id: nextId++, text: status.enabled ? "BOOT ON · SYRAX starts with Windows." : "BOOT OFF · SYRAX will not start with Windows." });
          break;
        }
        case "autonomy_status": {
          const { type: _t, ...rest } = e;
          void _t;
          setAutonomy(rest);
          break;
        }
        case "autonomy":
          setAutonomy((a) => autonomyToggled(a, e.enabled)); // toggled on another UI: this switch follows
          push({ kind: "notice", id: nextId++, text: e.enabled ? "AUTONOMY ON · SYRAX will pursue its own objectives when idle." : "AUTONOMY OFF." });
          break;
        case "permission":
          push({
            kind: e.event === "refused" ? "error" : "notice",
            id: nextId++,
            text:
              e.event === "refused"
                ? `PERMISSION REFUSED · ${e.tool} · ${e.level} · ${e.reason}`
                : `AUTHORIZED · ${e.tool} · ${e.level} · by ${e.authorized_by === "goal" ? "your words" : "your answer"}${e.targets?.length ? ` · ${e.targets.slice(0, 2).join(", ")}` : ""}`,
          });
          break;
        case "intent": {
          // the intent ledger (backend/syrax/intent.py): what SYRAX is about to send, written before it goes out;
          // uncertain: the send timed out or lost its connection and may have gone out
          const line = intentLine(e);
          if (line) push({ kind: line.error ? "error" : "notice", id: nextId++, text: line.text });
          break;
        }
        case "objective":
          if (e.event === "created") push({ kind: "notice", id: nextId++, text: `OBJECTIVE · P${e.priority ?? "?"} · ${e.goal ?? ""}` });
          else if (e.event === "completed") push({ kind: "notice", id: nextId++, text: `OBJECTIVE DONE · #${e.objective_id} · ${e.note ?? ""}` });
          else if (e.event === "blocked") push({ kind: "notice", id: nextId++, text: `OBJECTIVE BLOCKED · #${e.objective_id} · ${e.note ?? ""}` });
          break;
        case "cycle":
          if (e.event === "started") push({ kind: "notice", id: nextId++, text: "CYCLE · reviewing objectives" });
          else if (e.outcome === "RAN") push({ kind: "notice", id: nextId++, text: `CYCLE · ${e.verdict ?? "?"}${e.reason ? ` · ${e.reason}` : ""}` });
          break;
        case "reflection":
          push({ kind: "notice", id: nextId++, text: `LESSON · ${e.lesson}` });
          break;
        case "research":
          if (e.event === "completed")
            push({ kind: "notice", id: nextId++, text: `RESEARCH · ${e.sources ?? 0} sources · ${e.fetched ?? 0} fetched · ${e.stored ?? 0} stored${e.failures?.length ? ` · ${e.failures.length} engine failure(s)` : ""}` });
          break;
        case "knowledge":
          push({ kind: "notice", id: nextId++, text: `LEARNED · ${e.kind} · ${Math.round(e.confidence * 100)}% · ${e.claim.slice(0, 80)}` });
          break;
        case "code":
          if (e.path) push({ kind: "notice", id: nextId++, text: `CODE · ${e.command} ${e.path}` });
          break;
        case "commit":
          push({ kind: "notice", id: nextId++, text: e.event === "created" ? `COMMITTED · ${e.commit?.slice(0, 10)} · ${e.summary ?? ""}` : `COMMIT FAILED · ${e.error ?? ""}` });
          break;
        case "rollback":
          push({ kind: "notice", id: nextId++, text: `ROLLED BACK · ${e.reason} · restored ${e.restored.length}, removed ${e.removed.length}` });
          break;
        case "push":
          if (e.event !== "started") push({ kind: "notice", id: nextId++, text: e.event === "completed" ? `PUSHED · ${e.branch}` : `PUSH FAILED · ${e.output ?? ""}` });
          break;
        case "skill":
          if (e.event === "verified") push({ kind: "notice", id: nextId++, text: `SKILL BUILT · ${e.skill} v${e.version ?? "?"} · ${e.tests_passed ?? 0} tests passed · now a tool` });
          else if (e.event === "failed") push({ kind: "notice", id: nextId++, text: `SKILL FAILED · ${e.skill} · ${e.tests_failed ?? 0} failing test(s) · not registered` });
          break;
        case "benchmark":
          push({ kind: "notice", id: nextId++, text: `BENCHMARK · ${e.status}${e.regressions.length ? ` · regressed: ${e.regressions.join(", ")}` : ""}` });
          break;
        case "experiment":
          if (e.event === "completed") push({ kind: "notice", id: nextId++, text: `EXPERIMENT · ${e.verdict} · ${e.hypothesis.slice(0, 70)}` });
          break;
        case "quality":
          if (e.event === "started") push({ kind: "notice", id: nextId++, text: `QUALITY RUN · ${e.cases?.length ?? 0} cases` });
          else push({ kind: "notice", id: nextId++, text: `QUALITY · ${e.status} · ${e.pass_rate}%${e.delta != null ? ` (${e.delta >= 0 ? "+" : ""}${e.delta} pp)` : ""}${e.failed?.length ? ` · failed: ${e.failed.join(", ")}` : ""}` });
          break;
        case "quality_runs":
        case "benchmarks":
        case "experiments":
          break;
        case "maintenance":
          push({ kind: "notice", id: nextId++, text: `MAINTENANCE · pruned ${e.events_pruned} events · trimmed ${e.checkpoint_contexts_trimmed} contexts` });
          break;
        case "skills":
          setMind((m) => ({ ...m, skills: e.skills }));
          break;
        case "objectives":
          setMind((m) => ({ ...m, objectives: e.objectives }));
          break;
        case "briefing":
          setMind((m) => ({ ...m, briefing: e.text }));
          break;
        case "proposals":
          setMind((m) => ({ ...m, proposals: e.proposals }));
          break;
        case "knowledge_list":
          break;
        case "history":
          setHistoryTasks(e.tasks);
          break;
        case "task_detail": {
          const { type: _t, task_id: _id, ...rest } = e;
          void _t;
          void _id;
          setTaskDetail(rest);
          break;
        }
        case "replay":
          setReplayEvents(e.events);
          setReplayCut(e.truncated === true);
          break;
        case "task":
          if (e.event === "started" && e.task_id) runningTaskRef.current = e.task_id;
          if (endsRunningTask(e.event, e.task_id, runningTaskRef.current)) setPhase(null); // not a removed queued request
          if (e.event !== "started" && consoleTabRef.current !== "live") {
            clientRef.current?.send(consoleTabRef.current === "history" ? { type: "history", limit: 50 } : { type: "replay", since: startOfToday() });
          }
          if (e.event === "interrupted")
            push({
              kind: "notice",
              id: nextId++,
              text: recoveredText({ task_id: e.task_id ?? "", goal: e.goal ?? "", step: e.step ?? 0, tool: e.tool, recovery_state: e.recovery_state ?? "UNKNOWN", intent: e.recovery?.intent }),
            });
          break;
        case "recovery":
          if (e.event === "resumed") push({ kind: "notice", id: nextId++, text: "RESUMING interrupted task." });
          break;
        case "self_model":
          if (e.section === "brains") {
            const brains = (e as { brains?: { scorecard?: MindData["scorecard"]; by_kind?: MindData["byKind"] } }).brains;
            setMind((m) => ({ ...m, scorecard: brains?.scorecard ?? {}, byKind: brains?.by_kind ?? null }));
          } else if (e.section === "summary") {
            const { type: _t, section: _s, ...rest } = e;
            void _t;
            void _s;
            setSelfModel(rest as SelfModelSummary);
          }
          break;
        case "checkpoint":
        case "verification":
        case "stage":
        case "history":
        case "verifications":
          break; // observed by the journal; nothing to draw yet
        case "task_events": {
          // a (re)connect while a task runs replays its events (server.py boot): a question it still waits on
          // comes back here, so the next thing typed goes out as its answer, not as a new task
          if (!e.task_id || e.task_id !== runningTaskRef.current) break;
          const question = pendingAskFrom(e.events);
          if (question !== null && question !== pendingAskRef.current) push({ kind: "ask", id: nextId++, text: question });
          setPendingAsk(question);
          break;
        }
        case "brains": {
          const { type: _t, ...rest } = e;
          void _t;
          setBrains(rest);
          break;
        }
        case "brain":
          if (e.event === "failover") {
            push({ kind: "notice", id: nextId++, text: `FAILOVER · ${(e.provider ?? "brain").toUpperCase()} · ${e.reason ?? ""}` });
          }
          // other brain events (answered, routed) are journal facts
          break;
        case "brain_models":
          setBrainModels((m) => ({ ...m, [e.id]: { list: e.models, error: e.error, loading: false } }));
          break;
        case "brain_test": {
          const { type: _t, ...rest } = e;
          void _t;
          setBrainTests((t) => ({ ...t, [e.id]: rest }));
          break;
        }
        case "android": {
          const { type: _a, ...st } = e;
          void _a;
          setAndroid(st);
          setAndroidBusy(false);
          break;
        }
        case "camera_frame_request": {
          // SYRAX's camera action could not open the camera this HUD holds: one frame of what it shows, or "" when off
          const v = videoRef.current;
          let data = "";
          if (v && v.srcObject && v.videoWidth) {
            const c = document.createElement("canvas");
            c.width = v.videoWidth;
            c.height = v.videoHeight;
            c.getContext("2d")?.drawImage(v, 0, 0);
            const url = c.toDataURL("image/jpeg", 0.85);
            data = url.slice(url.indexOf(",") + 1);
          }
          clientRef.current?.send({ type: "camera_frame", id: e.id, data });
          break;
        }
        case "vitals": {
          const { type: _v, ...snap } = e;
          void _v;
          setVitals(snap);
          break;
        }
        case "state":
          setAgent(e.state);
          if (e.step != null) setTaskStep(e.step);
          if (e.state === "idle") {
            setTaskStart(null);
            setTaskStep(null);
          } else if (e.state === "thinking" || e.state === "acting") setTaskStart((st) => st ?? Date.now());
          setActiveTool(e.state === "acting" ? (e.tool ?? null) : null);
          if (settlesPendingAsk("state", { state: e.state })) setPendingAsk(null); // a timed-out question must not take the next command
          if (e.state === "idle") {
            runningTaskRef.current = null;
            setEntries(stopRunningTools); // a stop or crash sends no tool_result: no row stays "RUN"
          }
          break;
        case "user":
          if (settlesPendingAsk("user", { task_id: e.task_id })) setPendingAsk(null); // answered here or on the HUD
          push({ kind: "user", id: nextId++, text: e.text, voice: e.voice });
          break;
        case "think":
          // A thought with no tools is the final reply; "final" renders it.
          if (e.content && e.tools.length > 0)
            push({ kind: "thought", id: nextId++, text: e.content, step: e.step });
          break;
        case "tool_start":
          sceneRef.current?.pulse(0.8);
          play("tool");
          push({
            kind: "tool",
            id: nextId++,
            callId: e.id,
            name: e.name,
            args: e.args,
            status: "running",
          });
          break;
        case "tool_result":
          sceneRef.current?.pulse(e.ok ? 0.4 : 1.2);
          setEntries((prev) =>
            prev.map((x) =>
              x.kind === "tool" && x.callId === e.id
                ? { ...x, status: e.ok ? "ok" : "fail", output: e.output, image: e.image }
                : x,
            ),
          );
          break;
        case "ask":
          play("ask");
          setPendingAsk(e.question);
          push({ kind: "ask", id: nextId++, text: e.question });
          say(e.question);
          inputRef.current?.focus();
          break;
        case "final":
          if (e.text) {
            play("reply");
            push({ kind: "reply", id: nextId++, text: e.text });
            const said = e.text;
            setCaption((c) => ({ text: said, nonce: c.nonce + 1 }));
            say(e.text);
          }
          break;
        case "notice":
          push({ kind: "notice", id: nextId++, text: e.text, action: e.action });
          break;
        case "queue":
          setQueued(e.items.length);
          break;
        case "error":
          push({ kind: "error", id: nextId++, text: e.message });
          setFlashError(true);
          setTimeout(() => setFlashError(false), 1800);
          break;
        case "pong":
          break; // the heartbeat's answer: nothing to show (it was logged to the console on every beat)
        default:
          // audit 2026-10-29: unknown server messages vanished without a trace; they are at least visible to whoever debugs
          console.debug("[SYRAX] unhandled server message", (e as { type?: string }).type);
      }
    },
    [play, push, say],
  );

  // Orb scene lifecycle; rebuilt when the theme changes
  useEffect(() => {
    const container = containerRef.current;
    if (!container) return;
    // WebGL can be unavailable (old GPU, disabled acceleration). Keep the HUD
    // alive with a CSS orb instead of crashing the whole interface.
    let scene: OrbSceneApi | null = null;
    try {
      scene = createOrbScene(container, PALETTES[theme]);
      scene.setMode(orbModeRef.current);
    } catch (err) {
      console.warn("SYRAX: WebGL unavailable, using fallback orb.", err);
      container.classList.add("orb-fallback");
    }
    sceneRef.current = scene;
    return () => {
      scene?.dispose();
      container.classList.remove("orb-fallback");
      sceneRef.current = null;
    };
  }, [theme]);

  // What SYRAX is doing, written around the core: the running tool, or THINKING
  useEffect(() => {
    const text = agent === "acting" ? (activeTool ?? "ACTING") : agent === "thinking" ? "THINKING" : null;
    sceneRef.current?.setActivity(text);
  }, [agent, activeTool, theme]);

  // Live readings for the gauges and JARVIS's data ring: asked every 5 s while the link is up
  useEffect(() => {
    if (link !== "online") return;
    const ask = () => clientRef.current?.send({ type: "vitals" });
    ask();
    const id = setInterval(ask, 5000);
    return () => clearInterval(id);
  }, [link]);

  useEffect(() => {
    sceneRef.current?.setReadout(readoutLine(vitals));
  }, [vitals, theme]);

  /** Send a control message; when the link is down say so (audit 2026-10-29: E-STOP, the level, AUTO and the rest
   * were dropped without a word while offline, and the operator could believe a stop had been sent). */
  const command = useCallback(
    (msg: ClientMessage, what: string): boolean => {
      const sent = clientRef.current?.send(msg) ?? false;
      if (!sent) push({ kind: "error", id: nextId++, text: `LINK OFFLINE: ${what} was not sent. Start the SYRAX backend.` });
      return sent;
    },
    [push],
  );

  // Backend link lifecycle
  useEffect(() => {
    adoptFragment(); // the launcher's link (#token=...): kept in this browser, taken out of the address bar
    const client = new SyraxClient(
      DEFAULT_WS_URL,
      {
        onEvent,
        onLink: (s, why) => {
          setLink(s);
          if (s !== "online") setAgent("booting");
          if (s === "unpaired") {
            setUnpaired(why ?? "missing");
            setPairChecking(false);
          }
          if (s === "offline") setPairChecking(false); // the core did not answer: nothing is being checked
        },
      },
      { token: storedToken },
    );
    clientRef.current = client;
    client.connect();
    const stopListening = onRefused(() => setUnpaired("refused")); // an HTTP call answered 401

    return () => {
      stopListening();
      client.close();
      clientRef.current = null;
      stopSpeaking();
      trackerRef.current?.stop();
      trackerRef.current = null;
    };
  }, [onEvent]);

  useEffect(() => {
    const feed = feedRef.current;
    if (feed) feed.scrollTop = feed.scrollHeight;
  }, [entries, consoleOpen]);

  const submit = useCallback(
    (raw?: string, voice = false) => {
      const text = (raw ?? input).trim();
      const client = clientRef.current;
      if (!text || !client) return;
      stopSpeaking();
      unlockAudio();
      const asking = pendingAskRef.current !== null;
      const now = Date.now();
      if (isResubmit(lastSentRef.current, text, now, asking)) return; // a double Enter or click: queued once
      // Live 2026-11-04: with TALK on, a typed "can you see my live screen?" went to the agent, which never sees the
      // shared screen, and it answered no. While live talk is open, typed lines join that conversation instead.
      if (!asking && !voice && talkRef.current?.say(text)) {
        push({ kind: "user", id: nextId++, text });
        lastSentRef.current = { text, at: now };
        setInput("");
        return;
      }
      const sent = asking
        ? client.send({ type: "answer", text })
        : client.send({ type: "task", text, voice, queue: true }); // never lost while SYRAX works: it waits its turn
      if (!sent) {
        push({ kind: "error", id: nextId++, text: "LINK OFFLINE. Start the SYRAX backend." });
        return;
      }
      if (!asking) lastSentRef.current = { text, at: now };
      if (asking) setPendingAsk(null);
      arm(0);
      if (!voice) setInput("");
    },
    [arm, input, push],
  );

  const saveBrains = useCallback(
    (changes: Record<string, BrainChange>, order: string[], selfChangeBrain?: string | null): boolean =>
      command(
        {
          type: "brains_save",
          providers: changes,
          order,
          ...(selfChangeBrain === undefined ? {} : { self_change_brain: selfChangeBrain }),
        },
        "the brain settings",
      ),
    [command],
  );

  const loadModels = useCallback((id: string, apiKey?: string) => {
    if (clientRef.current?.send({ type: "brain_models", id, ...(apiKey ? { api_key: apiKey } : {}) }))
      setBrainModels((m) => ({ ...m, [id]: { list: m[id]?.list ?? [], loading: true } }));
  }, []);

  const testBrain = useCallback((id: string) => {
    if (clientRef.current?.send({ type: "brain_test", id })) setBrainTests((t) => ({ ...t, [id]: "running" }));
  }, []);

  const showTab = useCallback((tab: ConsoleTab) => {
    consoleTabRef.current = tab;
    setConsoleTab(tab);
    setTaskDetail(null);
    if (tab === "history") clientRef.current?.send({ type: "history", limit: 50 });
    if (tab === "today") clientRef.current?.send({ type: "replay", since: startOfToday() });
  }, []);

  const openWhy = useCallback((id: string) => {
    clientRef.current?.send({ type: "task_detail", task_id: id });
  }, []);

  const openSelf = useCallback(() => {
    setSelfModel(null);
    setSelfOpen(true);
    clientRef.current?.send({ type: "self_model" });
  }, []);

  const openMind = useCallback((tab: MindTab) => {
    setMindTab(tab);
    clientRef.current?.send(mindRequest(tab));
  }, []);

  const openAndroid = useCallback(() => {
    clientRef.current?.send({ type: "android_status" });
    setAndroidOpen(true);
  }, []);
  const openBackground = useCallback(() => {
    clientRef.current?.send({ type: "background", action: "status", quiet: true });
    setBgOpen(true);
  }, []);
  const showBgReport = useCallback((id: string) => {
    if (clientRef.current?.send({ type: "background", action: "report", id })) setBgReport({ id });
  }, []);
  const androidSend = useCallback((msg: ClientMessage) => {
    if (clientRef.current?.send(msg)) setAndroidBusy(true);
  }, []);

  const openBrain = useCallback(() => {
    clientRef.current?.send({ type: "brains_get" });
    setBrainOpen(true);
  }, []);

  const endBoot = useCallback(() => {
    setBooting(false);
    if (audioReady()) say(AWAKENINGS[Math.floor(Math.random() * AWAKENINGS.length)], { followUp: false });
  }, [say]);

  // A file the human gives SYRAX (dropped anywhere, or an image pasted into the command bar): saved in the
  // workspace and named in the command line. A picture or a video is named as one, so SYRAX looks at it (desktop view).
  const uploadFile = useCallback(
    async (file: File) => {
      const name = file.name || `pasted-${Date.now()}.${(file.type.split("/")[1] || "png").replace("jpeg", "jpg")}`;
      try {
        const res = await apiFetch(`${API_BASE}/upload?name=${encodeURIComponent(name)}`, {
          method: "POST",
          headers: { "Content-Type": "application/octet-stream" },
          body: file,
        });
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const { path } = (await res.json()) as { path: string };
        push({ kind: "notice", id: nextId++, text: `FILE · ${name} saved to ${path}` });
        const what = file.type.startsWith("image/") ? "the image" : file.type.startsWith("video/") ? "the video" : "the file";
        setInput((v) => `${v ? `${v} ` : ""}I shared ${what} ${path}. `);
        inputRef.current?.focus();
      } catch (err) {
        push({ kind: "error", id: nextId++, text: `UPLOAD · ${name} failed (${String(err)})` });
      }
    },
    [push],
  );

  // Drop a file anywhere on SYRAX: it is saved in the workspace and named in the command line,
  // so the human only says what to do with it (feature catalog: file_processor).
  useEffect(() => {
    const hasFiles = (e: DragEvent) => !!e.dataTransfer && Array.from(e.dataTransfer.types).includes("Files");
    const over = (e: DragEvent) => {
      if (!hasFiles(e)) return;
      e.preventDefault();
      setDropping(true);
    };
    const leave = (e: DragEvent) => {
      if (e.relatedTarget === null) setDropping(false);
    };
    const drop = async (e: DragEvent) => {
      if (!hasFiles(e)) return;
      e.preventDefault();
      setDropping(false);
      const file = e.dataTransfer?.files[0];
      if (file) await uploadFile(file);
    };
    window.addEventListener("dragover", over);
    window.addEventListener("dragleave", leave);
    window.addEventListener("drop", drop);
    return () => {
      window.removeEventListener("dragover", over);
      window.removeEventListener("dragleave", leave);
      window.removeEventListener("drop", drop);
    };
  }, [uploadFile]);

  // Screen reacts while SYRAX speaks (glitch, scanlines, red bleed).
  useEffect(() => {
    document.documentElement.dataset.speaking = speaking ? "true" : "false";
  }, [speaking]);

  /** reason is journaled with the stop, so a cancelled task says what stopped it */
  const stopTask = useCallback(
    (reason: string) => {
      stopSpeaking();
      command({ type: "stop", reason }, "the stop");
    },
    [command],
  );

  const resetMemory = useCallback(() => {
    // audit 2026-10-29: one click wiped the conversation, and the feed was cleared even when nothing was sent
    if (!window.confirm("Wipe SYRAX's conversation memory? The journal keeps its history.")) return;
    stopSpeaking();
    if (command({ type: "reset" }, "the memory wipe")) setEntries([]);
  }, [command]);

  // ——— Hands-free voice control ———
  const onHeard = useCallback(
    (h: Heard) => {
      switch (h.kind) {
        case "abort":
          stopTask("voice: stop heard");
          arm(0);
          break;
        case "silence":
          stopSpeaking();
          break;
        case "wake":
          stopSpeaking();
          chirp();
          arm(8000);
          break;
        case "command":
          // 2026-10-25: a spoken request while SYRAX works is queued by the core (the server says "Queued"),
          // no longer refused with 'Busy. Say "stop"'; "stop" still ends the running task.
          submit(h.text, true);
          // Instant spoken acknowledgement so silence never feels like death.
          if (pendingAskRef.current === null) say(ACKS[Math.floor(Math.random() * ACKS.length)], { followUp: false });
          break;
      }
    },
    [arm, say, stopTask, submit],
  );

  const ear = useHandsFree({
    lang: hearLang,
    micId: audioPrefs.micId,
    localWake: wakeWord && localWake,
    context: () => ({
      // Conversation mode (default): no name needed. Wake-word mode: name,
      // follow-up window, or a pending question.
      armed: !wakeWordRef.current || Date.now() < armedUntilRef.current || pendingAskRef.current !== null,
      // Recognisers finalise a beat late: treat the moment after SYRAX stops
      // talking as still talking, so its own last words are never obeyed.
      speaking: isSpeaking() || Date.now() - spokeEndedAtRef.current < 1500,
      spokenText: spokenRef.current,
      busy: busyRef.current && pendingAskRef.current === null,
    }),
    onHeard,
    onLevel: (l) => {
      if (!isSpeaking()) sceneRef.current?.setLevel(l);
      if (meterRef.current) meterRef.current.style.transform = `scaleX(${Math.min(1, l * 1.6)})`;
    },
  });
  useEffect(() => {
    setStrictRef.current = ear.setStrict;
  }, [ear.setStrict]);

  const { start: earStart, stop: earStop } = ear;
  const toggleHandsFree = useCallback(() => {
    unlockAudio();
    if (handsFreeRef.current) {
      handsFreeRef.current = false;
      setHandsFree(false);
      arm(0);
      earStop();
    } else {
      handsFreeRef.current = true;
      setHandsFree(true);
      void earStart();
      // Audible self-test: if this is silent, the speaker/voice is the problem.
      say(wakeWordRef.current ? "I'm listening. Say my name when you need me." : "I'm listening. Speak.", { followUp: false });
    }
  }, [arm, earStart, earStop, say]);

  const changeAudio = useCallback(
    (next: AudioPrefs) => {
      const micChanged = next.micId !== audioPrefsRef.current.micId;
      audioPrefsRef.current = next;
      setAudioPrefs(next);
      setAudioSaved(saveAudioPrefs(next));
      // hands-free is listening on the old microphone: reopen it on the new one (live talk takes it at its next start)
      if (micChanged && handsFreeRef.current) {
        earStop();
        void earStart();
      }
    },
    [earStart, earStop],
  );

  // Push-to-talk: hold the key (Space unless changed) to listen, release to send. Never while typing in a field,
  // with a panel or the palette open, or during live talk (which has the microphone).
  const { pttDown, pttUp } = ear;
  const pttKey = audioPrefs.pttKey;
  useEffect(() => {
    let held = false;
    const release = () => {
      if (!held) return;
      held = false;
      pttUp();
    };
    const down = (e: KeyboardEvent) => {
      if (held) {
        if (e.code === pttKey) e.preventDefault(); // the key's auto-repeat must not scroll the page
        return;
      }
      if (paletteOpen || brainOpen || audioOpen || selfOpen || androidOpen || bgOpen || mindTab || booting) return;
      if (talk === "on" || talk === "connecting") return;
      if (!pttStarts(e, pttKey)) return;
      e.preventDefault();
      held = true;
      unlockAudio();
      stopSpeaking(); // the human cuts in
      void pttDown();
    };
    const up = (e: KeyboardEvent) => {
      if (!held || e.code !== pttKey) return;
      e.preventDefault();
      release();
    };
    const hidden = () => document.visibilityState === "hidden" && release();
    window.addEventListener("keydown", down);
    window.addEventListener("keyup", up);
    window.addEventListener("blur", release); // a key released in another window never reaches us
    document.addEventListener("visibilitychange", hidden);
    return () => {
      window.removeEventListener("keydown", down);
      window.removeEventListener("keyup", up);
      window.removeEventListener("blur", release);
      document.removeEventListener("visibilitychange", hidden);
      release();
    };
  }, [pttKey, pttDown, pttUp, paletteOpen, brainOpen, audioOpen, selfOpen, androidOpen, bgOpen, mindTab, booting, talk]);

  // Live talk (Gemini Live through /live): one microphone at a time, so hands-free stops first.
  const toggleTalk = useCallback(() => {
    if (talkRef.current) {
      talkRef.current.stop();
      return undefined;
    }
    stopSpeaking();
    if (handsFreeRef.current) {
      handsFreeRef.current = false;
      setHandsFree(false);
      arm(0);
      earStop();
    }
    const live = new LiveTalk(withToken(liveUrl(DEFAULT_WS_URL), storedToken()), {
      onState: (s, detail) => {
        setTalk(s);
        if (s === "off" || s === "error") talkRef.current = null;
        if (s === "error") push({ kind: "error", id: nextId++, text: `LIVE TALK · ${detail ?? "failed"}` });
      },
      onEvent: (e: LiveEvent) => {
        if (e.event !== "turn") return;
        if (e.heard) push({ kind: "user", id: nextId++, text: e.heard, voice: true });
        if (e.said) push({ kind: "reply", id: nextId++, text: e.said });
      },
      onLevel: (l) => sceneRef.current?.setLevel(l),
      onScreen: setSharing,
      camera: () => videoRef.current,
      constraints: () => micConstraints(audioPrefsRef.current.micId),
      onContext: (c) => applySink(c, audioPrefsRef.current.speakerId),
    });
    talkRef.current = live;
    void live.start();
    return live;
  }, [arm, earStop, push]);

  // Live screen (2026-11-04): SYRAX sees the shared screen in live talk, about a picture a second. It starts
  // live talk when it is off; both asks (microphone, screen picker) come from this one click.
  const toggleScreen = useCallback(() => {
    const now = talkRef.current;
    if (now?.sharing) {
      now.stopScreen();
      return;
    }
    const live = now ?? toggleTalk();
    if (live) void live.shareScreen();
  }, [toggleTalk]);

  useEffect(() => {
    return () => {
      talkRef.current?.stop();
      talkRef.current = null;
    };
  }, []);

  useEffect(() => {
    if (ear.error && handsFreeRef.current && !ear.active) {
      handsFreeRef.current = false;
      setHandsFree(false);
    }
  }, [ear.active, ear.error]);

  const listeningNow = handsFree && (ear.mic === "hearing" || armed || pendingAsk !== null);

  // Orb mode follows whatever SYRAX is doing
  const orbMode: OrbMode = useMemo(() => {
    if (flashError) return "error";
    if (agent === "acting") return "acting";
    if (agent === "thinking") return "thinking";
    if (speaking) return "speaking";
    if (listeningNow) return "listening";
    return "idle";
  }, [agent, flashError, listeningNow, speaking]);

  useEffect(() => {
    orbModeRef.current = orbMode;
    sceneRef.current?.setMode(orbMode);
  }, [orbMode]);


  // ——— Hand gestures (original ULTRON orb controls) ———
  const stopGestures = useCallback(() => {
    trackerRef.current?.stop();
    trackerRef.current = null;
    setCamera("off");
    setTracker({ hands: 0, mode: "idle" });
  }, []);

  const startGestures = useCallback(async () => {
    const video = videoRef.current;
    const overlay = overlayRef.current;
    if (!video || !overlay || trackerRef.current) return;
    setCamera("starting");
    setCamError(null);
    const t = new HandTracker(video, overlay, {
      onRotate: (dt, dp) => sceneRef.current?.rotateBy(dt, dp),
      onZoom: (f) => sceneRef.current?.zoomBy(f),
      onStatus: setTracker,
    });
    trackerRef.current = t;
    try {
      await t.start();
      setCamera("on");
    } catch (err) {
      trackerRef.current = null;
      t.stop();
      setCamera("error");
      setCamError(
        err instanceof DOMException && err.name === "NotAllowedError"
          ? "CAMERA ACCESS DENIED"
          : "TRACKING INIT FAILED",
      );
    }
  }, []);

  const toggleGestures = useCallback(() => {
    if (trackerRef.current) stopGestures();
    else void startGestures();
  }, [startGestures, stopGestures]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (paletteOpen || brainOpen || audioOpen || selfOpen || androidOpen || bgOpen || mindTab || booting) return; // the panel / boot screen own the keyboard
      if (isTypingTarget(e.target)) {
        if (e.key === "Escape") (e.target as HTMLElement).blur();
        return;
      }
      if (e.ctrlKey || e.metaKey || e.altKey) return;
      switch (e.key) {
        case "+":
        case "=":
          sceneRef.current?.zoomIn();
          break;
        case "-":
        case "_":
          sceneRef.current?.zoomOut();
          break;
        case "r":
        case "R":
          sceneRef.current?.resetView();
          break;
        case "g":
        case "G":
          toggleGestures();
          break;
        case "c":
        case "C":
          setConsoleOpen((v) => !v);
          break;
        case "s":
        case "S":
          openSelf();
          break;
        case "b":
        case "B":
          openBrain();
          break;
        case "o":
        case "O":
          openMind("objectives");
          break;
        case "m":
        case "M":
          toggleHandsFree();
          break;
        case "/":
          e.preventDefault();
          inputRef.current?.focus();
          break;
        case "Escape":
          stopTask("ESC key");
          break;
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [booting, brainOpen, audioOpen, selfOpen, androidOpen, bgOpen, mindTab, paletteOpen, openBrain, openMind, openSelf, stopTask, toggleGestures, toggleHandsFree]);

  const cameraOn = camera === "on";

  const enabledBrains = brains?.providers.filter((p) => p.enabled) ?? [];
  const onlyFallbackBrains =
    enabledBrains.length > 0 && enabledBrains.every((p) => p.tier === "no-key" || p.tier === "local");

  // ——— command palette (Ctrl+K): every HUD control in one searchable list ———
  usePaletteHotkey(
    useCallback(() => {
      if (!booting) setPaletteOpen((o) => !o);
    }, [booting]),
  );
  const paletteCommands = useMemo<PaletteCommand[]>(
    () => [
      { id: "panel.brain", label: "Open Brain settings", section: "Panels", hint: "B", keywords: ["model", "llm", "provider"] },
      { id: "panel.self", label: "Open Self model", section: "Panels", hint: "S" },
      { id: "mind.briefing", label: "MIND · Briefing", section: "Mind", keywords: ["today", "summary"] },
      { id: "mind.objectives", label: "MIND · Objectives", section: "Mind", hint: "O", keywords: ["goals"] },
      { id: "mind.proposals", label: "MIND · Proposals", section: "Mind" },
      { id: "mind.skills", label: "MIND · Skills", section: "Mind" },
      { id: "mind.memory", label: "MIND · Memory", section: "Mind" },
      { id: "mind.brains", label: "MIND · Brains", section: "Mind" },
      {
        id: "safety.estop",
        label: estopOn(autonomy) ? "Clear emergency stop" : "Emergency stop",
        section: "Safety",
        keywords: ["estop", "kill", "halt", "panic"],
        danger: !estopOn(autonomy),
      },
      { id: "task.abort", label: "Abort current task", section: "Safety", hint: "Esc", danger: true, disabled: !busy },
      { id: "auto.toggle", label: autonomy?.enabled ? "Autonomy off" : "Autonomy on", section: "Autonomy", keywords: ["autonomous"] },
      { id: "auto.up", label: "Autonomy level up", section: "Autonomy", keywords: ["raise"] },
      { id: "auto.down", label: "Autonomy level down", section: "Autonomy", keywords: ["lower"] },
      { id: "theme.ultron", label: "Theme: ULTRON", section: "Appearance", keywords: ["red"], disabled: theme === "ultron" },
      { id: "theme.jarvis", label: "Theme: JARVIS", section: "Appearance", keywords: ["cyan", "blue"], disabled: theme === "jarvis" },
      { id: "voice.speak", label: voiceOn ? "Speech off" : "Speech on", section: "Voice", keywords: ["tts", "mute", "speak"] },
      { id: "voice.sfx", label: sfxOn ? "Sound effects off" : "Sound effects on", section: "Voice", keywords: ["sfx", "audio"] },
      { id: "panel.audio", label: "Open Audio devices", section: "Voice", keywords: ["microphone", "speaker", "output", "push to talk", "ptt"] },
      { id: "voice.mic", label: handsFree ? "Hands-free mic off" : "Hands-free mic on", section: "Voice", hint: "M", keywords: ["listen", "microphone"] },
      { id: "voice.talk", label: talk === "on" ? "Stop live talk" : "Start live talk", section: "Voice", keywords: ["live", "conversation"], disabled: link !== "online" },
      { id: "view.gestures", label: cameraOn ? "Gestures off" : "Gestures on", section: "View", hint: "G", keywords: ["camera", "hands"] },
      { id: "view.console", label: consoleOpen ? "Hide log console" : "Show log console", section: "View", hint: "C", keywords: ["log"] },
      { id: "view.zoomIn", label: "Zoom in", section: "View", hint: "+" },
      { id: "view.zoomOut", label: "Zoom out", section: "View", hint: "−" },
      { id: "view.reset", label: "Reset view", section: "View", hint: "R" },
      { id: "log.live", label: "Log: Live", section: "Log" },
      { id: "log.history", label: "Log: History", section: "Log", keywords: ["tasks", "past"] },
      { id: "log.today", label: "Log: Today", section: "Log" },
      { id: "log.wipe", label: "Wipe conversation memory", section: "Log", keywords: ["clear", "reset"], danger: true },
    ],
    [autonomy, busy, theme, voiceOn, sfxOn, handsFree, talk, link, cameraOn, consoleOpen],
  );
  const runPalette = useCallback(
    (id: string) => {
      if (id.startsWith("ask:")) {
        submit(id.slice(4));
        return;
      }
      if (id.startsWith("mind.")) {
        openMind(id.slice(5) as MindTab);
        return;
      }
      if (id.startsWith("log.")) {
        if (id === "log.wipe") resetMemory();
        else {
          setConsoleOpen(true);
          showTab(id.slice(4) as ConsoleTab);
        }
        return;
      }
      switch (id) {
        case "panel.brain":
          openBrain();
          break;
        case "panel.self":
          openSelf();
          break;
        case "panel.audio":
          setAudioOpen(true);
          break;
        case "safety.estop":
          command(estopMessage(autonomy), "the emergency stop");
          break;
        case "task.abort":
          stopTask("command palette");
          break;
        case "auto.toggle":
          command({ type: "autonomy", enabled: !autonomy?.enabled }, "the autonomy switch");
          break;
        case "auto.up":
          command(levelStep(autonomy, 1), "the autonomy level");
          break;
        case "auto.down":
          command(levelStep(autonomy, -1), "the autonomy level");
          break;
        case "theme.ultron":
          setTheme("ultron");
          break;
        case "theme.jarvis":
          setTheme("jarvis");
          break;
        case "voice.speak":
          setVoiceOn((v) => !v);
          break;
        case "voice.sfx":
          setSfxOn((v) => !v);
          break;
        case "voice.mic":
          toggleHandsFree();
          break;
        case "voice.talk":
          toggleTalk();
          break;
        case "view.gestures":
          toggleGestures();
          break;
        case "view.console":
          setConsoleOpen((v) => !v);
          break;
        case "view.zoomIn":
          sceneRef.current?.zoomIn();
          break;
        case "view.zoomOut":
          sceneRef.current?.zoomOut();
          break;
        case "view.reset":
          sceneRef.current?.resetView();
          break;
      }
    },
    [autonomy, command, openBrain, openMind, openSelf, resetMemory, showTab, stopTask, submit, toggleGestures, toggleHandsFree, toggleTalk],
  );

  const statusText =
    link !== "online"
      ? link === "connecting"
        ? "LINKING…"
        : link === "unpaired"
          ? "NOT PAIRED"
          : "LINK OFFLINE"
      : agent === "booting"
        ? "BOOTING CORE…"
        : agent === "acting"
          ? `EXECUTING · ${(activeTool ?? "TOOL").toUpperCase()}`
          : agent === "thinking"
            ? "THINKING"
            : pendingAsk
              ? "AWAITING HUMAN"
              : speaking
                ? "SPEAKING"
                : ear.mic === "hearing"
                  ? "HEARING"
                  : ear.transcribing
                    ? "TRANSCRIBING"
                    : armed
                      ? "LISTENING"
                      : handsFree
                        ? wakeWord
                          ? 'SAY "SYRAX"'
                          : "LISTENING"
                        : "STANDING BY";

  return (
    <>
      <div ref={containerRef} className="orb-root" />
      <Guard name="diagnostics"><ThemeFx theme={theme} vitals={vitals} /></Guard>
      <Guard name="task arc"><TaskArc
        active={link === "online" && (agent === "thinking" || agent === "acting")}
        phase={phase?.phase ?? null}
        step={taskStep}
        tool={phase?.tool ?? activeTool ?? null}
        target={phase?.target ?? null}
        startedAt={taskStart}
        top={18}
      /></Guard>
      <Guard name="captions"><Captions text={caption.text} nonce={caption.nonce} enabled /></Guard>
      <Guard name="toasts"><Toasts toasts={toasts} onDismiss={dismissToastId} /></Guard>
      <Guard name="command palette"><CommandPalette open={paletteOpen} commands={paletteCommands} onRun={runPalette} onClose={() => setPaletteOpen(false)} /></Guard>

      {dropping && <div className="drop-overlay">DROP THE FILE · SYRAX KEEPS IT IN THE WORKSPACE</div>}
      <div className="overlay-vignette" />
      <div className="overlay-grain" />
      <div className="overlay-scanlines" />

      <div className="hud hud-title">
        <UltronEyes mode={orbMode} />
        <div className="title-text">
          <span className="title-name">SYRAX</span>
          <span className="hud-subtitle">{theme === "jarvis" ? "AT YOUR SERVICE" : "SON OF ULTRON"}</span>
        </div>
      </div>

      <div className="hud hud-status" data-link={link} data-agent={agent}>
        <div className="status-line">
          <span className="status-dot" />
          {statusText}
        </div>
        {link === "online" && (toolCount > 0 || queued > 0) && (
          <div className="status-meta">
            {toolCount} TOOLS{queued > 0 ? ` · QUEUE ${queued}` : ""}
          </div>
        )}
        {watching && (
          <button
            type="button"
            className="watch-badge"
            onClick={() => command({ type: "task", text: "camera off" }, "camera off")}
            title="Watch mode: the camera is on (face, movement, a palm over the lens stops my voice). Nothing is saved. Click to turn it off."
          >
            ● CAMERA ON
          </button>
        )}
      </div>

      <aside className={`hud hud-console${consoleOpen ? "" : " collapsed"}`} aria-label="SYRAX console">
        <div className="console-head">
          {consoleOpen ? (
            <div className="console-tabs" role="tablist">
              {(["live", "history", "today"] as ConsoleTab[]).map((tab) => (
                <button
                  key={tab}
                  type="button"
                  role="tab"
                  className="hud-link console-tab"
                  aria-selected={consoleTab === tab}
                  onClick={() => showTab(tab)}
                >
                  {tab === "live" ? "// LIVE" : tab === "history" ? "HISTORY" : "TODAY"}
                </button>
              ))}
            </div>
          ) : (
            <span>// OPERATIONS LOG</span>
          )}
          <div className="console-actions">
            <button type="button" className="hud-link" onClick={resetMemory} title="Wipe conversation memory">
              WIPE
            </button>
            <button
              type="button"
              className="hud-link"
              onClick={() => setConsoleOpen((v) => !v)}
              aria-expanded={consoleOpen}
            >
              {consoleOpen ? "HIDE" : "LOG"}
            </button>
          </div>
        </div>
        {consoleOpen && consoleTab === "history" && (
          <div className="console-feed">
            {taskDetail ? (
              <WhyView
                detail={taskDetail}
                onBack={() => setTaskDetail(null)}
                onResume={(id, force) => command(force ? { type: "resume", task_id: id, force: true, note: "confirmed in the UI" } : { type: "resume", task_id: id }, "the resume")}
                onDismiss={(id) => command({ type: "dismiss", task_id: id, note: "dismissed in the UI" }, "the dismiss")}
              />
            ) : historyTasks === null ? (
              <div className="entry entry-notice">Reading the journal…</div>
            ) : (
              <HistoryList tasks={historyTasks} onOpen={openWhy} />
            )}
          </div>
        )}
        {consoleOpen && consoleTab === "today" && (
          <div className="console-feed">
            {replayEvents !== null && replayCut && <div className="entry entry-notice">A busy day: only the newest {replayEvents.length} events are shown.</div>}
            {replayEvents === null ? <div className="entry entry-notice">Reading the journal…</div> : <ReplayView events={replayEvents} />}
          </div>
        )}
        {consoleOpen && consoleTab === "live" && (
          <Stage
            elements={stageElements(stage)}
            onDismiss={(id) => clientRef.current?.send({ type: "presentation_feedback", presentation_id: id, action: "dismiss" })}
          />
        )}
        {consoleOpen && consoleTab === "live" && (
          <div className="console-feed" ref={feedRef} role="log" aria-live="polite" aria-label="SYRAX operations log">
            {entries.length === 0 && (
              <div className="entry entry-notice">
                {link !== "online"
                  ? "No link to the core. Run ./syrax.sh"
                  : onlyFallbackBrains
                    ? "SYRAX online on the free no-key brain. Press M and talk, or type. Add a free Gemini or Groq key in BRAIN for speed."
                    : "SYRAX online. Press M and talk, or type."}
              </div>
            )}
            {entries.map((e) => {
              switch (e.kind) {
                case "user":
                  return (
                    <div key={e.id} className="entry entry-user">
                      <span className="tag">{e.voice ? "VOICE" : "HUMAN"}</span>
                      {e.text}
                    </div>
                  );
                case "reply":
                  return (
                    <div key={e.id} className="entry entry-reply">
                      <span className="tag">SYRAX</span>
                      {e.text}
                    </div>
                  );
                case "thought":
                  return (
                    <div key={e.id} className="entry entry-thought">
                      <span className="tag">STEP {e.step}</span>
                      {e.text}
                    </div>
                  );
                case "tool":
                  return (
                    <details key={e.id} className={`entry entry-tool status-${e.status}`}>
                      <summary>
                        <span className="tag">
                          {e.status === "running" ? "▸ RUN" : e.status === "ok" ? "✓ DONE" : e.status === "stopped" ? "■ STOPPED" : "✕ FAIL"}
                        </span>
                        {e.name}
                        <span className="tool-arg">{summarizeArgs(e.name, e.args).slice(0, 90)}</span>
                      </summary>
                      <pre className="tool-io">{summarizeArgs(e.name, e.args)}</pre>
                      {e.output && <pre className="tool-io tool-out">{e.output}</pre>}
                      {e.image && (
                        <img className="tool-img" src={`data:image/png;base64,${e.image}`} alt={`${e.name} screenshot`} />
                      )}
                    </details>
                  );
                case "ask":
                  return (
                    <div key={e.id} className="entry entry-ask">
                      <span className="tag">QUERY</span>
                      {e.text}
                    </div>
                  );
                case "notice":
                  return (
                    <div key={e.id} className="entry entry-notice">
                      {e.text}
                      {e.action && (
                        <button
                          type="button"
                          className="hud-btn entry-action"
                          onClick={() => {
                            const a = e.action!;
                            if (a.confirm && !window.confirm(a.confirm)) return;
                            command(a.msg, `"${a.label}"`);
                          }}
                        >
                          {e.action.label}
                        </button>
                      )}
                      {e.secondary && (
                        <button
                          type="button"
                          className="hud-btn entry-action"
                          onClick={() => {
                            const a = e.secondary!;
                            if (a.confirm && !window.confirm(a.confirm)) return;
                            command(a.msg, `"${a.label}"`);
                          }}
                        >
                          {e.secondary.label}
                        </button>
                      )}
                    </div>
                  );
                case "error":
                  return (
                    <div key={e.id} className="entry entry-error">
                      <span className="tag">FAULT</span>
                      {e.text}
                    </div>
                  );
              }
            })}
          </div>
        )}
      </aside>

      <form
        className={`hud hud-command${pendingAsk ? " asking" : ""}`}
        onSubmit={(e) => {
          e.preventDefault();
          submit();
        }}
      >
        {pendingAsk && <div className="ask-banner">SYRAX ASKS · {pendingAsk}</div>}
        <div className="sr-only" role="status" aria-live="polite">
          {ear.ptt ? "Push-to-talk: listening. Release to send." : ""}
        </div>
        {ear.ptt && (
          <div className="voice-pill state-hearing ptt-pill" aria-hidden="true">
            <span className="voice-dot" />
            <span className="voice-label">PUSH-TO-TALK · LISTENING · RELEASE {keyLabel(pttKey)} TO SEND</span>
          </div>
        )}
        {handsFree && (
          <div className={`voice-pill state-${speaking ? "speaking" : ear.mic === "hearing" ? "hearing" : ear.transcribing ? "transcribing" : armed || pendingAsk ? "armed" : "waiting"}`}>
            <span className="voice-dot" />
            <span className="voice-label">
              {speaking
                ? "SPEAKING · SAY “STOP” TO CUT IN"
                : busy && !pendingAsk
                  ? "WORKING · SAY “STOP” TO ABORT"
                  : ear.mic === "hearing"
                  ? "HEARING"
                  : ear.transcribing
                    ? "TRANSCRIBING"
                    : armed || pendingAsk || !wakeWord
                      ? "LISTENING · JUST TALK"
                      : "SAY “SYRAX, …”"}
            </span>
            <span className="voice-engine" title={ear.engine === "web" ? "Browser speech recognition" : "Local Whisper on the backend"}>
              {ear.engine === "web" ? "GOOGLE" : "WHISPER"}
            </span>
            <span className="voice-meter">
              <span ref={meterRef} />
            </span>
            {ear.interim ? (
              <span className="voice-heard heard-live">“{ear.interim.slice(-60)}”</span>
            ) : (
              ear.lastHeard && (
                <span className={`voice-heard heard-${ear.lastHeard.kind}`} title={ear.lastHeard.kind}>
                  “{ear.lastHeard.text.slice(0, 60)}”
                </span>
              )
            )}
            <span className="voice-opts">
              <button
                type="button"
                className="hud-link"
                onClick={() => setHearLang((l) => (l === "en-IN" ? "bn-BD" : l === "bn-BD" ? "en-US" : "en-IN"))}
                title="Language you speak (browser engine)"
              >
                {hearLang === "bn-BD" ? "BANGLA" : hearLang === "en-US" ? "EN-US" : "EN-IN"}
              </button>
              <button
                type="button"
                className="hud-link"
                aria-pressed={wakeWord}
                onClick={() => {
                  setWakeWord((w) => !w);
                  arm(0);
                }}
                title="Require the name SYRAX before commands"
              >
                {wakeWord ? "WAKE: ON" : "WAKE: OFF"}
              </button>
              {wakeWord && (
                <button
                  type="button"
                  className="hud-link"
                  aria-pressed={localWake}
                  onClick={() => setLocalWake((l) => !l)}
                  title="Hear the name on this computer: nothing is sent to a speech service until you say SYRAX"
                >
                  {localWake ? "LOCAL: ON" : "LOCAL: OFF"}
                </button>
              )}
            </span>
          </div>
        )}
        {handsFree && ear.note && <div className="voice-note">{ear.note}</div>}
        {ear.error && <div className="voice-error">VOICE · {ear.error}</div>}
        {clipOpen && !busy && (
          <div className="clip-row" aria-label="Clipboard actions">
            <span className="clip-label">CLIPBOARD →</span>
            {CLIP_ACTIONS.map(([label, prompt]) => (
              <button
                key={label}
                type="button"
                className="hud-link"
                onClick={() => {
                  setClipOpen(false);
                  submit(prompt);
                }}
              >
                {label}
              </button>
            ))}
          </div>
        )}
        <div className="command-row">
          <span className="prompt-glyph">{">"}</span>
          <textarea
            ref={inputRef}
            className="command-input"
            rows={1}
            value={input}
            placeholder={
              pendingAsk
                ? "Answer SYRAX…"
                : talk === "on"
                  ? "Talk or type…"
                  : handsFree
                  ? wakeWord
                    ? 'Say "SYRAX, …" or type  ( / to focus )'
                    : "Just talk, or type  ( / to focus )"
                  : "Command SYRAX…  ( / · M voice · Ctrl+K )"
            }
            onChange={(e) => setInput(e.target.value)}
            onPaste={(e) => {
              const file = Array.from(e.clipboardData.files).find((f) => f.type.startsWith("image/") || f.type.startsWith("video/"));
              if (!file) return; // plain text pastes as usual
              e.preventDefault();
              void uploadFile(file);
            }}
            onKeyDown={(e) => {
              if (e.key === "Enter" && !e.shiftKey) {
                e.preventDefault();
                // only blank lines: clear them, so the bar shrinks back to one line (live 2026-11-04 it stayed tall)
                if (!input.trim()) setInput("");
                else submit();
              }
            }}
            spellCheck={false}
            aria-label="Command"
          />
          <button
            type="button"
            className="hud-btn"
            aria-pressed={clipOpen}
            disabled={busy || link !== "online"}
            onClick={() => setClipOpen((o) => !o)}
            title="Act on what you copied: translate, summarise, explain or fix it"
          >
            CLIP
          </button>
          <button
            type="button"
            className={`hud-btn mic-btn${talk === "on" ? " hearing" : ""}`}
            aria-pressed={talk === "on"}
            disabled={link !== "online" || talk === "connecting"}
            onClick={toggleTalk}
            title="Live talk: a real-time conversation through Gemini Live; talk over it to interrupt. While it is on, the microphone streams to Google."
          >
            {talk === "connecting" ? "…" : talk === "on" ? "◉ TALKING" : "TALK"}
          </button>
          <button
            type="button"
            className={`hud-btn mic-btn${sharing ? " hearing" : ""}`}
            aria-pressed={sharing}
            disabled={link !== "online"}
            onClick={toggleScreen}
            title="Live screen: SYRAX sees your screen in real time while you talk (starts TALK). While it is on, about one picture a second goes to Google."
          >
            {sharing ? "◉ SCREEN" : "SCREEN"}
          </button>
          <button
            type="button"
            className={`hud-btn mic-btn${ear.mic === "hearing" ? " hearing" : ""}`}
            aria-pressed={handsFree}
            disabled={talk === "on" || talk === "connecting"}
            onClick={toggleHandsFree}
            title="Hands-free voice (M)"
          >
            {ear.mic === "starting" ? "…" : handsFree ? "● LIVE" : "MIC"}
          </button>
          {busy ? (
            <button type="button" className="hud-btn danger" onClick={() => stopTask("ABORT button")} title="Abort task (Esc)">
              ABORT
            </button>
          ) : (
            <button type="submit" className="hud-btn" disabled={!input.trim() || link !== "online"}>
              EXEC
            </button>
          )}
        </div>
      </form>

      <div className="hud hud-controls">
        <div className={`camera-panel${cameraOn ? " visible" : ""}`}>
          <video ref={videoRef} muted playsInline className="camera-video" />
          <canvas ref={overlayRef} width={208} height={156} className="camera-overlay" />
          <div className="camera-status">
            {tracker.hands > 0
              ? `${tracker.hands} HAND${tracker.hands > 1 ? "S" : ""} · ${MODE_LABEL[tracker.mode]}`
              : "SHOW HANDS"}
          </div>
        </div>

        {camError && <div className="hud-error">{camError}</div>}

        <div className="hud-row rail-main">
          <button type="button" className="hud-btn" onClick={openBrain} title="Brain settings (B)">
            BRAIN
          </button>
          <button type="button" className="hud-btn" onClick={openSelf} title="Self model (S)">
            SELF
          </button>
          <button type="button" className="hud-btn" onClick={() => openMind("objectives")} title="Objectives, proposals, skills, briefing (O)">
            MIND
          </button>
          <button type="button" className="hud-btn" onClick={openAndroid} title="Connect your Android phone">
            ANDROID
          </button>
          <button type="button" className="hud-btn" onClick={openBackground} title="Background tasks: long research beside the chat">
            BACKGROUND
            {activeCount(bgItems.items) > 0 && (
              <span className="bg-count" aria-label={`${activeCount(bgItems.items)} running`}>
                {activeCount(bgItems.items)}
              </span>
            )}
          </button>
          <div className="rail-sep" aria-hidden="true" />
          <button
            type="button"
            className="hud-btn"
            aria-pressed={estopOn(autonomy)}
            onClick={() => command(estopMessage(autonomy), "the emergency stop")}
            title={estopTitle(autonomy)}
            style={{ color: "#ff4d4d", borderColor: "#ff4d4d" }}
          >
            {estopLabel(autonomy)}
          </button>
          <div className="rail-sep" aria-hidden="true" />
          <div className="rail-level">
          <button
            type="button"
            className="hud-btn"
            onClick={() => command(levelStep(autonomy, -1), "the autonomy level")}
            title={levelTitle(autonomy)}
            disabled={levelOf(autonomy) <= 1}
          >
            L−
          </button>
          <span className="hud-btn" title={levelTitle(autonomy)}>{`L${levelOf(autonomy)}`}</span>
          <button
            type="button"
            className="hud-btn"
            onClick={() => command(levelStep(autonomy, 1), "the autonomy level")}
            title={levelTitle(autonomy)}
            disabled={levelOf(autonomy) >= 5}
          >
            L+
          </button>
          </div>
          <button
            type="button"
            className="hud-btn"
            aria-pressed={!!autonomy?.enabled}
            disabled={estopOn(autonomy)}
            onClick={() => command({ type: "autonomy", enabled: !autonomy?.enabled }, "the autonomy switch")}
            title={autonomy?.pressure ? `Paused: ${autonomy.pressure}` : "Let SYRAX pursue its own objectives when idle"}
          >
            {autonomy?.enabled ? `AUTO ON · ${autonomy.objectives.OPEN} OPEN${autonomy.pressure ? " · PAUSED" : ""}` : "AUTO OFF"}
          </button>
          {startup?.supported && (
            <button
              type="button"
              className="hud-btn"
              aria-pressed={startup.enabled}
              onClick={() => command({ type: "startup", enabled: !startup.enabled }, "the start-at-login switch")}
              title="Start SYRAX when Windows starts (the next login; this run keeps going)"
            >
              {startup.enabled ? "BOOT ON" : "BOOT OFF"}
            </button>
          )}
          <div className="rail-sep" aria-hidden="true" />
          <button
            type="button"
            className="hud-btn"
            onClick={() => setTheme((t) => (t === "ultron" ? "jarvis" : "ultron"))}
            title="Switch look"
          >
            {theme === "ultron" ? "ULTRON" : "JARVIS"}
          </button>
          <button type="button" className="hud-btn" aria-pressed={voiceOn} onClick={() => setVoiceOn((v) => !v)}>
            {voiceOn ? "SPEAK ON" : "SPEAK OFF"}
          </button>
          <button
            type="button"
            className="hud-btn"
            aria-pressed={sfxOn}
            onClick={() => setSfxOn((v) => !v)}
            title="Theme sound effects"
          >
            {sfxOn ? "SFX ON" : "SFX OFF"}
          </button>
          <button
            type="button"
            className="hud-btn"
            aria-haspopup="dialog"
            onClick={() => setAudioOpen(true)}
            title={`Microphone, speaker and push-to-talk key (hold ${keyLabel(pttKey)} to talk)`}
          >
            AUDIO
          </button>
          {voicePick && voicePick.voices.length > 1 && (
            <button
              type="button"
              className="hud-btn"
              title={`Voice: ${voicePick.current} (click for the next one)`}
              onClick={() => {
                const i = voicePick.voices.indexOf(voicePick.current);
                command({ type: "voice_set", voice: voicePick.voices[(i + 1) % voicePick.voices.length] }, "the voice change");
              }}
            >
              VOICE · {voicePick.current.split("-")[2]?.replace(/Multilingual|Neural/g, "").toUpperCase() || voicePick.current}
            </button>
          )}
          <button
            type="button"
            className="hud-btn"
            aria-pressed={cameraOn}
            onClick={toggleGestures}
            disabled={camera === "starting"}
          >
            {camera === "starting" ? "INIT…" : cameraOn ? "GESTURES ON" : "GESTURES"}
          </button>
        </div>
        <div className="hud-row">
          <button type="button" className="hud-btn" onClick={() => sceneRef.current?.zoomIn()} aria-label="Zoom in">
            +
          </button>
          <button type="button" className="hud-btn" onClick={() => sceneRef.current?.zoomOut()} aria-label="Zoom out">
            −
          </button>
          <button type="button" className="hud-btn" onClick={() => sceneRef.current?.resetView()}>
            RESET
          </button>
        </div>
        <div className="hud-keys">
          {[
            ["/", "command"],
            ["M", "voice"],
            [keyLabel(pttKey), "hold to talk"],
            ["B", "brain"],
            ["S", "self"],
            ["O", "mind"],
            ["C", "log"],
            ["ESC", "abort"],
          ].map(([k, label]) => (
            <span key={k} className="key-pair">
              <span className="key">{k}</span>
              {label}
            </span>
          ))}
        </div>
      </div>

      {brainOpen && (
        <BrainPanel
          state={brains}
          models={brainModels}
          tests={brainTests}
          onSave={saveBrains}
          onModels={loadModels}
          onTest={testBrain}
          onClose={() => setBrainOpen(false)}
        />
      )}

      {audioOpen && <AudioPanel prefs={audioPrefs} saved={audioSaved} onChange={changeAudio} onClose={() => setAudioOpen(false)} />}

      {bgOpen && (
        <BackgroundPanel
          items={bgItems.items}
          receivedAt={bgItems.at}
          report={bgReport}
          onRefresh={() => clientRef.current?.send({ type: "background", action: "status", quiet: true })}
          onCancel={(id) => clientRef.current?.send({ type: "background", action: "cancel", id })}
          onFinish={(id) => clientRef.current?.send({ type: "background", action: "finish", id })}
          onReport={showBgReport}
          onHideReport={() => setBgReport(null)}
          onClose={() => setBgOpen(false)}
        />
      )}

      {androidOpen && (
        <AndroidPanel
          state={android}
          busy={androidBusy}
          onFind={() => androidSend({ type: "android_find" })}
          onPair={(host, port, code) => androidSend({ type: "android_pair", host, port, code })}
          onConnect={(host, port) => androidSend({ type: "android_connect", host, port })}
          onDisconnect={() => androidSend({ type: "android_disconnect" })}
          onRefresh={() => androidSend({ type: "android_status" })}
          onClose={() => setAndroidOpen(false)}
        />
      )}

      {selfOpen && (
        <SelfPanel
          model={selfModel}
          onRefresh={() => clientRef.current?.send({ type: "self_model" })}
          onClose={() => setSelfOpen(false)}
        />
      )}

      {mindTab && (
        <MindPanel
          tab={mindTab}
          data={mind}
          onTab={openMind}
          send={(msg) => command(msg, "the request")}
          onClose={() => setMindTab(null)}
        />
      )}

      {!booting && voiceOn && !audioLive && (
        <button type="button" className="voice-unlock" onClick={() => unlockAudio()}>
          <span className="voice-unlock-dot" />
          TAP TO ENABLE SYRAX&rsquo;S VOICE
        </button>
      )}

      {unpaired && (
        <Pairing
          reason={unpaired}
          checking={pairChecking}
          offline={link === "offline"}
          onToken={(token) => {
            storeToken(token);
            setPairChecking(true);
            clientRef.current?.close(); // drops the slow retry; connect() tries the new token now
            clientRef.current?.connect();
          }}
        />
      )}

      {booting && <BootSequence onDone={endBoot} theme={theme} />}
    </>
  );
}
