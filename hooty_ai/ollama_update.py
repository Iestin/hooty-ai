"""Update a Homebrew install of Ollama from the Manage page.

Only works when Ollama runs on this machine and was installed with Homebrew:
other installs (the macOS app, Linux's install script) need the user to update them.
"""

from __future__ import annotations

import contextlib
import json
import os
import queue
import shutil
import subprocess
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from urllib.parse import urlparse

from .ollama import OllamaClient, OllamaError

LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1", "0.0.0.0"}
DOWNLOAD_URL = "https://ollama.com/download"
# hooty-ai often runs from launchd or systemd, whose PATH leaves out Homebrew.
BREW_FALLBACKS = (
    "/opt/homebrew/bin/brew",
    "/usr/local/bin/brew",
    "/home/linuxbrew/.linuxbrew/bin/brew",
)
BREW_ENV = {"HOMEBREW_NO_ENV_HINTS": "1", "HOMEBREW_NO_COLOR": "1"}
RESTART_WAIT_SECONDS = 30

_update_lock = threading.Lock()


class UpdateBusy(Exception):
    pass


def find_brew() -> str | None:
    found = shutil.which("brew")
    if found:
        return found
    return next((p for p in BREW_FALLBACKS if Path(p).is_file()), None)


def _brew(brew: str, *args: str, timeout: float = 60) -> subprocess.CompletedProcess:
    return subprocess.run(
        [brew, *args],
        capture_output=True,
        text=True,
        timeout=timeout,
        env={**os.environ, **BREW_ENV, "HOMEBREW_NO_AUTO_UPDATE": "1"},
    )


def _running_version(client: OllamaClient) -> str | None:
    try:
        return client.request_json("GET", "/api/version").get("version")
    except OllamaError:
        return None


def status(client: OllamaClient) -> dict:
    """What's installed, what's newest, and whether this page can update it."""
    result = {
        "version": _running_version(client),
        "latest": None,
        "method": "manual",
        "can_update": False,
        "reason": "",
        "download_url": DOWNLOAD_URL,
    }
    if urlparse(client.base_url).hostname not in LOCAL_HOSTS:
        result["reason"] = f"Ollama runs on another machine ({client.base_url}): update it there."
        return result
    brew = find_brew()
    if brew and _brew(brew, "list", "--versions", "ollama").returncode == 0:
        result["method"] = "brew"
        result["can_update"] = True
        info = _brew(brew, "info", "--json=v2", "ollama")
        if info.returncode == 0:
            with contextlib.suppress(ValueError, KeyError, IndexError):
                result["latest"] = json.loads(info.stdout)["formulae"][0]["versions"]["stable"]
        return result
    if Path("/Applications/Ollama.app").exists():
        result["method"] = "app"
        result["reason"] = (
            "The Ollama app updates itself: click its menu bar icon and choose Restart to Update."
        )
    else:
        result["reason"] = "Ollama wasn't installed with Homebrew: download the latest version."
    return result


def start_update(client: OllamaClient) -> Iterator[dict]:
    """Run the update in a background thread and yield its progress as dicts.

    The thread carries on if the browser goes away, so brew is never killed halfway.
    Raises UpdateBusy if an update is already running.
    """
    if not _update_lock.acquire(blocking=False):
        raise UpdateBusy("An Ollama update is already running")
    events: queue.Queue = queue.Queue()

    def worker():
        try:
            _run_update(client, events.put)
        except Exception as e:  # noqa: BLE001 - report anything unexpected, never hang the page
            events.put({"error": f"Update failed: {e}"})
        finally:
            _update_lock.release()
            events.put(None)

    threading.Thread(target=worker, daemon=True).start()
    while (event := events.get()) is not None:
        yield event


def _run_update(client: OllamaClient, emit: Callable[[dict], None]) -> None:
    brew = find_brew()
    if not brew:
        emit({"error": "Homebrew not found"})
        return
    before = _running_version(client)
    installed = _installed_version(brew)
    emit({"status": "Running brew upgrade ollama (this can take a few minutes)..."})
    process = subprocess.Popen(
        [brew, "upgrade", "ollama"],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        env={**os.environ, **BREW_ENV},
    )
    for line in process.stdout:
        if line.strip():
            emit({"status": line.rstrip()})
    if process.wait() != 0:
        emit({"error": f"brew upgrade ollama failed (exit code {process.returncode})"})
        return
    if _installed_version(brew) == installed:
        emit(
            {
                "status": f"Already up to date (Ollama {before or installed}).",
                "done": True,
                "version": before,
            }
        )
        return

    if _service_running(brew):
        emit({"status": "Restarting the Ollama service..."})
        restart = _brew(brew, "services", "restart", "ollama")
        if restart.returncode != 0:
            emit({"error": f"Restart failed: {(restart.stderr or restart.stdout).strip()}"})
            return
    else:
        emit({"status": "Ollama isn't a brew service: restart it yourself to use the new version."})

    after = _wait_for_ollama(client, before)
    if after:
        emit({"status": f"Done. Ollama {after} is running.", "done": True, "version": after})
    else:
        emit({"error": "Ollama didn't come back after the update. Check `brew services list`."})


def _installed_version(brew: str) -> str | None:
    """`brew list --versions ollama` prints e.g. "ollama 0.16.2"."""
    parts = _brew(brew, "list", "--versions", "ollama").stdout.split()
    return parts[-1] if len(parts) > 1 else None


def _service_running(brew: str) -> bool:
    result = _brew(brew, "services", "info", "ollama", "--json")
    try:
        return result.returncode == 0 and bool(json.loads(result.stdout)[0].get("running"))
    except (ValueError, IndexError, AttributeError):
        return False


def _wait_for_ollama(client: OllamaClient, before: str | None) -> str | None:
    """Wait for Ollama to answer with a new version; settle for any answer at the deadline."""
    deadline = time.monotonic() + RESTART_WAIT_SECONDS
    version = None
    while time.monotonic() < deadline:
        version = _running_version(client)
        if version and version != before:
            return version
        time.sleep(1)
    return version
