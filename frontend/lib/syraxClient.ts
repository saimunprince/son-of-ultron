import type { BackgroundTask } from "./backgroundView";

export type BrainTier = "no-key" | "local" | "free" | "paid";

export interface BrainProvider {
  id: string;
  label: string;
  tier: BrainTier;
  note: string;
  signup_url: string;
  key_required: boolean;
  has_key: boolean;
  key_hint: string;
  model: string;
  enabled: boolean;
  status: "ready" | "cooldown" | "no-key" | "off";
  reason: string;
  cooldown_s: number;
}

export interface BrainsState {
  order: string[];
  providers: BrainProvider[];
  active: string | null;
  /** Phase 2: the brain the owner wants on SYRAX's own code changes; null = the benchmark decides. */
  self_change_brain?: string | null;
}

export interface BrainTestResult {
  id: string;
  ok: boolean;
  tools?: boolean;
  model?: string;
  latency_ms?: number;
  reply?: string;
  error?: string;
}

export type BrainChange = { api_key?: string; model?: string; enabled?: boolean };

export type TaskStatus =
  | "PENDING"
  | "IN_PROGRESS"
  | "BLOCKED"
  | "SUCCESS"
  | "PARTIAL"
  | "FAILED"
  | "CANCELLED"
  | "INTERRUPTED"
  | "UNKNOWN";

export type RecoveryState = "RESUMABLE" | "UNCERTAIN" | "BLOCKED" | "COMPLETED" | "FAILED" | "UNKNOWN";

export interface TaskSummary {
  task_id: string;
  goal: string;
  kind: string;
  status: TaskStatus;
  stage: string | null;
  current_step: number;
  created: number;
  updated: number;
  result: string | null;
  error: string | null;
  last_checkpoint_id: number | null;
}

/** The intent ledger (backend/syrax/intent.py): one EXTERNAL_WRITE call, keyed before it runs. `args_hash` is the
 *  sha256 of the canonical JSON of its arguments (16 hex), `summary` the tool and its most telling argument. */
export interface IntentEntry {
  tool: string;
  args_hash: string;
  summary: string;
  step: number | null;
}

export interface InterruptedTask {
  task_id: string;
  goal: string;
  step: number;
  stage: string | null;
  tool: string | null;
  question: string | null;
  recovery_state: RecoveryState;
  /** verify_operation's state; EXTERNAL_UNCERTAIN: a send or payment may have gone out (`intent` says which) */
  operation_state: string | null;
  intent: IntentEntry | null;
  when: number | null;
}

/** F4 (backend/syrax/phases.py): what SYRAX is doing, read from what it does. */
export type TaskPhase = "understand" | "plan" | "act" | "observe" | "verify";
export const TASK_PHASES: TaskPhase[] = ["understand", "plan", "act", "observe", "verify"];

export interface RunningTask {
  task_id: string;
  goal: string;
  stage: string | null;
  step: number;
  status: TaskStatus | null;
  phase?: TaskPhase | null;
}

export interface JournalEvent {
  id: number;
  ts: number;
  task_id: string | null;
  type: string;
  seq: number;
  payload: Record<string, unknown>;
}

export interface VerificationGate {
  name: string;
  required: boolean;
  status: "PASS" | "FAIL" | "NOT_VERIFIED";
  exit_code: number | null;
  duration_ms: number;
  evidence: string;
}

export interface Verification {
  id: number;
  ts: number;
  task_id: string | null;
  git_head: string | null;
  status: "GREEN" | "BLOCKED";
  gates: VerificationGate[];
}

export interface SelfCapability {
  capability: string;
  status: "VERIFIED" | "FAILING" | "NOT_TESTED" | "MISSING";
  uses: number;
  confidence: number | null;
  /** permission level (permissions.py) */
  level?: string;
}

export interface SelfWeakness {
  kind: string;
  detail: string;
  evidence: string;
}

/** The compact ("summary") self-model. Every value is measured or null. */
export interface SelfModelSummary {
  generated: number;
  identity: { name: string; version: string | null; stage: string; principles: string[]; boot_id: string; process_uptime_s: number };
  tasks_by_status: Record<string, number>;
  success_rate: number | null;
  running_task: RunningTask | null;
  interrupted: { task_id: string; goal: string; step: number | null; recovery_state: string | null; operation_state: string | null }[];
  last_verification: { status: "GREEN" | "BLOCKED"; git_head: string | null; ts: number; gates: { name: string; status: string }[] } | null;
  capabilities: SelfCapability[];
  weaknesses: SelfWeakness[];
  known_limitations: number;
  knowledge_count: number;
  performance: {
    last_benchmark: { id: number; ts: number; status: BenchmarkRow["status"]; git_head: string | null; metrics: Record<string, number>; regressions: string[] } | null;
    benchmarks: number;
    last_quality: { id: number; ts: number; status: QualityRun["status"]; pass_rate: number; delta: number | null; brain: string | null; failed: string[] } | null;
    experiments: { count: number; recent: { id: number; verdict: ExperimentRow["verdict"]; metric: string; hypothesis: string }[] };
  };
  runtime: {
    cpu: { cores: number | null; load_1_5_15: number[] | null };
    memory_mb: { total_mb: number | null; available_mb: number | null };
    brains: { active: string | null; ready: string[]; cooldown: string[]; needs_key: string[] } | null;
    battery?: ResourceSnapshot["battery"];
    quiet_hours?: ResourceSnapshot["quiet_hours"];
    pressure?: string | null;
    disk_gb?: { total: number; free: number };
    /** measured: true, false, or null when it could not be measured */
    network?: { online: boolean | null; checked: number | null; how: string };
  };
  /** counted from the knowledge rows; no fact's text */
  memory?: {
    total: number;
    by_status: Record<string, number>;
    by_kind: Record<string, number>;
    by_type: Record<string, number>;
    never_used: number;
    unused: { days: number; count: number };
  };
  goals?: { counts: Record<string, number>; open: SelfGoal[]; blocked: SelfGoal[] };
  /** counted from the journal since local midnight; what is left of a quota is not known */
  brain_use?: {
    day: string;
    calls: number;
    turned_away: number;
    providers: {
      id: string;
      label: string;
      calls: number;
      models: Record<string, number>;
      prompt_tokens: number;
      completion_tokens: number;
      turned_away: Record<string, number>;
      last_limit: number | null;
      status: string | null;
      rests_s: number | null;
    }[];
    note: string;
  } | null;
}

export interface SelfGoal {
  id: number;
  goal: string;
  status: string;
  priority: number;
  attempts: number;
  check: string | null;
  /** what the journal says holds it; null when it gives no reason */
  blocked_by: string | null;
  updated: number;
}

export type ObjectiveStatus = "OPEN" | "ACTIVE" | "DONE" | "BLOCKED" | "DROPPED";

export interface Objective {
  id: number;
  key: string | null;
  goal: string;
  reason: string | null;
  priority: number;
  status: ObjectiveStatus;
  source: string;
  check_spec: Record<string, unknown>;
  evidence: Record<string, unknown>;
  progress: Record<string, unknown>;
  dependencies: number[];
  next_action: string | null;
  attempts: number;
  last_task_id: string | null;
  milestones?: { total: number; proven: number; reached: { step: number; at: number }[]; last_at: number | null; stalled_days: number | null };
  created: number;
  updated: number;
}

export interface CycleReport {
  started: number;
  outcome: "RAN" | "IDLE" | "SKIPPED" | "DISABLED" | "BUSY";
  reason: string | null;
  objective_id: number | null;
  task_id: string | null;
  task_status: TaskStatus | null;
  verdict: "DONE" | "RETRY" | "BLOCKED" | null;
  derived: number;
}

export interface ResourceSnapshot {
  ts: number;
  cpu: { cores: number; load_1_5_15: number[] | null; load_per_core: number | null };
  memory_mb: { total_mb: number | null; available_mb: number | null };
  disk: { free_gb: number; total_gb: number } | null;
  battery: { percent: number; status: string; discharging: boolean } | null;
  quiet_hours: { window: [number, number] | null; active: boolean };
  /** sysinfo.temperatures(): one reading per sensor, in degrees C */
  temperatures?: { sensor: string; c: number; crit: number | null }[];
}

/** The voice SYRAX speaks with (backend/syrax/voice.py VOICES), picked in the UI. */
export interface VoiceStatus {
  current: string;
  voices: string[];
}

/** One fact the human told SYRAX to remember (memory.py). */
export interface MemoryFact {
  id: string;
  text: string;
  created?: number;
  updated?: number | null;
  /** provenance (memory inspection): what kind of memory, how sure, and how the row came to be */
  type?: "fact" | "preference" | "rule" | "observation";
  confidence?: number | null;
  basis?: string | null;
  last_used?: number | null;
  uses?: number;
}

/** Start with Windows (backend/syrax/startup.py): the next login only, never this run. */
export interface StartupStatus {
  supported: boolean;
  enabled: boolean;
  how: string;
}

export interface AutonomyStatus {
  enabled: boolean;
  running_loop: boolean;
  interval_s: number;
  last_cycle: CycleReport | null;
  cycles: number;
  objectives: Record<ObjectiveStatus, number>;
  resources: ResourceSnapshot;
  pressure: string | null;
  last_maintenance: string | null;
  /** the operator's emergency stop (backend syrax/estop.py); null when it is off */
  estop?: EstopState | null;
  /** the controller's last state (autonomy.py _state): OBSERVING, SELECTING, WORKING, VERIFYING, WAITING, STOPPED, DISABLED */
  state?: { state?: string; at?: number; objective_id?: number; last_outcome?: string; reason?: string | null };
  autonomous_today?: number;
  daily_tasks?: number;
  /** the operator's autonomy level, 1 (observe and research) to 5 (continuous); backend permissions.LEVEL_NAMES */
  level?: number;
  /** the level the last 14 days of own work support (autonomy.suggest_level); a recommendation only */
  suggested_level?: { level: number; current: number; reasons: string[] };
}

export interface EstopState {
  at: number | null;
  note: string;
  by: string | null;
}

export interface CheckpointSummary {
  id: number;
  task_id: string;
  seq: number;
  ts: number;
  stage: string;
  completed_steps: { step?: number; tool?: string; ok?: boolean }[];
  current_operation: Record<string, unknown> | null;
  verified: Record<string, unknown>;
  remaining: string | null;
  assumptions: unknown[];
  env: Record<string, unknown>;
  next_action: string | null;
  evidence_state: string;
  context_messages: number;
}

export interface TaskDetail {
  task: TaskSummary & { operation: Record<string, unknown> | null; recovery: Record<string, unknown> | null };
  events: JournalEvent[];
  checkpoints: CheckpointSummary[];
  objective: Objective | null;
}

export interface Knowledge {
  id: number;
  claim: string;
  kind: "web" | "local" | "experiment" | "human" | "conclusion";
  source_url: string | null;
  source_title: string | null;
  excerpt: string | null;
  confidence: number;
  basis: string;
  sources: (number | string)[];
  tags: string[];
  question: string | null;
  task_id: string | null;
  created: number;
  last_used: number | null;
  uses: number;
}

/** A change SYRAX's research suggests to the human (journal: proposal.created). */
export interface Proposal {
  kind?: string;
  limitation?: string;
  proposal: string;
  sources?: string[];
  objective_id?: number;
  ts: number;
}

/** One brain's measured record (self_model section "brains"). */
export interface BrainScore {
  tasks: number;
  success_rate: number | null;
  avg_steps: number | null;
  graded: number;
  quality: number;
}

export interface SkillRow {
  name: string;
  version: number;
  purpose: string;
  path: string;
  status: "NOT_TESTED" | "VERIFIED" | "FAILED" | "DISABLED";
  tests_passed: number;
  tests_failed: number;
  evidence: Record<string, unknown>;
  dependencies: string[];
  known_limitations: string[];
  created_task_id: string | null;
  created: number;
  updated: number;
  last_verified: number | null;
  registered: boolean;
  /** calls since the current version was verified (Phase 3) */
  real_use?: { uses: number; failures: number; version: number };
  /** sha256 over the skill's .py files; code_version moves only when it does (version counts verifications) */
  content_hash?: string | null;
  code_version?: number;
  /** code versions kept on disk under .versions/ (oldest first); skill_rollback restores the newest */
  kept_versions?: number[];
}

export type PresentationKind = "status" | "card" | "code" | "terminal" | "table" | "list" | "image" | "notification" | "chart";

export interface PresentationElement {
  presentation_id: string;
  kind: PresentationKind;
  purpose: string;
  data: Record<string, unknown>;
  attention: "ambient" | "notice" | "focus";
  position: "stage" | "overlay";
  priority: number;
  ttl_s: number | null;
  replaces: string | null;
  dismiss_on: string[];
  slot: string | null;
  source: "engine" | "model";
  created: number;
  task_id: string | null;
}

export interface PresentationPlan {
  elements: PresentationElement[];
  minimal: boolean;
}

export interface BenchmarkRow {
  id: number;
  ts: number;
  git_head: string | null;
  metrics: Record<string, number>;
  status: "BASELINE" | "PASS" | "REGRESSION" | "NOT_VERIFIED";
  compared_to: number | null;
  deltas: Record<string, { now: number; before: number | null; pct: number | null; regression: boolean }>;
  task_id: string | null;
}

export interface ExperimentRow {
  id: number;
  ts: number;
  hypothesis: string;
  objective: string | null;
  baseline: Record<string, unknown>;
  candidate: Record<string, unknown>;
  metric: string;
  result: Record<string, unknown>;
  conclusion: string;
  verdict: "CANDIDATE_BETTER" | "BASELINE_BETTER" | "NO_DIFFERENCE" | "INCONCLUSIVE";
  next_action: string | null;
  task_id: string | null;
}

export interface QualityRun {
  id: number;
  ts: number;
  git_head: string | null;
  brain: string | null;
  results: { id: string; ok: boolean; task_id: string | null; status?: string; steps?: number; ms: number; checks: { check: string; ok: boolean; detail: string }[]; final?: string }[];
  pass_rate: number;
  status: "BASELINE" | "PASS" | "REGRESSION";
  compared_to: number | null;
  delta: number | null;
}

/** Fields the journal adds to every event it fanned out. */
export interface Journaled {
  task_id?: string;
  event_id?: number;
  ts?: number;
  unjournaled?: boolean;
}

export type ServerEvent =
  | {
      type: "hello";
      name: string;
      tools: string[];
      /** permission level per tool (permissions.py): READ_ONLY … DESTRUCTIVE */
      tool_levels?: Record<string, string>;
      interrupted: InterruptedTask[];
      running: RunningTask | null;
      /** human requests waiting for the running task to end (core.queued()), oldest first */
      queue?: QueuedTask[];
      recent: TaskSummary[];
      autonomy: AutonomyStatus;
      startup?: StartupStatus;
      voice?: VoiceStatus;
      presentation: PresentationPlan;
      /** the background lane's tasks (background.py status()), newest first */
      background?: BackgroundTask[];
      /** watch mode (watch.py status()): the webcam is open while `on` */
      watch?: { on: boolean; since?: number | null; max_s?: number };
    }
  | ({ type: "brains" } & BrainsState)
  /** the background lane: started/paused/done/cancelled/failed (with the task) and status (the list) */
  | { type: "background"; event: "started" | "paused" | "done" | "cancelled" | "failed" | "status"; task?: BackgroundTask; items: BackgroundTask[] }
  | { type: "background"; event: "report"; id: string; text?: string; error?: string }
  /** watch mode (watch.py, journaled watch.*): the camera opened or closed; hush = a palm over the lens, stop speaking */
  | { type: "watch"; event: "started" | "stopped" | "hush"; by?: string; reason?: string; max_s?: number }
  | { type: "brain"; event: "answered"; provider: string; label: string; model: string }
  | { type: "brain"; event: "failover"; provider: string; reason: string }
  // journal brain.routed (routing.py, the quota saver) reaches the UI as {type: "brain", event: "routed"}
  | { type: "brain"; event: "routed"; brain?: string; kind?: string; instead_of?: string; reason?: string }
  | { type: "brain_models"; id: string; models: string[]; error?: string }
  | ({ type: "brain_test" } & BrainTestResult)
  | { type: "state"; state: "booting" | "idle" | "thinking" | "acting"; step?: number; tool?: string }
  // a new request's echo (server.py task) has no task_id; an answer comes back with one (journal.py _WIRE "answer" -> "user")
  | { type: "user"; text: string; voice?: boolean; task_id?: string; session_id?: string }
  | ({ type: "think"; step: number; content: string; tools: { id: string; name: string; args: unknown }[] } & Journaled)
  | ({ type: "tool_start"; id: string; name: string; args: unknown; step?: number } & Journaled)
  | ({ type: "tool_result"; id: string; name: string; ok: boolean; output: string; truncated: boolean; image?: string; step?: number } & Journaled)
  | ({ type: "ask"; question: string } & Journaled)
  | ({ type: "final"; text: string } & Journaled)
  | ({
      type: "task";
      event: "queued" | "started" | "completed" | "failed" | "cancelled" | "blocked" | "interrupted" | "unknown";
      goal?: string;
      status?: TaskStatus;
      result?: string;
      error?: string;
      step?: number;
      stage?: string | null;
      tool?: string | null;
      question?: string | null;
      recovery_state?: RecoveryState;
      /** task.interrupted only (journal.py recover_interrupted): recovery's classification, with the intent ledger entry of a send in flight */
      recovery?: { state?: RecoveryState; operation_state?: string | null; intent?: IntentEntry | null };
    } & Journaled)
  | ({ type: "checkpoint"; checkpoint_id: number; seq: number; stage: string; completed_steps: number; evidence_state: string } & Journaled)
  | ({ type: "recovery"; event: "started" | "verified" | "resumed" | "completed"; count?: number; task_ids?: string[] } & Journaled)
  | ({ type: "verification"; verification_id: number; status: "GREEN" | "BLOCKED"; git_head: string | null } & Journaled)
  | ({ type: "stage"; stage: string } & Journaled)
  | { type: "history"; tasks: TaskSummary[] }
  | { type: "task_events"; task_id: string; events: JournalEvent[] }
  | { type: "verifications"; verifications: Verification[] }
  | ({ type: "task_detail"; task_id: string } & TaskDetail)
  | { type: "replay"; since: number; until: number | null; events: JournalEvent[]; truncated?: boolean }
  | ({ type: "code"; event: "changed"; path?: string; command?: string; files?: Record<string, string>; stat?: string; head?: string } & Journaled)
  | ({ type: "commit"; event: "created" | "failed"; commit?: string; files?: string[]; summary?: string; verification_id?: number; error?: string } & Journaled)
  | ({ type: "rollback"; event: "created"; reason: string; restored: string[]; removed: string[]; clean: boolean; snapshot: string } & Journaled)
  | ({ type: "push"; event: "started" | "completed" | "failed"; ok?: boolean; branch?: string; output?: string } & Journaled)
  | ({ type: "presentation"; event: "created" } & PresentationElement & Journaled)
  | ({ type: "presentation"; event: "dismissed"; presentation_id: string; reason: string; kind: PresentationKind } & Journaled)
  | ({ type: "presentation"; event: "feedback"; presentation_id: string; kind: PresentationKind; action: string; after_s: number } & Journaled)
  | ({ type: "presentation_plan" } & PresentationPlan)
  | { type: "quality_runs"; runs: QualityRun[] }
  | ({ type: "quality"; event: "started" | "completed"; cases?: string[]; quality_id?: number; status?: QualityRun["status"]; pass_rate?: number; delta?: number | null; failed?: string[]; brain?: string | null } & Journaled)
  | { type: "benchmarks"; benchmarks: BenchmarkRow[] }
  | { type: "experiments"; experiments: ExperimentRow[] }
  | ({ type: "benchmark"; event: "completed"; benchmark_id: number; status: BenchmarkRow["status"]; compared_to: number | null; regressions: string[] } & Journaled)
  | ({ type: "experiment"; event: "started" | "completed"; hypothesis: string; verdict?: ExperimentRow["verdict"]; metric: string; experiment_id?: number } & Journaled)
  | ({ type: "maintenance"; event: "completed"; tasks_examined: number; events_pruned: number; checkpoint_contexts_trimmed: number; retain_days: number } & Journaled)
  | { type: "skills"; skills: SkillRow[] }
  | ({ type: "skill"; event: "created" | "verified" | "failed" | "disabled" | "not_tested" | "rolled_back" | "enabled" | "prebuilt"; skill: string; version?: number; status?: string; tests_passed?: number; tests_failed?: number; purpose?: string; note?: string | null; content_hash?: string | null; code_version?: number; from_hash?: string | null; to_hash?: string | null } & Journaled)
  | { type: "knowledge_list"; query: string; knowledge: Knowledge[] }
  | ({ type: "research"; event: "started" | "completed"; question: string; sources?: number; fetched?: number; stored?: number; failures?: string[]; ms?: number } & Journaled)
  | ({ type: "knowledge"; event: "stored"; knowledge_id: number; kind: Knowledge["kind"]; confidence: number; claim: string; source_url: string | null; tags: string[] } & Journaled)
  | { type: "objectives"; objectives: Objective[] }
  | { type: "briefing"; text: string }
  | { type: "proposals"; proposals: Proposal[] }
  | ({ type: "autonomy_status" } & AutonomyStatus)
  | ({ type: "vitals" } & ResourceSnapshot)
  | ({ type: "android" } & AndroidState)
  | { type: "camera_frame_request"; id: string }
  | ({ type: "startup_status" } & StartupStatus)
  | ({ type: "voice_status" } & VoiceStatus)
  | { type: "memories"; facts: MemoryFact[] }
  | { type: "memory_exported"; path: string; count: number }
  | ({ type: "reminder"; event: "created" | "fired" | "skipped" | "cancelled"; id: string; text?: string; due_ts?: number; late_s?: number; reason?: string } & Journaled)
  | ({ type: "alert"; event: "raised"; kind: string; detail: string } & Journaled)
  | ({ type: "checkin"; event: "made"; text: string; items: string[] } & Journaled)
  | ({ type: "camera"; event: "captured"; path: string; bytes: number } & Journaled)
  | ({ type: "live"; event: "opened" | "closed"; model: string; session: string; seconds?: number; tasks?: number; reason?: string } & Journaled)
  | ({ type: "topic"; event: "watched" | "unwatched" | "news"; topic: string; items?: { title: string; url: string; source?: string; date?: string }[] } & Journaled)
  | ({ type: "phase"; event: "changed"; phase: TaskPhase; from: TaskPhase | null; step?: number; tool?: string; target?: string } & Journaled)
  | ({
      type: "permission";
      event: "authorized" | "refused";
      tool: string;
      level: string;
      task_kind: string;
      reason: string;
      targets: string[];
      authorized_by: "goal" | "human" | null;
      answer?: string;
      harm?: string[];
    } & Journaled)
  /** the intent ledger (agent.py _execute_guarded): recorded before an EXTERNAL_WRITE call runs, done after it,
   *  refused when the same call is asked again while the first was never seen to finish (first_step: where it was) */
  | ({ type: "intent"; event: "recorded" | "done" | "refused" | "uncertain"; tool: string; args_hash: string; summary?: string; ok?: boolean; step?: number; first_step?: number | null; why?: string | null } & Journaled)
  | ({ type: "autonomy"; event: "toggled"; enabled: boolean } & Journaled)
  | ({
      type: "objective";
      event: "created" | "updated" | "completed" | "blocked" | "dropped";
      objective_id: number;
      goal?: string;
      status?: ObjectiveStatus;
      priority?: number;
      source?: string;
      note?: string | null;
      attempts?: number;
    } & Journaled)
  | ({ type: "cycle"; event: "started" | "completed"; forced?: boolean; outcome?: CycleReport["outcome"]; reason?: string | null; verdict?: string | null } & Journaled)
  | ({ type: "reflection"; event: "created"; objective_id: number; verdict: string; lesson: string; attempt: number } & Journaled)
  | ({ type: "self_model"; section: "summary" } & SelfModelSummary)
  | { type: "self_model"; section: string; [key: string]: unknown }
  | { type: "notice"; text: string; action?: { label: string; msg: ClientMessage } }
  | { type: "queue"; items: QueuedTask[] }
  | { type: "error"; message: string }
  | { type: "pong" };

/** A human request journaled PENDING while another task ran; it starts when that task ends. */
export interface QueuedTask {
  task_id: string;
  goal: string;
  created: number;
  position: number;
}

/** How an objective is proven done: a machine check, never the task's own words. */
export type ObjectiveCheck = { kind: string } & Record<string, string>;

/** the ANDROID panel: phones adb sees, the last address, the last action's result */
export interface AndroidState {
  adb: boolean;
  devices: { serial: string; state: string; model: string; wifi: boolean }[];
  saved: string | null;
  message: string;
  result?: string;
  ok?: boolean;
}

export type ClientMessage =
  /** queue: a request made while a task runs waits for it instead of being refused */
  | { type: "task"; text: string; voice?: boolean; queue?: boolean }
  | { type: "queue" }
  | { type: "queue_cancel"; task_id: string; note?: string }
  | { type: "answer"; text: string }
  | { type: "stop"; reason?: string }
  | { type: "reset" }
  | { type: "ping" }
  | { type: "vitals" }
  | { type: "android_status" }
  /** the background lane (background.py run_command; "report" and quiet are the panel's, server.py) */
  | { type: "background"; action: "status"; quiet?: boolean }
  | { type: "background"; action: "cancel" | "finish" | "report"; id: string }
  /** one frame of the HUD's camera for SYRAX's camera action; "" when the HUD's camera is off */
  | { type: "camera_frame"; id: string; data: string }
  | { type: "android_find" }
  | { type: "android_disconnect" }
  | { type: "android_connect"; host: string; port: string }
  /** the code is the one the phone shows, typed by the human */
  | { type: "android_pair"; host: string; port: string; code: string }
  | { type: "history"; limit?: number }
  | { type: "task_events"; task_id: string }
  | { type: "verifications"; limit?: number }
  | { type: "resume"; task_id: string; force?: boolean; note?: string }
  /** dismiss: an INTERRUPTED task the person does not want continued is journaled as cancelled with the note */
  | { type: "dismiss"; task_id: string; note: string }
  | { type: "self_model"; section?: string }
  | { type: "objectives"; limit?: number }
  | { type: "objective_add"; goal: string; reason?: string; priority?: number; check: ObjectiveCheck }
  | { type: "objective_update"; id: number; status: "OPEN" | "DONE" | "BLOCKED" | "DROPPED"; note: string }
  | { type: "briefing"; hours?: number }
  | { type: "proposals"; limit?: number }
  | { type: "autonomy"; enabled?: boolean }
  | { type: "estop"; on: boolean; note?: string }
  | { type: "autonomy_level"; level: number }
  | { type: "startup"; enabled?: boolean }
  | { type: "memories" }
  | { type: "memory_forget"; id: string }
  | { type: "memory_correct"; id: string; text: string }
  | { type: "memory_export" }
  | { type: "voice_set"; voice: string }
  | { type: "cycle_now" }
  | { type: "task_detail"; task_id: string }
  | { type: "replay"; since?: number; until?: number }
  | { type: "knowledge"; query?: string; limit?: number }
  | { type: "skills" }
  | { type: "skill_rollback"; name: string }
  | { type: "skill_enable"; name: string }
  | { type: "presentation" }
  | { type: "benchmarks"; limit?: number }
  | { type: "quality_run"; only?: string[]; brain?: string }
  | { type: "compare_brains"; a: string; b: string; only?: string[] }
  | { type: "presentation_feedback"; presentation_id: string; action?: "dismiss" | "expand" }
  | { type: "quality_runs"; limit?: number }
  | { type: "experiments"; limit?: number }
  | { type: "brains_get" }
  | { type: "brains_save"; providers: Record<string, BrainChange>; order?: string[]; self_change_brain?: string | null }
  | { type: "brain_models"; id: string; api_key?: string }
  | { type: "brain_test"; id: string };

/** "unpaired" (audit 2026-12-24): the core answers, but this browser has no token for it or the core refused the
 * one it has. Not "offline": that stays for a core that does not answer. */
export type LinkState = "connecting" | "online" | "offline" | "unpaired";
/** Why the link is unpaired: no token in this browser, or the core closed the socket with UNAUTHORIZED_CLOSE. */
export type UnpairedReason = "missing" | "refused";

export const DEFAULT_WS_URL =
  process.env.NEXT_PUBLIC_SYRAX_WS ?? "ws://127.0.0.1:8765/ws";

/** HTTP base of the same backend (for /stt and /tts). */
export const API_BASE = DEFAULT_WS_URL.replace(/^ws(s?):/, "http$1:").replace(/\/ws\/?$/, "");

interface Handlers {
  onEvent: (e: ServerEvent) => void;
  onLink: (s: LinkState, why?: UnpairedReason) => void;
}

/** The close code the core gives a websocket with no token or a wrong one (backend/syrax/auth.py). A core that is
 * not running, or a foreign Origin, closes with 1006: only this code says "pair this browser". */
export const UNAUTHORIZED_CLOSE = 4401;
/** How long an unpaired client waits before it looks again. A refused token is refused again a moment later, so
 * there is no fast retry; a slow one picks up a token another tab stored (`python syrax.py --open`). */
export const UNPAIRED_RETRY_MS = 15000;

/** A websocket URL with the token on it: a browser cannot set a header on a websocket, so it travels as `?token=`. */
export function withToken(url: string, token: string | null): string {
  if (!token) return url;
  return `${url}${url.includes("?") ? "&" : "?"}token=${encodeURIComponent(token)}`;
}

interface Pairing {
  /** This browser's token, read at every attempt (it may have been stored since the last one); null for none. */
  token: () => string | null;
}

/** How often the client pings the backend. */
export const PING_EVERY_MS = 25000;
/** Audit 2026-12-24: the ping's answer was ignored, so a half-open socket (the backend frozen, or the machine back
 * from sleep) stayed "online" for good. A link on which no frame of any kind arrives within this long after a ping
 * is closed here, reported offline, and the usual backoff reconnects. Longer than one ping interval, so one late
 * answer on a busy backend does not drop the link. */
export const LIVENESS_TIMEOUT_MS = 45000;

/** WebSocket link to the SYRAX backend with exponential-backoff reconnect. */
export class SyraxClient {
  private ws: WebSocket | null = null;
  private retry = 0;
  private timer: ReturnType<typeof setTimeout> | null = null;
  private heartbeat: ReturnType<typeof setInterval> | null = null;
  private silence: ReturnType<typeof setTimeout> | null = null; // runs from a ping until the next frame arrives
  private stopped = false;
  // plain fields, not parameter properties: Node's type stripping runs this file in tests (F6)
  private url: string;
  private handlers: Handlers;
  private pairing: Pairing | null;

  /** With `pairing` the client sends the token and reports "unpaired" when it has none or it is refused. */
  constructor(url: string, handlers: Handlers, pairing: Pairing | null = null) {
    this.url = url;
    this.handlers = handlers;
    this.pairing = pairing;
  }

  connect() {
    this.stopped = false;
    this.open();
  }

  private open() {
    if (this.stopped) return;
    let url = this.url;
    if (this.pairing) {
      const token = this.pairing.token();
      if (!token) {
        // no socket is opened without a token: the core would only close it
        this.unpaired("missing");
        return;
      }
      url = withToken(url, token);
    }
    this.handlers.onLink("connecting");
    let ws: WebSocket;
    try {
      ws = new WebSocket(url);
    } catch {
      this.scheduleReconnect();
      return;
    }
    this.ws = ws;

    ws.onopen = () => {
      this.retry = 0;
      this.handlers.onLink("online");
      this.heartbeat = setInterval(() => {
        // the clock starts at the first unanswered ping; a later ping does not push it back
        if (this.send({ type: "ping" }) && !this.silence) {
          this.silence = setTimeout(() => this.dropSilent(ws), LIVENESS_TIMEOUT_MS);
        }
      }, PING_EVERY_MS);
    };
    ws.onmessage = (msg) => {
      this.clearSilence(); // any frame (a pong, an event) proves the other side is alive
      try {
        this.handlers.onEvent(JSON.parse(msg.data as string) as ServerEvent);
      } catch {
        /* ignore malformed frames */
      }
    };
    ws.onclose = (ev?: { code?: number }) => {
      this.clearHeartbeat();
      this.ws = null;
      if (ev?.code === UNAUTHORIZED_CLOSE) {
        this.unpaired("refused");
        return;
      }
      this.handlers.onLink("offline");
      this.scheduleReconnect();
    };
    ws.onerror = () => ws.close();
  }

  /** No token, or a refused one: say so and look again slowly. The usual backoff starts at 0.8 s and is reset by
   * every opened socket; the core opens a socket before it closes it with UNAUTHORIZED_CLOSE, so a refused token
   * on that path would be retried every 0.8 s for good. */
  private unpaired(why: UnpairedReason) {
    this.handlers.onLink("unpaired", why);
    this.scheduleReconnect(UNPAIRED_RETRY_MS);
  }

  private scheduleReconnect(wait?: number) {
    if (this.stopped || this.timer) return;
    const delay = wait ?? Math.min(15000, 800 * 2 ** this.retry++);
    this.timer = setTimeout(() => {
      this.timer = null;
      this.open();
    }, delay);
  }

  private clearHeartbeat() {
    if (this.heartbeat) clearInterval(this.heartbeat);
    this.heartbeat = null;
    this.clearSilence();
  }

  private clearSilence() {
    if (this.silence) clearTimeout(this.silence);
    this.silence = null;
  }

  /** The socket said nothing for LIVENESS_TIMEOUT_MS after a ping. A half-open socket's own close event can take
   * minutes (the closing handshake is never answered), so it is detached first, as in close(), and the link is
   * reported down and reconnected from here. */
  private dropSilent(ws: WebSocket) {
    this.silence = null;
    if (this.ws !== ws) return;
    this.clearHeartbeat();
    this.ws = null;
    ws.onopen = null;
    ws.onmessage = null;
    ws.onclose = null;
    ws.onerror = null;
    ws.close();
    this.handlers.onLink("offline");
    this.scheduleReconnect();
  }

  send(msg: ClientMessage): boolean {
    if (this.ws?.readyState !== WebSocket.OPEN) return false;
    this.ws.send(JSON.stringify(msg));
    return true;
  }

  close() {
    this.stopped = true;
    if (this.timer) clearTimeout(this.timer);
    this.timer = null;
    this.clearHeartbeat();
    const ws = this.ws;
    this.ws = null;
    if (ws) {
      // A browser fires the old socket's close event later, when the next client may already be online:
      // detached first, that late event cannot report "offline" over the new link or null its socket.
      ws.onopen = null;
      ws.onmessage = null;
      ws.onclose = null;
      ws.onerror = null;
      ws.close();
      this.handlers.onLink("offline");
    }
  }
}
