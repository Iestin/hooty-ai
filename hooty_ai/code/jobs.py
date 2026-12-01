"""Background jobs: pipeline runs that keep going when the browser disconnects.

Each job is `<id>.json` (metadata) and `<id>.log` (output) in the runs folder. The command
runs in tmux when it's installed (so you can `tmux attach` to watch it), otherwise as a
detached process. When it ends, a marker line with its exit code is appended to the log.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import secrets
import shlex
import signal
import subprocess
import threading
import time
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path

log = logging.getLogger(__name__)

_JOB_ID = re.compile(r"^\d{8}-\d{6}-[0-9a-f]{4}$")
DONE_MARKER = "__ORCH_DONE__:"
STOPPED_EXIT_CODE = 130  # what a shell reports for Ctrl+C


def is_valid_job_id(job_id: str) -> bool:
    return bool(_JOB_ID.match(job_id))


def exit_code_from_marker(line: str) -> int | None:
    if not line.startswith(DONE_MARKER):
        return None
    code = line[len(DONE_MARKER) :].strip()
    return int(code) if code.lstrip("-").isdigit() else 1


class JobStore:
    """Job metadata and logs on disk. IDs are checked, so they can't be used as paths."""

    def __init__(self, folder: Path):
        self.folder = folder
        self._lock = threading.Lock()

    def _meta_path(self, job_id: str) -> Path | None:
        return self.folder / f"{job_id}.json" if is_valid_job_id(job_id) else None

    def log_path(self, job_id: str) -> Path | None:
        return self.folder / f"{job_id}.log" if is_valid_job_id(job_id) else None

    @staticmethod
    def new_id() -> str:
        return datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(2)

    def get(self, job_id: str) -> dict | None:
        path = self._meta_path(job_id)
        if path is None or not path.exists():
            return None
        try:
            job = json.loads(path.read_text())
        except (OSError, ValueError) as e:
            log.warning("Unreadable job %s: %s", path, e)
            return None
        return job if isinstance(job, dict) else None

    def save(self, job: dict) -> None:
        path = self._meta_path(job["id"])
        if path is None:
            raise ValueError(f"Invalid job id: {job['id']}")
        with self._lock:
            self.folder.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(job, indent=2))

    def update(self, job_id: str, **fields) -> dict | None:
        job = self.get(job_id)
        if job:
            job.update(fields)
            self.save(job)
        return job

    def delete(self, job_id: str) -> bool:
        meta, log_file = self._meta_path(job_id), self.log_path(job_id)
        if meta is None or not meta.exists():
            return False
        meta.unlink()
        if log_file is not None:
            log_file.unlink(missing_ok=True)
        return True

    def all(self) -> list[dict]:
        jobs = [self.get(path.stem) for path in self.folder.glob("*.json")]
        return sorted((j for j in jobs if j), key=lambda j: j.get("started", ""), reverse=True)

    def read_log(self, job_id: str) -> str | None:
        path = self.log_path(job_id)
        if path is None or not path.exists():
            return None
        return path.read_text(errors="replace")


class JobRunner:
    """Starts, watches, and stops jobs."""

    def __init__(self, store: JobStore, cwd: Path, tmux: str | None = None):
        self.store = store
        self.cwd = cwd
        self.tmux = tmux

    @staticmethod
    def session_name(job_id: str) -> str:
        return f"hooty-code-{job_id}"

    def start(self, cmd: list[str], **details) -> dict:
        """Run `cmd` as a new job. `details` (project, account, ...) are saved with it."""
        job_id = self.store.new_id()
        job = {
            **details,
            "id": job_id,
            "cmd": cmd,
            "started": datetime.now().astimezone().isoformat(),
            "status": "running",
            "runner": "tmux" if self.tmux else "process",
        }
        self.store.save(job)
        log_file = shlex.quote(str(self.store.log_path(job_id)))
        command = " ".join(shlex.quote(part) for part in cmd)
        # PIPESTATUS[0] is the command's own exit code, not tee's.
        marker = f'echo "{DONE_MARKER}${{PIPESTATUS[0]}}" >> {log_file}'
        shell = f"{command} 2>&1 | tee {log_file}; {marker}"
        try:
            if self.tmux:
                result = subprocess.run(
                    [
                        *(self.tmux, "new-session", "-d", "-s", self.session_name(job_id)),
                        *("-c", str(self.cwd), "bash", "-c", shell),
                    ],
                    capture_output=True,
                    text=True,
                )
                if result.returncode != 0:
                    raise OSError(result.stderr.strip() or "tmux could not start the job")
            else:
                process = subprocess.Popen(
                    ["bash", "-c", shell],
                    cwd=self.cwd,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,  # its own process group, so Stop can end it all
                )
                job["pid"] = process.pid
                # Reap it when it exits, so a finished job doesn't linger as a zombie.
                threading.Thread(target=process.wait, daemon=True).start()
        except OSError as e:
            job.update(status="error", error=str(e))
        self.store.save(job)
        return job

    def is_running(self, job: dict) -> bool:
        if job.get("runner") == "tmux":
            if not self.tmux:
                return False
            check = [self.tmux, "has-session", "-t", self.session_name(job["id"])]
            return subprocess.run(check, capture_output=True).returncode == 0
        pid = job.get("pid")
        if not isinstance(pid, int):
            return False
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        return True

    def _exit_code(self, job_id: str) -> int | None:
        text = self.store.read_log(job_id) or ""
        for line in reversed(text.splitlines()[-5:]):
            code = exit_code_from_marker(line)
            if code is not None:
                return code
        return None

    def finish(self, job: dict, code: int) -> dict:
        job.update(status="done" if code == 0 else "error", exit_code=code)
        self.store.save(job)
        return job

    def refresh(self, job: dict) -> dict:
        """Settle a "running" job whose process has ended, using the exit code in its log."""
        if job.get("status") != "running":
            return job
        code = self._exit_code(job["id"])
        if code is not None:
            return self.finish(job, code)
        if not self.is_running(job):
            return self.finish(job, 1)  # ended without writing its exit code
        return job

    def jobs(self) -> list[dict]:
        return [self.refresh(job) for job in self.store.all()]

    def get(self, job_id: str) -> dict | None:
        job = self.store.get(job_id)
        return self.refresh(job) if job else None

    def stop(self, job: dict) -> bool:
        if not self.is_running(job):
            return False
        if job.get("runner") == "tmux" and self.tmux:
            subprocess.run(
                [self.tmux, "kill-session", "-t", self.session_name(job["id"])],
                capture_output=True,
            )
        else:
            with contextlib.suppress(ProcessLookupError):  # it ended on its own meanwhile
                os.killpg(job["pid"], signal.SIGTERM)
        log_file = self.store.log_path(job["id"])
        if log_file is not None:
            with log_file.open("a") as f:  # lets anyone watching the log see it end
                f.write(f"{DONE_MARKER}{STOPPED_EXIT_CODE}\n")
        self.finish(job, STOPPED_EXIT_CODE)
        return True

    def retry(self, job: dict) -> dict:
        details = {k: job[k] for k in ("project", "account", "mode", "source_summary") if k in job}
        return self.start(job["cmd"], **details, retried_from=job["id"])

    def follow(
        self, job_id: str, poll: float = 0.3, heartbeat: float = 15.0
    ) -> Iterator[str | int | None]:
        """Yield the log's lines as they're written, then the exit code (an int).

        Yields None after `heartbeat` seconds of silence, so a stream can keep its
        connection open.
        """
        path = self.store.log_path(job_id)
        for _ in range(10):  # the log appears a moment after the job starts
            if path is not None and path.exists():
                break
            time.sleep(poll)
        if path is None or not path.exists():
            job = self.get(job_id)
            yield job.get("exit_code", 1) if job else 1
            return

        with path.open(errors="replace") as f:
            quiet_since = time.monotonic()
            while True:
                line = f.readline()
                if line:
                    quiet_since = time.monotonic()
                    text = line.rstrip("\n")
                    code = exit_code_from_marker(text)
                    if code is not None:
                        job = self.store.get(job_id)
                        if job and job.get("status") == "running":
                            self.finish(job, code)
                        yield code
                        return
                    yield text
                    continue
                job = self.store.get(job_id)
                if job is None:  # deleted while we watched
                    yield 1
                    return
                if job.get("status") != "running" or not self.is_running(job):
                    time.sleep(poll)  # let the last lines and the exit code land
                    rest = f.read()
                    for text in rest.splitlines():
                        code = exit_code_from_marker(text)
                        if code is not None:
                            self.refresh(job)
                            yield code
                            return
                        yield text
                    yield self.refresh(job).get("exit_code", 1)
                    return
                if time.monotonic() - quiet_since >= heartbeat:
                    quiet_since = time.monotonic()
                    yield None
                time.sleep(poll)
