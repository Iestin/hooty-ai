"""Updating a Homebrew install of Ollama from the Manage page."""

from __future__ import annotations

import io
import json
import subprocess

import pytest

from hooty_ai import ollama_update
from hooty_ai.ollama import OllamaClient

BREW_INFO = json.dumps({"formulae": [{"versions": {"stable": "0.40.21"}}]})


class FakeBrew:
    """Stands in for the brew CLI. `upgrade` bumps the installed version unless `noop`."""

    def __init__(self, ollama, installed="0.16.2", latest="0.40.21", service_running=True):
        self.ollama = ollama
        self.installed = installed
        self.latest = latest
        self.service_running = service_running
        self.upgrade_exit = 0
        self.calls: list[tuple[str, ...]] = []

    def run(self, brew, *args, timeout=60):
        self.calls.append(args)
        out, code = "", 0
        if args[:2] == ("list", "--versions"):
            out = f"ollama {self.installed}\n" if self.installed else ""
            code = 0 if self.installed else 1
        elif args[0] == "info":
            out = BREW_INFO
        elif args[:2] == ("services", "info"):
            out = json.dumps([{"running": self.service_running}])
        elif args[:2] == ("services", "restart"):
            self.ollama.version = self.installed
        return subprocess.CompletedProcess(args, code, stdout=out, stderr="")

    def popen(self, argv, **kwargs):
        self.calls.append(tuple(argv[1:]))
        brew = self

        class Process:
            stdout = io.StringIO("==> Upgrading ollama\n")
            returncode = brew.upgrade_exit

            def wait(self):
                if brew.upgrade_exit == 0:
                    brew.installed = brew.latest
                return brew.upgrade_exit

        return Process()


@pytest.fixture
def local_client(ollama):
    return OllamaClient("http://localhost:11434", transport=ollama.transport())


@pytest.fixture
def brew(monkeypatch, ollama):
    fake = FakeBrew(ollama)
    monkeypatch.setattr(ollama_update, "find_brew", lambda: "/opt/homebrew/bin/brew")
    monkeypatch.setattr(ollama_update, "_brew", fake.run)
    monkeypatch.setattr(ollama_update.subprocess, "Popen", fake.popen)
    monkeypatch.setattr(ollama_update, "RESTART_WAIT_SECONDS", 2)
    return fake


def test_status_reports_brew_install(local_client, brew):
    status = ollama_update.status(local_client)
    assert status["version"] == "0.16.2"
    assert status["latest"] == "0.40.21"
    assert status["method"] == "brew"
    assert status["can_update"] is True


def test_status_refuses_remote_ollama(ollama, brew):
    remote = OllamaClient("http://192.168.1.50:11434", transport=ollama.transport())
    status = ollama_update.status(remote)
    assert status["can_update"] is False
    assert "another machine" in status["reason"]


def test_status_without_brew_install(local_client, brew, monkeypatch):
    brew.installed = None
    monkeypatch.setattr(ollama_update.Path, "exists", lambda self: False)
    status = ollama_update.status(local_client)
    assert status["can_update"] is False
    assert status["download_url"].startswith("https://ollama.com")


def test_update_upgrades_and_restarts(local_client, brew):
    events = list(ollama_update.start_update(local_client))
    assert ("upgrade", "ollama") in brew.calls
    assert ("services", "restart", "ollama") in brew.calls
    assert events[-1] == {
        "status": "Done. Ollama 0.40.21 is running.",
        "done": True,
        "version": "0.40.21",
    }


def test_update_already_current_skips_restart(local_client, brew):
    brew.latest = brew.installed
    events = list(ollama_update.start_update(local_client))
    assert ("services", "restart", "ollama") not in brew.calls
    assert events[-1]["done"] is True
    assert "Already up to date" in events[-1]["status"]


def test_update_reports_brew_failure(local_client, brew):
    brew.upgrade_exit = 1
    events = list(ollama_update.start_update(local_client))
    assert "error" in events[-1]
    assert ("services", "restart", "ollama") not in brew.calls


def test_second_update_is_refused_while_one_runs(local_client, brew):
    ollama_update._update_lock.acquire()
    try:
        with pytest.raises(ollama_update.UpdateBusy):
            next(ollama_update.start_update(local_client))
    finally:
        ollama_update._update_lock.release()


def test_update_route_refuses_remote_ollama(client):
    # The test app's Ollama is http://ollama.test, not this machine.
    response = client.post("/api/ollama/update")
    assert response.status_code == 400


def test_update_routes_need_login(app):
    anonymous = app.test_client()
    assert anonymous.get("/api/ollama/update").status_code == 401
    assert anonymous.post("/api/ollama/update").status_code == 401
