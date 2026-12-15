"""A session's background jobs: bash commands the model left running (the bash tool's background_after_s).

A job runs under a wrapper that writes the command's exit code to a file next to its output, so any process (the
agent, or `freehand jobs` run from the model's own bash) can tell whether it finished, and with what, without being
its parent. Waiting blocks on the process itself (a pidfd on Linux, kqueue on macOS), not on a sleep loop. Jobs belong
to the Freehand process that started them and are stopped when it exits."""
from __future__ import annotations

import atexit
import json
import os
import select
import signal
import subprocess
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

# $1 the command, $2 the exit file. The code is written to a temporary name and renamed, so a reader never sees half.
WRAPPER = 'bash -lc "$1"; rc=$?; printf %s "$rc" > "$2.tmp" && mv -f "$2.tmp" "$2"; exit $rc'


def wrapped_argv(shell: str, command: str, exit_file: Path) -> List[str]:
    return [shell, "-c", WRAPPER, "freehand-job", command, str(exit_file)]


def exit_file_for(output: Path) -> Path:
    return output.with_name(output.name + ".exit")


class Jobs:
    def __init__(self, session: Path) -> None:
        self.dir = Path(session) / "jobs"
        self._children: Dict[int, subprocess.Popen] = {}
        self._registered = False

    # ---- records ------------------------------------------------------------------------------------------------ #
    def _path(self, number: int) -> Path:
        return self.dir / f"{number}.json"

    def records(self) -> List[Dict[str, Any]]:
        if not self.dir.is_dir():
            return []
        out = []
        for p in self.dir.glob("*.json"):
            try:
                out.append(json.loads(p.read_text()))
            except (OSError, ValueError):
                continue
        return sorted(out, key=lambda r: r.get("id", 0))

    def get(self, number: int) -> Optional[Dict[str, Any]]:
        try:
            return json.loads(self._path(number).read_text())
        except (OSError, ValueError):
            return None

    def _save(self, record: Dict[str, Any]) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        tmp = self._path(record["id"]).with_suffix(".tmp")
        tmp.write_text(json.dumps(record))
        os.replace(tmp, self._path(record["id"]))

    def adopt(self, process: subprocess.Popen, command: str, output: Path, started: float) -> Dict[str, Any]:
        """Turn a running bash call into job N (numbered from 1 in the session)."""
        self.dir.mkdir(parents=True, exist_ok=True)
        number = max([r.get("id", 0) for r in self.records()] + [0]) + 1
        record = {"id": number, "command": command, "pid": process.pid, "output": str(output),
                  "exit_file": str(exit_file_for(output)), "started": started, "noted": False}
        self._save(record)
        self._children[process.pid] = process
        if not self._registered:
            atexit.register(self.stop_all)
            self._registered = True
        return record

    # ---- state ------------------------------------------------------------------------------------------------ #
    def _reap(self) -> None:
        for pid, process in list(self._children.items()):
            if process.poll() is not None:
                del self._children[pid]

    def exit_code(self, record: Dict[str, Any]) -> Optional[int]:
        try:
            return int(Path(record["exit_file"]).read_text().strip())
        except (OSError, ValueError):
            return None

    def alive(self, record: Dict[str, Any]) -> bool:
        self._reap()
        pid = int(record["pid"])
        if pid in self._children:
            return True
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        return self.exit_code(record) is None and not _is_zombie(pid)

    def status(self, record: Dict[str, Any]) -> str:
        code = self.exit_code(record)
        if record.get("killed"):
            return "killed"
        if code is not None:
            return f"exit {code}"
        return "running" if self.alive(record) else "ended without an exit code"

    def finished(self, record: Dict[str, Any]) -> bool:
        return record.get("killed") or self.exit_code(record) is not None or not self.alive(record)

    def wait(self, record: Dict[str, Any], timeout: Optional[float] = None) -> bool:
        """Block until the job's process ends (or timeout); True if it ended."""
        if self.finished(record):
            return True
        pid = int(record["pid"])
        child = self._children.get(pid)
        if child is not None:
            try:
                child.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                return False
            self._reap()
            return True
        if not _wait_pid(pid, timeout):
            return False
        return True

    def kill(self, record: Dict[str, Any]) -> bool:
        if self.finished(record):
            return False
        try:
            os.killpg(int(record["pid"]), signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            return False
        record["killed"] = True
        self._save(record)
        return True

    def mark_noted(self, record: Dict[str, Any]) -> None:
        if not record.get("noted"):
            record["noted"] = True
            self._save(record)

    def finish_notes(self) -> List[str]:
        """One harness line for each job that ended since the last call and was not already waited on."""
        notes = []
        for record in self.records():
            if record.get("noted") or not self.finished(record):
                continue
            self.mark_noted(record)
            took = time.time() - float(record.get("started", time.time()))
            notes.append(f"[harness] job {record['id']} finished: {self.status(record)} after about {took:.0f}s; "
                         f"output {record['output']}")
        return notes

    def stop_all(self) -> None:
        for record in self.records():
            if not self.finished(record):
                self.kill(record)


def _is_zombie(pid: int) -> bool:
    try:
        with open(f"/proc/{pid}/stat") as f:
            return f.read().rsplit(")", 1)[1].split()[0] == "Z"
    except (OSError, IndexError):
        return False


def _wait_pid(pid: int, timeout: Optional[float]) -> bool:
    """Wait for a process that is not our child to end, on the process itself."""
    pidfd_open = getattr(os, "pidfd_open", None)
    if pidfd_open is not None:
        try:
            fd = pidfd_open(pid)
        except ProcessLookupError:
            return True
        try:
            poller = select.poll()
            poller.register(fd, select.POLLIN)
            return bool(poller.poll(None if timeout is None else int(timeout * 1000)))
        finally:
            os.close(fd)
    if hasattr(select, "kqueue"):
        queue = select.kqueue()
        try:
            event = select.kevent(pid, filter=select.KQ_FILTER_PROC, flags=select.KQ_EV_ADD | select.KQ_EV_ONESHOT,
                                  fflags=select.KQ_NOTE_EXIT)
            try:
                return bool(queue.control([event], 1, timeout))
            except ProcessLookupError:
                return True
        finally:
            queue.close()
    deadline = None if timeout is None else time.time() + timeout   # no process handle on this system: look again
    while deadline is None or time.time() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        time.sleep(0.2)
    return False
