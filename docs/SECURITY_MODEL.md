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
4. **Secrets leaving the computer**: brain keys, tokens, the owner's names.
5. **Another page or device on the network reaching the core.**

Not defended against: another program running as the same user (see Open, S-1), and someone with the owner's
login.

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

## 7. Who may talk to the core

- The core listens on `127.0.0.1` only. The `Host` header must be on an allow-list.
- A browser page from the UI's origin is trusted. Anything else needs the token (`ws.token` in the secrets
  folder).
- The phone page is a separate, smaller app with its own token: watch and emergency stop only.
- Telegram, when the owner configures it, answers one allow-listed chat.
- Open without the token: `/health`, `/ready` (booleans, counts and reason codes only) and the story sections of
  `/self`.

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
| S-1 | A program running as the owner can send the UI's `Origin` header, read the token from `/token` and drive the core. | Known since 2026-11-01. SYRAX's own code is kept from doing this at the kernel; other programs of the same user are not. Closing it changes how the UI signs in. |
| S-2 | `/self?section=goals` answers without the token and returns objective text and lessons. | An earlier decision, pinned by two tests. The owner's call. |
| S-3 | The static check of Python code can be evaded by building a module name at run time. | The kernel confinement is the real barrier; the static check is a first filter. |
| S-4 | Code the owner asks to run (`python_execute` in a conversation) can read files in the owner's home. | It runs for the owner; narrowing it breaks ordinary requests. |
| S-5 | A DNS answer that changes between the check and the request is not caught. | Needs a pinned connection. |
| S-6 | A Banglish "remember" phrase vouches for any text the model passes. | The stored sentence is English and cannot be compared. |
| S-7 | The owner's memory block is built into the prompts of SYRAX's own work and so reaches cloud brains. | Needs a change in `agent.py`. |
| S-8 | Windows confinement leaves reads and the network open. macOS has none. | Not tested in this mission. |
| S-9 | `/upload` and `/stt` read the whole body before the size check. | Reachable only from the allowed origin. |
