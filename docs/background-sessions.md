# Background sessions: fork, detach, and swap foreground

**Status:** Proposal · **Scope:** `session.py`, `control.py`, `cli.py`, the web UI's session list

Freehand can already fork a session (`session.fork`, `/fork`, `--resume ID --fork`). What it cannot do is
*keep one running while you look at another*, and *move the foreground between them*. This is that.

## The problem today

A session is a directory, and a turn holds `.state/session.lock`. Two Freehands on one session are refused:
`control.Session.locked_elsewhere()` is true, and the second window says the model is working on this session
in another Freehand. So the only way to run two threads of work is two directories, and the only way to
watch the second is to close the first. Detaching is not a state a session can be in; it is an absence of a
window.

## The three operations

**Fork** — a new session in the same folder, holding this conversation up to a point. Already exists.
The fork and the original work on the same files, which is what makes a branch a real experiment rather
than a copy.

**Detach** — the session keeps running with no window attached. A detached session is not a special kind of
process: it is a session whose foreground is elsewhere. The turn runs in the Freehand that started it (the
desktop's server, or `freehand daemon`), and the terminal that typed the prompt is free.

**Swap** — bring a background session to the foreground, and send the one that was in the foreground back.
Swapping does not move the session: the directory, the transcript and the running turn stay where they are.
Only which one the window shows changes.

## What has to be true

1. **A session is either foreground or background, and one window has at most one foreground.** The state
   lives in the session's own `.state/meta.json` (`foreground: <window id> | null`), not in a global
   registry, so two Freehands disagreeing is visible rather than silent.
2. **A background session keeps its lock.** Detaching does not release `.state/session.lock`; the turn that
   is running keeps it. A swap that would need the lock waits, exactly as a second window waits today.
3. **Foreground is a view, not an owner.** Any window may show any session. Writing to one that another
   window shows is allowed and is the point: you steer a background agent from the window you are in.
4. **The journal is the source of truth, not the window.** A window that swaps in renders from
   `log/journal.jsonl` and replays what it missed (`control.Session.replay_after`), which is how it already
   follows a session it did not start.

## The commands

    freehand fork [--rew N] [--detach]     # a new session from here; --detach leaves it running unseen
    freehand detach                        # this session goes to the background, the terminal is free
    freehand bg                            # list: id, title, state (running / needs you / done), age
    freehand fg ID                         # bring ID to the foreground; the current one goes back
    freehand fg --next | --prev            # cycle, the way a terminal cycles windows

In the terminal these are `/fork`, `/bg`, `/detach`, `/fg`. In the web UI and the desktop, the session list
gains the same three states the challenge's agent views use: **running**, **needs you**, **done** — and a row
that can be clicked to become the foreground.

## Why "needs you" is the state that matters

A background session is only useful if it can tell you when it is stuck. Freehand already records the
question in the journal (`control.Session.asked()`), so the list can show *waiting for an answer* without
a new mechanism: a session whose last journal entry is an unanswered `ask` is in **needs you**, and
`freehand fg` on it opens the question.

## What is not in this

- **Running a session in another process.** A detached session runs in the Freehand that started it. Running
  one in a *different* Freehand means two processes on one directory, which the lock already refuses; that
  is a daemon-per-session design and a much larger change.
- **Merging two sessions.** A fork that diverges stays diverged. Freehand has no merge, and inventing one
  for transcripts is a different problem.
- **Scheduling.** Nothing here decides what runs when. `freehand bg` is a list, not a queue.

## Prior art, and what is borrowed

- **Claude Code's agent view** (`claude agents`, `/background`): one screen of background sessions with
  running / needs input / done, and "attach to the row" to enter the conversation. Borrowed: the three states
  and the idea that attaching is a view change, not a process move.
- **omp's session tree** (`/rewind`, `/tree`, `/fork`, `/fork pane`): a session is a tree, and a fork can
  open in another pane. Borrowed: fork-with-a-rewind, and the fork appearing somewhere else immediately.
- **freehand's own journal**: `log/journal.jsonl` with `replay_after`, which already lets a window follow a
  session it did not start. Borrowed: nothing new — this is the mechanism the rest rests on.

## The smallest first step

`freehand bg` and `freehand fg ID`, reading `.state/meta.json` and the journal, with no new storage. A
session is in the background when no window claims it and its turn is running or it has an unanswered
question. That gives the swap without touching the lock, the daemon, or the UI, and it is testable: start a
turn, detach, list, and swap back.
