"""Code jobs: stored on disk, run in the background, followed live."""

import time

import pytest

from hooty_ai.code.jobs import DONE_MARKER, JobRunner, JobStore, is_valid_job_id


@pytest.fixture
def runner(tmp_path) -> JobRunner:
    # No tmux: jobs run as background processes, which tests can run without a terminal.
    return JobRunner(JobStore(tmp_path / "runs"), cwd=tmp_path, tmux=None)


def wait_until_finished(runner: JobRunner, job_id: str, timeout: float = 10) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        job = runner.get(job_id)
        if job["status"] != "running":
            return job
        time.sleep(0.05)
    raise AssertionError("job did not finish")


def test_job_ids():
    assert is_valid_job_id(JobStore.new_id())
    for bad in ("../x", "20250101-120000-abc", "20250101-120000-abcd.json", ""):
        assert not is_valid_job_id(bad)


def test_store_ignores_unsafe_ids(tmp_path):
    store = JobStore(tmp_path / "runs")
    (tmp_path / "secret.json").write_text("{}")
    assert store.get("../secret") is None
    assert store.delete("../secret") is False
    assert store.read_log("../secret") is None
    assert (tmp_path / "secret.json").exists()
    with pytest.raises(ValueError):
        store.save({"id": "../x"})


def test_job_runs_and_records_exit_code(runner):
    job = runner.start(["bash", "-c", "echo hello; echo there; exit 3"], project="p")
    assert job["status"] == "running"
    assert job["project"] == "p"
    finished = wait_until_finished(runner, job["id"])
    assert finished["status"] == "error"
    assert finished["exit_code"] == 3
    log = runner.store.read_log(job["id"])
    assert "hello\nthere\n" in log
    assert f"{DONE_MARKER}3" in log


def test_success_is_read_from_the_log_even_if_nobody_watched(runner):
    job = runner.start(["echo", "ok"])
    assert wait_until_finished(runner, job["id"])["status"] == "done"
    assert [j["status"] for j in runner.jobs()] == ["done"]


def test_follow_streams_lines_then_exit_code(runner):
    job = runner.start(["bash", "-c", "echo one; sleep 0.3; echo two"])
    items = list(runner.follow(job["id"], poll=0.05))
    assert items == ["one", "two", 0]
    assert runner.get(job["id"])["status"] == "done"


def test_follow_sends_heartbeats_while_quiet(runner):
    job = runner.start(["bash", "-c", "sleep 0.5; echo done"])
    items = list(runner.follow(job["id"], poll=0.05, heartbeat=0.2))
    assert None in items
    assert items[-2:] == ["done", 0]


def test_stop_ends_the_job(runner):
    job = runner.start(["sleep", "30"])
    assert runner.stop(job)
    stopped = runner.get(job["id"])
    assert stopped["status"] == "error"
    assert stopped["exit_code"] == 130
    assert not runner.is_running(stopped)
    assert runner.stop(stopped) is False  # already stopped


def test_retry_runs_the_same_command(runner):
    first = runner.start(["echo", "again"], project="p", account="a")
    wait_until_finished(runner, first["id"])
    second = runner.retry(runner.get(first["id"]))
    assert second["id"] != first["id"]
    assert second["retried_from"] == first["id"]
    assert (second["cmd"], second["project"], second["account"]) == (["echo", "again"], "p", "a")
    wait_until_finished(runner, second["id"])
    assert "again" in runner.store.read_log(second["id"])


def test_delete_removes_metadata_and_log(runner):
    job = runner.start(["echo", "bye"])
    wait_until_finished(runner, job["id"])
    assert runner.store.delete(job["id"])
    assert runner.store.get(job["id"]) is None
    assert not runner.store.log_path(job["id"]).exists()


def test_a_job_that_vanished_without_an_exit_code_is_an_error(runner):
    job = runner.start(["echo", "x"])
    wait_until_finished(runner, job["id"])
    # Simulate a crash: the process is gone and the log has no exit code.
    runner.store.log_path(job["id"]).write_text("partial\n")
    runner.store.update(job["id"], status="running", pid=2**22 + 12345)
    assert runner.get(job["id"])["status"] == "error"


def test_tmux_jobs_use_tmux(tmp_path, monkeypatch):
    calls = []

    def fake_run(cmd, **kwargs):
        calls.append(cmd)

        class Result:
            returncode = 0
            stderr = ""

        return Result()

    monkeypatch.setattr("hooty_ai.code.jobs.subprocess.run", fake_run)
    runner = JobRunner(JobStore(tmp_path / "runs"), cwd=tmp_path, tmux="/usr/bin/tmux")
    job = runner.start(["echo", "hi"])
    assert job["runner"] == "tmux"
    assert calls[0][:5] == ["/usr/bin/tmux", "new-session", "-d", "-s", f"hooty-code-{job['id']}"]
    assert runner.is_running(job)  # has-session succeeded
