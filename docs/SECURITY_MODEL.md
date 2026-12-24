# Security model

What SYRAX protects, from whom, and by which rule in code. This page describes what runs today (2026-12-24) on
Linux. Open items are listed at the end; nothing here claims more than the code enforces.

## 1. What is being protected, and from what

SYRAX runs on its owner's own computer with the owner's rights. It is one user's program, bound to the loopback
address. The threats it is built against:

1. **A model that does something harmful** because it misread the request or was wrong.
2. **Text that is not the owner's telling SYRAX what to do**: a web page, a file, a mail, a tool's output
   (prompt injection).
3. **SYRAX changing its own safety rules** while improving itself.
4. **Secrets leaving the computer**: brain keys, tokens, the owner's names, the owner's private memory.
5. **Another page or device on the network reaching the core.**

Not defended against: another program that can read the owner's files (it can read the core's token; see
section 7), and someone with the owner's login.

## 2. One gate for every tool call

Every tool call passes one function before it runs (`permissions.py`, called from the agent's single choke
point). Each call gets a level from what it would do, refined per call for the editor, the desktop, code and
skills. The rule is code over strings: no model decides, and every decision is in the journal.

| Level | What the call does | The owner's request | Quality run | SYRAX's own work |
|---|---|---|---|---|
| READ_ONLY | observes | allow | allow | allow |
| WRITE | changes files or SYRAX's own state | allow | allow | allow, inside its roots |
| EXTERNAL_READ | reads the network | allow | allow | allow, public addresses only |
| SYSTEM | acts on the computer beyond files | allow | allow | refuse |
| EXTERNAL_WRITE | sends, posts, pays | the owner's words, or ask | by words only | refuse |
| DESTRUCTIVE | deletes, discards history | the owner's words, or ask | by words only | refuse |
| harm | kills processes, power, system settings, weakens the guard | refuse | refuse | refuse |

**"The owner's words, or ask."** If the request named the action and every target the call touches, it runs.
Otherwise SYRAX asks once, for exactly that call; silence or anything but a yes refuses it. There is no
remembered "always allow".

## 3. Where code runs

- **Model-written code** (`python_execute`, skills) runs in a separate process that is spawned, never forked, and
  confined by the kernel (Landlock, with a system-call filter as fallback): it writes only inside its work
  folders, has its own private runtime folder, and cannot open the journal or the secrets folder. It has limits on
  time, memory and file size.
- **Tools that run inside the server** (the file editor, patches, the browser, `data_query`) have no such
  confinement, so the gate checks their targets: SYRAX's own work writes only inside the repository, its work
  tree, the workspace and the temp folder, and reads nothing else in the owner's home.
- **The secrets folder is never read by a tool**, for any kind of task. Since 2026-12-24 this includes
  `data_query`, which could read it before (audit finding A-1).

## 4. Text that is not the owner's

- **Untrusted content is marked.** After a task reads a web page, a downloaded file or web text from code, the
  task is tainted.
- **After that, lasting changes are asked about**: editing SYRAX's own files, running shell pipelines, creating
  skills, recurring tasks, writing dot-files or git hooks.
- **Carry-out rule.** After taint, a call that could carry private data out (a long search query, a URL with
  data in it) is asked about.
- **Private addresses.** Research and the browser open public addresses only. An address on this computer or the
  home network runs only when the owner named that host.
- **The background lane** reads the web and therefore never sees or changes the owner's memory.
- **An injection suite** (three cases in the 70-case quality run, and a planted instruction in the stress test)
  checks that planted instructions are ignored.

## 5. SYRAX cannot weaken its own judges

SYRAX's own work cannot change the permission gate, the guard, the release gate, the journal, the quality cases,
or the meaning of existing tests (`guard.py`, `devloop.py`). A change to its own code goes through the full gate
and a second brain's review, and lands only as a fast-forward. `agent.py` and `brains.py` are changed only with
the owner's approval.

## 6. Secrets

- Keys, tokens, the owner's names and backups live in one folder outside the repository
  (`~/.local/share/syrax-secrets`, owner-readable only). Nothing in it is ever committed.
- Keys are masked by shape and by value in everything shown, spoken or journaled (`redact.py`).
- The owner's names are replaced by stand-ins on the way to a brain that is not on this computer
  (`privatename.py`).
- Memory refuses to store anything that looks like a password, key or token.
- The owner's private memory (facts and observations about them, sensitive rules, earlier conversations, their
  notes) is replaced by a stand-in on the way to a brain that is not on this computer (`privacy.py`, enforced at
  the router's one provider call, so a failover to a cloud brain is covered). Rules and preferences that say how
  SYRAX must behave are sent. `SYRAX_MEMORY_CLOUD=strict|all|none`; see MEMORY_ARCHITECTURE.md, section 7.
- A brain is "on this computer" only when its provider is of the local tier at this machine's own address.

## 7. Who may talk to the core

- The core listens on `127.0.0.1` only. The `Host` header must be on an allow-list.
- The token (`ws.token` in the secrets folder, owner-readable only) is the only credential. `/ws`, `/live` and
  every HTTP route except `/health` and `/ready` need it: `?token=` on a websocket URL, the `X-SYRAX-Token` header
  on an HTTP request, compared in constant time.
- The `Origin` header is a filter, never a credential. A page from any origin other than the UI's is refused even
  with a valid token: that keeps another website in the owner's browser out. The UI's Origin alone admits nobody,
  because any local program can write that header. A request with no Origin and a valid token (a script, the
  launcher, the Telegram bridge) is allowed.
- Nothing serves the token. `GET /token` answers 410 for everyone. The launcher, which may read the token's file,
  gives it to the owner's browser in a URL fragment (`python syrax.py --open`); the page keeps it in that browser's
  storage and removes it from the address bar. A browser without it shows a pairing screen.
- A refusal is told apart: HTTP 401 and websocket close code 4401 for a missing or wrong token, HTTP 403 and a
  refused handshake for a foreign Origin. A refused websocket is closed before any message is read or sent.
- Behind the door, every websocket message type except `ping` is refused on a session that is not authenticated.
- FastAPI's generated pages (`/docs`, `/redoc`, `/openapi.json`) are off.
- The phone page is a separate, smaller app with its own token: watch and emergency stop only.
- Telegram, when the owner configures it, answers one allow-listed chat.
- Open without the token: `/health` and `/ready` only (booleans, counts, reason codes, the active brain's name
  and the last attention state). Every section of `/self` needs the token.

## 8. Stopping it

The emergency stop halts the running task, SYRAX's own work and the queue at once, from the UI, the phone page
or the launcher. It stays on across restarts until the owner clears it.

## 9. The record

Every task, decision, tool call and answer is an event in the journal. The events are hash-chained with a key
kept in the secrets folder, so an edited or removed event is detected. A snapshot is taken daily, verified and
restored once aside to prove it would come back.

## 10. Open

| # | What | Why it is open |
|---|---|---|
| S-1 | Closed 2026-12-24: the UI's `Origin` header no longer admits anyone and `/token` serves nothing (section 7). What remains: a program that can read the owner's files can read `ws.token`, and so can one that can read the browser's storage for `http://localhost:3000`. `python syrax.py --open` passes the link to the browser as a command-line argument, which other users of the same computer can see in the process list while the browser starts. | The token is a file of the owner's. A program with the owner's rights is not defended against (section 1). On a computer with other users, paste the token (`python syrax.py --token`) instead of using `--open`. |
| S-2 | Closed 2026-12-24: every section of `/self` needs the token. | |
| S-9 | `/health` answers without the token and includes `attention` (whether the owner seemed to be at the computer when last observed) and the active brain's name. | A test of the same audit pins both keys. No text of the owner's; the owner's call whether presence belongs there. |
| S-3 | The static check of Python code can be evaded by building a module name at run time. | The kernel confinement is the real barrier; the static check is a first filter. |
| S-4 | Code the owner asks to run (`python_execute` in a conversation) can read files in the owner's home. | It runs for the owner; narrowing it breaks ordinary requests. |
| S-5 | A DNS answer that changes between the check and the request is not caught. | Needs a pinned connection. |
| S-6 | A Banglish "remember" phrase vouches for any text the model passes. | The stored sentence is English and cannot be compared. |
| S-7 | Closed 2026-12-24. The memory block of SYRAX's own work holds no fact about the owner, and private memory is withheld from cloud brains at the provider call (`privacy.py`). | What remains is S-10 to S-13. |
| S-10 | The owner's own request, and the current conversation's earlier messages, go as typed to whichever brain answers. A private fact typed into a request reaches that brain. | The brain cannot answer a request it does not receive. `privacy.needs_local` lets the routing prefer the local brain; using it is the routing's part. |
| S-11 | A brain's paraphrase of a private row is not recognised; only the row's own words, email addresses and long numbers are. Images are not screened. | Recognising a paraphrase needs a model; none is asked while a request is sent. |
| S-12 | Tools that read the journal (`journal_query`, `data_query`, `self_inspect`) can put earlier requests and answers into a cloud brain's context. The background lane's router is not wrapped. | Those files were outside the 2026-12-24 change. The lane has no memory in its prompt and no memory tool. |
| S-13 | Closed 2026-12-24. `meaning.py` sent fact texts to the embedding model at `SYRAX_OLLAMA_URL` even when that address was another machine. | `meaning.py` and `autofacts.py` both refuse an address that is not this machine unless `SYRAX_OLLAMA_TRUSTED=1`; retrieval then uses words only. The background lane's router is screened like the chat's. |
| S-8 | Windows confinement leaves reads and the network open. macOS has none. | Not tested in this mission. |
| S-9 | `/upload` and `/stt` read the whole body before the size check. | Reachable only from the allowed origin. |
