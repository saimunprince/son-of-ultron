# SYRAX WebSocket protocol

Written 2026-12-24 from the code, for a developer who wants to write a client. The sources are
[`backend/syrax/server.py`](../backend/syrax/server.py) (`Session.boot`, `Session.handle`, `ws_endpoint`,
`live_endpoint`), [`backend/syrax/core.py`](../backend/syrax/core.py) (`emit`, `_journal_type`, `broadcast`),
[`backend/syrax/journal.py`](../backend/syrax/journal.py) (`Event.wire`, `_WIRE`, `_GROUPED`),
[`backend/syrax/live.py`](../backend/syrax/live.py) and the browser client
[`frontend/lib/syraxClient.ts`](../frontend/lib/syraxClient.ts) (`ServerEvent`, `ClientMessage`, `SyraxClient`).

The two tables of types below are checked against the code by
[`backend/syrax/test_ws_protocol_drift.py`](../backend/syrax/test_ws_protocol_drift.py): a message type the server
handles and this page lacks, a type this page lists and the server does not handle, or a type the browser client sends
and the server does not handle fails that test, naming the type. Row shapes of the panel replies (a task summary, an
objective, a knowledge row) are the TypeScript interfaces in `syraxClient.ts`; they are not repeated here.

## 1. Connection

- URL: `ws://HOST:PORT/ws`. `HOST` is `SYRAX_HOST` (default `127.0.0.1`), `PORT` is `SYRAX_PORT` (default `8765`).
- Frames are UTF-8 text, one JSON object per frame, in both directions. Every object has a string `type`.
- **Authentication.** A token is always required: connect to `ws://HOST:PORT/ws?token=<token>` (a client that can
  set headers may send `X-SYRAX-Token` instead). An allowed `Origin` alone is not enough, and a foreign `Origin` is
  refused whatever it presents; a client that sends no `Origin` needs only the token. The token is the content of
  `ws.token` in SYRAX's secrets folder: `python syrax.py --token` prints it, and `python syrax.py --open` gives it to
  the owner's browser in a URL fragment. Nothing serves it over the network: `GET /token` answers 410.
- A foreign `Origin` is refused with code `1008` before the connection is accepted, so most client libraries report a
  failed handshake (HTTP 403) and not a close frame. A missing or wrong token is accepted and closed at once with code
  `4401` (reason `token required`), before anything is read or sent, so a browser can tell it from a core that is not
  running. Should a message ever reach an unauthenticated session, every type except `ping` is answered with
  `{"type": "error", "code": "unauthorized"}`.
- `?probe=1` marks a monitoring client: it gets everything except the once-a-day `briefing` (section 3).
- Sessions are observers. A task runs in the core and goes on when the socket closes. Every connected session receives
  the same events; there is no per-session subscription.

## 2. What the server sends on connect

In this order (`Session.boot`):

1. `{"type": "state", "state": "booting"}`
2. `hello` (fields in section 6)
3. `brains` (the brain panel's state)
4. `briefing`, at most once a day, to the first session that is not a probe
5. `task_events` for the running task, only when a task is running: its journaled events so far
6. `state`: the live state when a task runs, else `{"type": "state", "state": "idle"}`

After step 2 the session is subscribed: an event of the running task can arrive between 2 and 6, and the `task_events`
of step 5 can repeat it. Deduplicate by `event_id`.

## 3. One task, message by message

The client sends one message; everything else is events. Journaled events carry `event_id`, `ts` (Unix seconds) and
`task_id`; the `user` echo, `state` and `notice` are direct and carry none of them.

A real task (quality run #70, case `browser_read`, paths shortened), as a session sees it:

```text
-> {"type": "task", "text": "Open file:///.../page.html in the browser and tell me the code the page shows."}
<- {"type": "user", "text": "Open file:///.../page.html in the browser ...", "voice": false}
<- {"type": "task", "event": "started", "goal": "Open file:///...", "kind": "conversation", "task_id": "abb633ad2ab3", "event_id": 85094, "ts": 1798090700.1}
<- {"type": "state", "state": "thinking"}
<- {"type": "state", "state": "thinking", "step": 1}
<- {"type": "brain", "event": "answered", "provider": "gemini", "label": "Google Gemini", "model": "gemini-3.5-flash-lite", "ms": 1890, "task_id": "abb633ad2ab3", "event_id": 85096, "ts": ...}
<- {"type": "think", "step": 1, "content": "", "tools": [{"id": "fig50LJrv", "name": "browser_page", "args": {"action": "open", "url": "file:///.../page.html"}}], ...}
<- {"type": "tool_start", "id": "fig50LJrv", "name": "browser_page", "args": {"action": "open", "url": "file:///.../page.html"}, "step": 1, ...}
<- {"type": "state", "state": "acting", "tool": "browser_page"}
<- {"type": "tool_result", "id": "fig50LJrv", "name": "browser_page", "ok": true, "output": "Observed output of cmd `browser_page` executed: ... # SYR-4417", "truncated": false, "step": 1, ...}
<- {"type": "presence", "event": "window", "tool": "browser_page", "process": "google-chrome", "title": "SYRAX browser check - Google Chrome", ...}
<- {"type": "checkpoint", "checkpoint_id": 9208, "seq": 1, "stage": "observed:browser_page", "completed_steps": 1, "evidence_state": "SUCCESS", ...}
<- {"type": "brain", "event": "answered", ...}
<- {"type": "think", "step": 2, "content": "SYR-4417", "tools": [], ...}
<- {"type": "final", "text": "SYR-4417", ...}
<- {"type": "checkpoint", "checkpoint_id": 9209, "seq": 2, "stage": "final", ...}
<- {"type": "task", "event": "completed", "status": "SUCCESS", "result": "SYR-4417", "certainty": {"level": "medium", "why": "..."}, "task_id": "abb633ad2ab3", ...}
<- {"type": "notice", "text": "Certainty: medium, ..."}
<- {"type": "state", "state": "idle"}
```

(The journaled task was an evaluation, `kind: "eval"`; a request over the socket is `conversation`, and only a
conversation gets the certainty `notice`. `phase` events, left out above, mark the task's phases.)

Variants:

- The core is busy and the message has no `queue: true`: no task starts, the reply is
  `{"type": "notice", "text": "Already executing. Stop it first."}`.
- With `queue: true`: `user` echo, `{"type": "task", "event": "queued", ...}`, a `queue` event with the waiting
  requests, and to the sender a `notice` "Queued (position n)" whose `action` holds a ready `queue_cancel` message.
  When the running task ends: `notice` "Queued request starting: ...", then the sequence above.
- The task asks: `{"type": "ask", "question": "..."}`. Any session answers with `{"type": "answer", "text": "..."}`;
  the answer comes back to every session as `{"type": "user", "text": "...", "session_id": "...", "task_id": "..."}`.
- The human stops it: `{"type": "stop"}` gives `{"type": "task", "event": "cancelled", "error": "...",
  "error_class": "human"}`, `notice` "Task aborted.", `state` idle.
- It fails: `{"type": "task", "event": "failed", "error": "...", "error_class": "..."}`, an `error` event, `state` idle.
- Some requests are commands and never tasks: "hide"/"show", "reset style", "watch me"/"camera off" are answered with
  a `notice` (or a `watch` event) even while a task runs.

## 4. Client messages

`limit` fields go through `_limit`: an integer from 1 to 200, anything else becomes the default. Text fields are
converted with `str(...)`; where the server cuts one, the cut is in the table. A message that needs the core idle is
answered with `notice` "Already executing. Stop it first." when it is not.

"UI": whether the browser client (`ClientMessage` in `syraxClient.ts`) sends it.

<!-- client-messages:start -->

| type | fields | reply | UI |
|---|---|---|---|
| `task` | `text` string (trimmed; empty is ignored); `voice` bool; `queue` bool (wait for the running task instead of being refused) | `user` echo to every session, then the task's events (section 3); `notice` when busy or queued; `error` when the core refuses to start it | yes |
| `queue` | none | `queue` `{items}` | yes |
| `queue_cancel` | `task_id` string; `note` string, cut at 200, default "removed by human" | `task` `cancelled` and `queue` to every session; `notice` "No such queued request." | yes |
| `answer` | `text` string | the answer as a `user` event; `notice` "No pending question." | yes |
| `stop` | `reason` string, cut at 200. `"shutdown"` is the launcher's: the queue is held and the reply waits for the task to end | the running task is cancelled (`task` `cancelled`), a running quality run ends; for `"shutdown"` also `stopped` `{queue_held}` | yes |
| `reset` | none | `notice` "Conversation cleared. What I remember about you is kept." | yes |
| `ping` | none | `pong` | yes |
| `vitals` | none | `vitals` (CPU, memory, disk, temperatures) | yes |
| `presence` | `visibility` one of `visible`, `minimal`, `hidden`; `by` string, cut at 20, default "ui" | `presence` `changed` (journaled); `notice` on a wrong value | not used by the UI |
| `background` | `action` one of `start`, `status`, `finish`, `cancel`, `steer`, `report` (default `status`); `id` string; `instruction` or `text` (start); `minutes`, `steps` (start); `note` (steer); `quiet` bool (no notice) | `report`: `background` `{event: "report", id, text}` or `{..., error}`. Others: `notice` with the result cut at 600 (always on an error, else unless `quiet`), then `background` `{event: "status", items}` | yes |
| `history` | `limit`, default 20 | `history` `{tasks}` | yes |
| `task_events` | `task_id` string | `task_events` `{task_id, events}` (section 8) | yes |
| `task_phases` | `task_id` string | `task_phases` `{task_id, phases}` | not used by the UI |
| `task_detail` | `task_id` string | `task_detail` `{task_id, ...}`; `notice` "Unknown task ..." | yes |
| `replay` | `since`, `until` Unix seconds; `since` defaults to 24 hours ago, `until` to now; values that are not numbers fall back to the defaults | `replay` `{since, until, events, truncated}` (section 8) | yes |
| `resume` | `task_id` string; `force` bool; `note` string (both needed for a task whose last operation is uncertain) | the resumed task's events; `notice` with the reason when it cannot resume | yes |
| `dismiss` | `task_id` of an INTERRUPTED task; `note` string, required | `task` `cancelled`; `notice` when the task or the note is missing | yes |
| `verifications` | `limit`, default 20 | `verifications` `{verifications}` | yes |
| `self_model` | `section` string, default `summary` | `self_model` `{section, ...}`; `error` for an unknown section | yes |
| `objectives` | `limit`, default 50 | `objectives` `{objectives}` | yes |
| `objective_add` | `goal` string, required; `reason` string; `priority` 1 to 9, default 3; `check` object, required: `kind` one of `skill_verified` (`name`), `tool_verified` (`tool`), `knowledge_stored` (`topic`), `change_released` (`files` optional), `file_present` (`path`), `file_absent` (`path`), `quality_case_passes` (`case`) | `objective` `created` (journaled); `notice` naming what is missing | yes |
| `objective_update` | `id` integer; `status` one of `OPEN`, `DONE`, `BLOCKED`, `DROPPED`; `note` string, required | an `objective` event (journaled); `notice` on a problem | yes |
| `hunt_add` | `summary` string; `evidence` list of strings; `module` string; `tasks` list; `priority` integer, default 1 | `hunt` `{event: "filed", objective_id}` or `{event: "refused", problems}` | not used by the UI |
| `brief_check` | `test_path` string; `test_code` string; `files` list of strings; `fix_diff` string | needs the core idle and no quality run (else `notice`); `notice` "Proving ..."; `brief` `{event: "checked" or "refused", proof?, problems?}` | not used by the UI |
| `brief_add` | as `brief_check`, plus `goal` string and `files` (both required), `reason` string, `priority` 1 to 9, default 1 | as `brief_check`; `brief` `{event: "filed", objective_id, proof}` when the objective is filed | not used by the UI |
| `briefing` | `hours` integer, 1 to 336, default 24 | `briefing` `{text}` | yes |
| `proposals` | `limit`, default 10 | `proposals` `{proposals}` | yes |
| `autonomy` | `enabled` bool; left out, the message only reads the status | `autonomy_status`; `notice` when the emergency stop holds it off | yes |
| `autonomy_level` | `level` integer 1 to 5 | `autonomy_status` to every session; `notice` when `level` is no integer | yes |
| `estop` | `on` bool, default true; `note` string, cut at 300 | `autonomy_status` to every session; on, the running task is stopped | yes |
| `cycle_now` | none | needs the core idle and the emergency stop off (else `notice`); `cycle` events, `autonomy_status`, a `notice` when the cycle did not run | yes |
| `startup` | `enabled` bool; left out, the message only reads the status | `startup_status`; `notice` on an OS error | yes |
| `memories` | none | `memories` `{facts}` | yes |
| `memory_forget` | `id` string of digits | `notice`, then `memories` | yes |
| `memory_correct` | `id` string; `text` string | `notice`, then `memories` | yes |
| `memory_export` | none | `memory_exported` `{path, count}`; `notice` when the export failed | yes |
| `voice_set` | `voice` string | `voice_status` `{current, voices}`; `notice` for an unknown voice | yes |
| `knowledge` | `query` string; `limit`, default 50 | `knowledge_list` `{query, knowledge}` | yes |
| `skills` | none | `skills` `{skills}` | yes |
| `skill_rollback` | `name` string | `notice`, then `skills` | yes |
| `skill_enable` | `name` string | `notice`, then `skills` | yes |
| `presentation` | none | `presentation_plan` | yes |
| `presentation_feedback` | `presentation_id` string; `action` string, default `dismiss` | a `presentation` event (journaled); `notice` "That element is no longer shown." | yes |
| `benchmarks` | `limit`, default 20 | `benchmarks` `{benchmarks}` | yes |
| `experiments` | `limit`, default 20 | `experiments` `{experiments}` | yes |
| `quality_run` | `only` list of case ids; `brain` string | needs the core idle; `quality` `started`/`completed` events and each case's task events; at the end a `notice` with the report to every session | yes |
| `quality_runs` | `limit`, default 10 | `quality_runs` `{runs}` | yes |
| `compare_brains` | `a`, `b` brain ids; `only` list of case ids | needs the core idle; at the end a `notice` to every session | yes |
| `codebench_run` | `brains` list of brain ids | needs the core idle; at the end a `notice` "CODE BENCHMARK ..." to every session | not used by the UI |
| `features` | none | `features` `{features, counts}` | not used by the UI |
| `feature_promote` | `id` string | `notice` | not used by the UI |
| `android_status` | none | `android` `{..., result, ok}` | yes |
| `android_find` | none | `android` | yes |
| `android_connect` | `host`, `port` | `android` | yes |
| `android_pair` | `host`, `port`; `code` string (the code the phone shows) | `android` | yes |
| `android_disconnect` | none | `android` | yes |
| `camera_frame` | `id` string (from `camera_frame_request`); `data` string, the frame, ignored when empty or longer than 4,000,000 characters | none | yes |
| `brains_get` | none | `brains` | yes |
| `brains_save` | `providers` object of per-brain changes; `order` list of brain ids; `self_change_brain` string or null | `brains` | yes |
| `brain_models` | `id` brain id (an unknown id is ignored); `api_key` string | `brain_models` `{id, models, error?}` | yes |
| `brain_test` | `id` brain id (an unknown id is ignored) | `brain_test`, then `brains` | yes |

<!-- client-messages:end -->

## 5. Errors

| what the client sent | what comes back |
|---|---|
| a frame that is not JSON | `{"type": "error", "message": "Malformed message ignored."}`; the session stays open |
| JSON that is not an object | nothing; the frame is ignored |
| an object with an unknown `type` | `{"type": "error", "message": "Unknown message: <type>"}` |
| a message whose handler raised (for example `briefing` with `hours: "x"`) | `{"type": "error", "message": "<the reason, cut at 500>"}`; the session stays open |
| a message that cannot be done now or lacks a field | `{"type": "notice", "text": "..."}`; a `notice` is the ordinary refusal, `error` is for the cases above and for a task that failed |

A failed task also sends `error` to every session (`core.broadcast`), next to its `task` `failed` event.

## 6. Server events

Three kinds reach a session.

**Direct events** are built for the wire and carry no `event_id`. **Journaled events** are written to the journal
first and fanned out to every session by one rule (`Event.wire`): the journal type `head.tail` becomes
`{"type": "head", "event": "tail"}` when `head` is one of the grouped heads listed below, a few types are renamed
(`tool.started` to `tool_start`, `tool.completed` and `tool.failed` to `tool_result`, `answer` to `user`,
`stage.started` to `stage`, `checkpoint.created` to `checkpoint`, `verification.completed` to `verification`), and
every other journal type goes out under its own dotted name (for example `estop.set`, `release.live`,
`budget.exhausted`, `system.shutdown`). The payload's fields are merged in, then `event_id`, `ts` and, for a task's event, `task_id`.
When the journal refuses a task event, the event still goes out with `unjournaled: true` and no `event_id`.

So the set of journaled types is open: **a client must ignore a `type` or an `event` it does not know.**

"UI": whether the type is in the browser client's `ServerEvent` union.

<!-- server-events:start -->

| type | kind | fields | UI |
|---|---|---|---|
| `hello` | direct | `name` "SYRAX"; `tools` sorted tool names; `tool_levels` permission level per tool; `interrupted` tasks waiting for resume or dismiss; `running` the running task or null (`task_id`, `goal`, `stage`, `step`, `status`, `phase`, `kind`); `queue` waiting requests; `recent` the last 10 task summaries; `autonomy`; `startup`; `voice` `{current, voices}`; `presentation`; `presence` `{visibility, levels}`; `background`; `watch` | yes |
| `state` | direct | `state` one of `booting`, `idle`, `thinking`, `acting`; `step` (thinking); `tool` (acting) | yes |
| `user` | direct, and journaled `answer` | `text`; `voice` (the echo of a request); `session_id`, `task_id`, `event_id`, `ts` (an answer to `ask`) | yes |
| `notice` | direct | `text`; `action` `{label, msg}`: a client message to send when the human presses the label | yes |
| `error` | direct | `message` | yes |
| `pong` | direct | none | yes |
| `stopped` | direct | `queue_held` (the reply to `stop` with reason `shutdown`) | no |
| `queue` | direct | `items`: `task_id`, `goal`, `created`, `session_id`, `position` | yes |
| `vitals` | direct | the resource snapshot | yes |
| `brains` | direct | the brain router's description | yes |
| `brain_models` | direct | `id`, `models`, `error` | yes |
| `brain_test` | direct | the test result | yes |
| `history` | direct | `tasks` | yes |
| `task_events` | direct | `task_id`, `events` (journal rows: `id`, `ts`, `task_id`, `type`, `payload`, `seq`) | yes |
| `task_phases` | direct | `task_id`, `phases` | no |
| `task_detail` | direct | `task_id` and the journal's detail of the task | yes |
| `replay` | direct | `since`, `until`, `events` (journal rows), `truncated` | yes |
| `verifications` | direct | `verifications` | yes |
| `self_model` | direct | `section` and that section's fields | yes |
| `objectives` | direct | `objectives` (an open one may carry `milestones`) | yes |
| `proposals` | direct | `proposals` | yes |
| `briefing` | direct | `text` | yes |
| `autonomy_status` | direct | the autonomy status | yes |
| `startup_status` | direct | the start-at-login status | yes |
| `voice_status` | direct | `current`, `voices` | yes |
| `memories` | direct | `facts` | yes |
| `memory_exported` | direct | `path`, `count` | yes |
| `knowledge_list` | direct | `query`, `knowledge` | yes |
| `skills` | direct | `skills` | yes |
| `presentation_plan` | direct | the presentation plan | yes |
| `benchmarks` | direct | `benchmarks` | yes |
| `experiments` | direct | `experiments` | yes |
| `quality_runs` | direct | `runs` | yes |
| `features` | direct | `features`, `counts` | no |
| `brief` | direct | `event` one of `checked`, `refused`, `filed`; `proof`; `problems`; `objective_id` | no |
| `hunt` | direct | `event` `filed` with `objective_id`, or `refused` with `problems` | no |
| `android` | direct | the phone status, `result`, `ok` | yes |
| `camera_frame_request` | direct | `id`; answer with `camera_frame` | yes |
| `background` | direct | `event` one of `started`, `paused`, `done`, `cancelled`, `failed` with `task` and `items`; `status` with `items`; `report` with `id` and `text` or `error` | yes |
| `phase` | direct | `event` `changed`, `phase`, `from`, `step`, `tool`, `target`, `task_id` | yes |
| `think` | journaled | `step`, `content`, `tools` (`id`, `name`, `args`) | yes |
| `tool_start` | journaled `tool.started` | `id`, `name`, `args`, `step` | yes |
| `tool_result` | journaled `tool.completed`, `tool.failed` | `id`, `name`, `ok`, `output`, `truncated`, `step`, `predicted_failure`; on a failure `error_class`, `refused`; `image` (sent, never stored) | yes |
| `ask` | journaled | `question` | yes |
| `final` | journaled | `text` | yes |
| `stage` | journaled `stage.started` | `stage` | yes |
| `checkpoint` | journaled `checkpoint.created` | `checkpoint_id`, `seq`, `stage`, `completed_steps`, `evidence_state`, `next_action` | yes |
| `verification` | journaled `verification.completed` | `verification_id`, `status`, `git_head` | yes |
| `task` | grouped | `event` one of `queued`, `started` (`goal`, `kind`), `completed` (`status`, `result`, `certainty`), `failed` and `cancelled` (`error`, `error_class`), `blocked`, `interrupted` (`recovery`) | yes |
| `recovery` | grouped | `event` | yes |
| `brain` | grouped | `event` `answered` (`provider`, `label`, `model`, `ms`), `failover` (`provider`, `reason`), `waiting` (`provider`, `label`, `reason`, `seconds`), `routed` | yes |
| `objective` | grouped | `event`, `objective_id` | yes |
| `cycle` | grouped | `event` | yes |
| `reflection` | grouped | `event` | yes |
| `autonomy` | grouped | `event` | yes |
| `knowledge` | grouped | `event` (`stored`, `updated`), `knowledge_id`, `kind`, `claim`, `confidence` | yes |
| `research` | grouped | `event` | yes |
| `skill` | grouped | `event` | yes |
| `code` | grouped | `event` `changed`, `path`, `command`, `step` | yes |
| `commit` | grouped | `event` | yes |
| `push` | grouped | `event` | yes |
| `rollback` | grouped | `event` `created`, `reason`, `restored`, `removed`, `clean`, `snapshot`, `files` | yes |
| `maintenance` | grouped | `event` | yes |
| `presentation` | grouped | `event` | yes |
| `benchmark` | grouped | `event` | yes |
| `experiment` | grouped | `event` | yes |
| `quality` | grouped | `event` | yes |
| `permission` | grouped | `event` `authorized` or `refused`, `tool`, `level`, `task_kind`, `reason`, `targets`, `authorized_by`, `reversibility`, `step` | yes |
| `claim` | grouped | `event` `rejected`, `uncited`, `staged` | no |
| `reminder` | grouped | `event` | yes |
| `alert` | grouped | `event` | yes |
| `topic` | grouped | `event` | yes |
| `checkin` | grouped | `event` | yes |
| `camera` | grouped | `event` | yes |
| `live` | grouped | `event` `opened`, `closed` (`model`, `session`, `seconds`, `tasks`, `reason`): live talk's journal record, not the `/live` socket's messages | yes |
| `presence` | grouped | `event` `changed` (`visibility`, `before`, `by`), `window` (`tool`, `process`, `title`) | no |
| `intent` | grouped | `event` `recorded`, `done`, `refused`, `uncertain` | yes |
| `change` | grouped | `event` `started` | no |
| `plan` | grouped | `event` `replan` | no |
| `watch` | grouped | `event` `started`, `stopped`, `hush` | yes |

<!-- server-events:end -->

Where the fields column gives only `event`, the payload is that journal event's own; the browser client's
`ServerEvent` union types the ones it reads.

## 7. Close codes, ping and liveness

- `1008`: a foreign `Origin`, refused before the connection was accepted (section 1).
- `4401`: no token or a wrong one; sent right after the accept, with nothing else (section 1).
- The server never closes an accepted `/ws` session on its own. It ends when the client closes, when the process
  stops (the ASGI server's close), or when a send to the client fails.
- A slow client is dropped from the fan-out, not closed: a session that takes longer than `SYRAX_OBSERVER_TIMEOUT_S`
  (default 10 s) to take one event is unsubscribed and receives no further broadcast events, while its own requests
  are still answered. Reconnect to subscribe again.
- `ping` is answered with `pong` at once, also while a task runs. The server sends no ping of its own and has no idle
  timeout.
- The 45 s rule is the client's (`SyraxClient`): it sends `ping` every 25 s (`PING_EVERY_MS`); when no frame of any
  kind arrives within 45 s (`LIVENESS_TIMEOUT_MS`) of the first unanswered ping, it drops the socket, reports the link
  offline and reconnects with a backoff of 0.8 s doubling up to 15 s. Any frame, not only `pong`, counts as life.
  A client of your own should do the same: a half-open socket gives no close event for minutes.

## 8. Reading the past: `task_events` and `replay`

Both return journal rows, not wire events: `{id, ts, task_id, type, payload, seq}` with the journal's own type
(`tool.completed`, not `tool_result`). To render one like a live event, apply the wire rule of section 6 to `type`
and merge `payload`.

- `task_events` `{task_id}`: that task's events in order. At most the first 500; a longer task is cut at the end and
  nothing says so. The same message is sent unasked on connect for the running task.
- `replay` `{since?, until?}`: every event with `since <= ts <= until`, of all tasks and of none. At most 2,000. When
  the window holds more, the newest 2,000 come back, oldest first, and `truncated` is `true`: ask again with a
  smaller window (`until` set to the first returned event's `ts`) to read further back.

## 9. `/live`

`ws://HOST:PORT/live`, the same token rule and the same refusals as `/ws`. Live talk relays the microphone to
Gemini Live and the spoken answer back. One `/live` socket at a time.

Client to server:

| frame | meaning |
|---|---|
| binary | microphone audio, PCM16 mono at 16 kHz |
| `{"type": "text", "text": "..."}` | typed words for the conversation, cut at 2,000 |
| `{"type": "screen", "on": true}` | screen sharing on or off |
| `{"type": "frame", "data": "<base64 JPEG>"}` | one frame of the shared screen; larger than 600,000 characters or sooner than 0.4 s after the last one, it is dropped |
| `{"type": "stop"}` | end the session |

Server to client:

| frame | meaning |
|---|---|
| binary | the answer's audio, PCM16 at 24 kHz |
| `{"type": "live", "event": "open", "model": "..."}` | the session is set up |
| `{"type": "live", "event": "turn", "heard": "...", "said": "..."}` | one turn ended: the transcripts |
| `{"type": "live", "event": "interrupted"}` | the human talked over the answer: drop queued audio |
| `{"type": "live", "event": "task", "task_id": "...", "text": "..."}` | the conversation started a SYRAX task; its events arrive on `/ws` |
| `{"type": "live", "event": "ending", "text": "..."}` | Gemini will close the session soon |
| `{"type": "live", "event": "error", "text": "..."}` | no Gemini key, another live session is open, or setup failed; the socket closes |
| `{"type": "live", "event": "closed", "text": "<reason>"}` | the last frame before the socket closes |

Frames that are not JSON and JSON with another `type` are ignored on `/live`; nothing is answered.

## 10. What is not guaranteed

- **No cursor across reconnects.** There is no "events since id N" message. After a reconnect the client gets `hello`
  and, for a task that is still running, its `task_events`; nothing else is replayed.
- **A task that ended while the client was away is not replayed.** Its summary is in `hello.recent` (the last 10) and
  `history`; its events must be asked for with `task_events` or `replay`.
- **Direct events are never replayed.** `state`, `notice`, `error`, the `user` echo of a request, `queue`, `phase`
  and every panel reply exist only on the sockets open at that moment.
- **No delivery receipt and no request id.** A reply is matched to its request by `type` only; two `history` requests
  give two `history` replies in order.
- **Order** is the journal's order for journaled events on one socket. A direct event and a journaled one sent close
  together can arrive either way round (`state` before or after the `tool_start` it belongs to).
- **`tool_result.image` and `unjournaled` events are live only**: neither is in the journal, so neither is in
  `task_events` or `replay`.
- **Outputs may be masked or cut.** Keys are masked in `think` and tool events before they are journaled; a long tool
  output arrives with `truncated: true`.
- **New types appear.** Journal types are added without a protocol version; ignore what you do not know.

## 11. Differences between the server and the browser client (2026-12-24)

Found by the drift test; none breaks the UI, each is a gap a second client should know.

- Handled by the server, never sent by the UI (8): `presence`, `task_phases`, `hunt_add`, `brief_check`, `brief_add`,
  `codebench_run`, `features`, `feature_promote`.
- Sent by the UI and not handled by the server: none.
- Sent by the server and missing from the UI's `ServerEvent` union: `stopped`, `task_phases`, `features`, `brief`,
  `hunt`, and the grouped journal heads `claim`, `presence`, `change`, `plan`; also every journal type that
  goes out under a dotted name. The UI ignores them.
- `brain` `waiting` is journaled and sent; the UI's union types `answered`, `failover` and `routed` only.
- The docstring at the top of `server.py` lists the protocol and is out of date (it lacks, among others, `estop`,
  `autonomy_level`, `background`, `presence`, `android_*`, `camera_frame`); this page replaces it.
