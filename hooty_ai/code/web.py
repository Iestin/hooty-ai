"""The Code app (/code): start pipeline jobs, watch their logs, manage accounts and prompts."""

from __future__ import annotations

import json
import re
import subprocess
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from flask import Blueprint, Response, current_app, jsonify, render_template, request

from ..chat import error_response
from ..settings import Settings
from . import paths, platforms, requirements, reviews
from .jobs import JobRunner, JobStore
from .pipeline import CodeConfig, load_run_config
from .prompts import PromptContext

# A model name is passed as a command-line value, so it must not look like an option.
_MODEL_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:/-]{0,199}$")
PACKAGE_ROOT = Path(__file__).resolve().parents[2]  # the folder that contains hooty_ai/


@dataclass
class CodeService:
    """Everything the Code routes need, built once per app."""

    settings: Settings
    config: CodeConfig
    store: JobStore
    runner: JobRunner
    reviews: reviews.ReviewStore

    @property
    def projects_dir(self) -> Path:
        return Path(self.settings.get("code", "projects_dir")).expanduser()

    @property
    def prompt_context(self) -> PromptContext:
        return self.config.prompt_context


def create_code_service(settings: Settings) -> CodeService:
    data_dir = settings.data_dir.resolve() / "code"
    store = JobStore(data_dir / "runs")
    runner = JobRunner(store, cwd=PACKAGE_ROOT, tmux=paths.find_bin("tmux"))
    config = CodeConfig(data_dir, settings.get("ollama", "url"))
    return CodeService(settings, config, store, runner, reviews.ReviewStore(data_dir / "reviews"))


def service() -> CodeService:
    return current_app.extensions["hooty_code"]


code_app = Blueprint("code_app", __name__, url_prefix="/code")


def _sse(event: dict) -> str:
    return f"data: {json.dumps(event)}\n\n"


def _event_stream(events: Iterator[str]) -> Response:
    return Response(
        events,
        mimetype="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


def _body() -> dict:
    body = request.get_json(silent=True)
    return body if isinstance(body, dict) else {}


# ── Accounts and projects ────────────────────────────────────────────


def list_accounts(projects_dir: Path) -> list[str]:
    """Accounts are the folders in the projects folder ("personal" if there are none)."""
    if not projects_dir.is_dir():
        return ["personal"]
    found = sorted(p.name for p in projects_dir.iterdir() if p.is_dir() and is_name(p.name))
    return found or ["personal"]


def list_projects(projects_dir: Path, account: str) -> list[str]:
    folder = projects_dir / account
    if not folder.is_dir():
        return []
    return sorted(p.name for p in folder.iterdir() if p.is_dir() and is_name(p.name))


def is_name(name: str) -> bool:
    return paths.is_valid_name(name)


def _known_account(account: str) -> bool:
    return is_name(account) and account in list_accounts(service().projects_dir)


def code_project_dir(account: str, project: str) -> Path | None:
    """The folder of an existing project, or None if the names or folder aren't valid."""
    if not (_known_account(account) and is_name(project)):
        return None
    project_dir = service().projects_dir / account / project
    return project_dir if project_dir.is_dir() else None


@code_app.route("/")
def page():
    checks = requirements.check()
    ready = all(r.found for r in checks if r.required)
    return render_template(
        "code.html",
        section="code",
        requirements=checks,
        ready=ready,
        projects_dir=str(service().projects_dir),
    )


@code_app.route("/chat")
def chat_page():
    """Code's Chat tab: the Chat app's page in project mode (project chats and tools)."""
    return render_template("chat.html", section="code", code_mode=True)


@code_app.route("/api/requirements")
def get_requirements():
    return jsonify(requirements.as_dicts(requirements.check()))


@code_app.route("/api/accounts")
def get_accounts():
    accounts = list_accounts(service().projects_dir)
    return jsonify([{"name": a, "platform": platforms.detect_platform(a)} for a in accounts])


@code_app.route("/api/accounts/details")
def get_account_details():
    projects_dir = service().projects_dir
    return jsonify(
        [platforms.account_details(a, projects_dir) for a in list_accounts(projects_dir)]
    )


@code_app.route("/api/accounts/create", methods=["POST"])
def create_account():
    body = _body()
    name = str(body.get("name", "")).strip().lower()
    platform = str(body.get("platform", "github"))
    if not paths.is_valid_new_account(name):
        return error_response("Invalid account name (lowercase letters, numbers, hyphens only)")
    if platform not in platforms.PLATFORMS:
        return error_response("Unknown platform")
    platforms.create_account(name, platform, service().projects_dir)
    return jsonify(platforms.account_details(name, service().projects_dir))


@code_app.route("/api/accounts/<account>", methods=["DELETE"])
def remove_account(account: str):
    projects_dir = service().projects_dir
    if not is_name(account) or not (projects_dir / account).is_dir():
        return error_response("Account not found", 404)
    try:
        platforms.remove_account(account, projects_dir)
    except platforms.AccountInUseError as e:
        return error_response(str(e), 409)
    return jsonify({"ok": True})


@code_app.route("/api/accounts/<account>/auth/sc", methods=["POST"])
def save_login(account: str):
    if not _known_account(account):
        return error_response("Account not found", 404)
    body = _body()
    token = str(body.get("token", "")).strip()
    username = str(body.get("username", "")).strip()
    platform = str(body.get("platform", "")).strip()
    if not token:
        return error_response("Token is required")
    if platform not in platforms.PLATFORMS:
        return error_response("Unknown platform")
    if platform == "bitbucket" and not username:
        return error_response("Username is required for Bitbucket")
    if "\n" in token or "\n" in username:
        return error_response("Token and username must be on one line")
    try:
        platforms.save_source_control_login(account, platform, token, username)
    except platforms.LoginError as e:
        return error_response(str(e))
    return jsonify(platforms.account_details(account, service().projects_dir))


@code_app.route("/api/projects/<account>")
def get_projects(account: str):
    if not is_name(account):
        return error_response("Invalid account name")
    return jsonify(list_projects(service().projects_dir, account))


@code_app.route("/api/repos/<account>")
def get_repos(account: str):
    if not _known_account(account):
        return error_response("Account not found", 404)
    try:
        return jsonify(platforms.list_repos(account))
    except platforms.RepoListError as e:
        return error_response(str(e), 502)


@code_app.route("/api/run-config")
def get_run_config():
    return jsonify(load_run_config(service().config.run_config_path))


# ── Prompt context (Manage → Prompts) ────────────────────────────────


@code_app.route("/api/context")
def get_context():
    return jsonify(service().prompt_context.load())


@code_app.route("/api/context", methods=["POST"])
def save_context():
    return jsonify({"ok": True, **service().prompt_context.save(_body())})


@code_app.route("/api/context/reset", methods=["POST"])
def reset_context():
    return jsonify(service().prompt_context.reset(_body().get("section")))


# ── Jobs ─────────────────────────────────────────────────────────────


class JobRequestError(ValueError):
    pass


def _int_option(body: dict, key: str, default: int, low: int, high: int) -> int:
    try:
        value = int(body.get(key, default))
    except (TypeError, ValueError) as e:
        raise JobRequestError(f"{key} must be a whole number") from e
    if not low <= value <= high:
        raise JobRequestError(f"{key} must be between {low} and {high}")
    return value


def _model_option(body: dict, key: str, required: bool) -> str:
    value = str(body.get(key, "") or "").strip()
    if not value and not required:
        return ""
    if not _MODEL_NAME.match(value):
        raise JobRequestError(f"Choose a valid {key.replace('_', ' ')}")
    return value


def build_job(body: dict, svc: CodeService) -> tuple[list[str], dict]:
    """Check a New Job request and turn it into a `hooty-ai conduct` command line."""
    account = str(body.get("account", "")).strip()
    project = str(body.get("project", "")).strip()
    if not is_name(account) or account not in list_accounts(svc.projects_dir):
        raise JobRequestError("Choose an account")
    if not is_name(project):
        raise JobRequestError("Choose a project")
    project_dir = svc.projects_dir / account / project
    if not project_dir.is_dir():
        raise JobRequestError(f"Project folder not found: {project_dir}")

    mode = body.get("mode", "task")
    agents = _int_option(body, "agents", 2, 1, 8)
    agent_timeout = _int_option(body, "agent_timeout", 300, 30, 3600)
    no_pr = bool(body.get("no_pr"))
    no_claude = bool(body.get("no_claude"))
    senior_model = _model_option(body, "senior_model", required=no_claude)
    model = ""

    if mode == "plan":
        feature = str(body.get("plan_prompt", "")).strip()
        output = body.get("plan_output", "github")
        if not feature:
            raise JobRequestError("Describe the feature to plan")
        if output not in ("github", "tasks", "both"):
            raise JobRequestError("Unknown plan output")
        source = f"{output}-plan:{feature}"
        summary = f"plan: {feature[:80]}"
        agents, no_pr = 1, False  # plan mode runs no agents and always opens a PR
    elif mode == "task":
        model = _model_option(body, "model", required=True)
        source_type = body.get("source_type", "prompt")
        if source_type == "prompt":
            prompt = str(body.get("prompt", "")).strip()
            if not prompt:
                raise JobRequestError("Prompt is required")
            source, summary = f"prompt:{prompt}", f"prompt: {prompt[:80]}"
        elif source_type == "file":
            task_file = str(body.get("task_file", "")).strip()
            try:
                resolved = paths.resolve_inside(project_dir, task_file)
            except paths.UnsafePathError as e:
                raise JobRequestError("The task file must be inside the project") from e
            if not resolved.is_file():
                raise JobRequestError(f"Task file not found: {task_file}")
            source, summary = f"file:{resolved}", f"file: {task_file}"
        elif source_type == "github":
            issue = str(body.get("issue_number", "") or "").strip()
            if issue and not (issue.isdigit() and int(issue) > 0):
                raise JobRequestError("Issue number must be a positive whole number")
            source = f"github:{int(issue)}" if issue else "github"
            summary = f"issue #{int(issue)}" if issue else "next open issue"
        else:
            raise JobRequestError("Unknown task source")
    else:
        raise JobRequestError("Unknown mode")

    cmd = [
        "env",
        f"HOOTY_DATA_DIR={svc.settings.data_dir.resolve()}",
        f"OLLAMA_BASE={svc.config.ollama_url}",  # the URL this server uses, even if set by env
        "PYTHONUNBUFFERED=1",
        sys.executable,
        "-m",
        "hooty_ai",
        "conduct",
        "--source",
        source,
        "--project-dir",
        str(project_dir),
        "--account",
        account,
        "--agents",
        str(agents),
        "--agent-timeout",
        str(agent_timeout),
        "--senior-model",
        senior_model,
    ]
    if model:
        cmd += ["--model", model]
    cmd += [flag for flag, on in (("--dry-run", body.get("dry_run")), ("--no-pr", no_pr)) if on]
    if no_claude:
        cmd.append("--no-claude")
    details = {"project": project, "account": account, "mode": mode, "source_summary": summary}
    return cmd, details


@code_app.route("/api/jobs")
def list_jobs():
    return jsonify(service().runner.jobs())


@code_app.route("/api/jobs", methods=["POST"])
def start_job():
    svc = service()
    body = _body()
    try:
        cmd, details = build_job(body, svc)
    except JobRequestError as e:
        return error_response(str(e))
    if not body.get("no_claude") and not paths.find_bin("claude"):
        return error_response("Claude Code isn't installed. See the setup steps on the Code page.")
    job = svc.runner.start(cmd, **details)
    if job["status"] == "error":
        return error_response(f"Could not start the job: {job.get('error', '')}", 500)
    return jsonify(job)


def _job_or_404(job_id: str) -> dict | Response:
    job = service().runner.get(job_id)
    return job if job else error_response("Job not found", 404)


@code_app.route("/api/jobs/<job_id>")
def get_job(job_id: str):
    job = _job_or_404(job_id)
    return job if isinstance(job, Response) else jsonify(job)


@code_app.route("/api/jobs/<job_id>", methods=["DELETE"])
def delete_job(job_id: str):
    job = _job_or_404(job_id)
    if isinstance(job, Response):
        return job
    if job["status"] == "running":
        return error_response("Stop the job before removing it")
    service().store.delete(job_id)
    return jsonify({"ok": True})


@code_app.route("/api/jobs/<job_id>/log")
def get_job_log(job_id: str):
    job = _job_or_404(job_id)
    if isinstance(job, Response):
        return job
    text = service().store.read_log(job_id) or ""
    lines = [line for line in text.splitlines() if not line.startswith("__ORCH_DONE__")]
    return Response("\n".join(lines), mimetype="text/plain")


@code_app.route("/api/jobs/<job_id>/stream")
def stream_job(job_id: str):
    job = _job_or_404(job_id)
    if isinstance(job, Response):
        return job
    runner = service().runner

    def events() -> Iterator[str]:
        for item in runner.follow(job_id):
            if item is None:
                yield ": keep-alive\n\n"  # an SSE comment: ignored by the page
            elif isinstance(item, int):
                yield _sse({"done": True, "exit_code": item})
            else:
                yield _sse({"line": item})

    return _event_stream(events())


@code_app.route("/api/jobs/<job_id>/stop", methods=["POST"])
def stop_job(job_id: str):
    job = _job_or_404(job_id)
    if isinstance(job, Response):
        return job
    if not service().runner.stop(job):
        return error_response("Job is not running")
    return jsonify({"ok": True})


@code_app.route("/api/jobs/<job_id>/retry", methods=["POST"])
def retry_job(job_id: str):
    job = _job_or_404(job_id)
    if isinstance(job, Response):
        return job
    if job["status"] == "running":
        return error_response("Job is still running")
    if not isinstance(job.get("cmd"), list) or not job["cmd"]:
        return error_response("This job has no command to retry")
    return jsonify(service().runner.retry(job))


# ── New and cloned projects ──────────────────────────────────────────


def _run_lines(cmd: list[str], cwd: Path | None = None, scrub: str | None = None):
    """Run a command, yielding its output lines and finally its exit code (an int)."""
    try:
        process = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            cwd=cwd or Path.home(),
        )
    except OSError as e:
        yield f"ERROR: could not run {cmd[0]}: {e}"
        yield 127
        return
    assert process.stdout is not None
    for line in process.stdout:
        line = line.rstrip()
        yield line.replace(scrub, "***") if scrub else line
    yield process.wait()


def _stream_steps(cmd: list[str], cwd: Path | None = None, scrub: str | None = None):
    """SSE events for a command's output. Returns its exit code (use with `yield from`)."""
    code = 1
    for item in _run_lines(cmd, cwd, scrub):
        if isinstance(item, int):
            code = item
        else:
            yield _sse({"line": item})
    return code


def _docker_gh(account: str, platform: str, *args: str, volumes: tuple[str, ...] = ()) -> list[str]:
    """A gh/glab command run in the claude-base image with the account's credentials."""
    extra = [arg for volume in volumes for arg in ("-v", volume)]
    return [
        paths.command("docker"),
        "run",
        "--rm",
        *platforms.credential_mount(account, platform),
        *extra,
        platforms.DOCKER_IMAGE,
        *args,
    ]


@code_app.route("/api/projects/create", methods=["POST"])
def create_project():
    body = _body()
    name = str(body.get("name", "")).strip()
    account = str(body.get("account", "")).strip()
    if not is_name(name):
        return error_response("Use a project name with letters, numbers, dots, - or _")
    if not _known_account(account):
        return error_response("Choose an account")
    project_dir = service().projects_dir / account / name
    if project_dir.exists() and any(project_dir.iterdir()):
        return error_response(f"{project_dir} already exists and isn't empty")
    return _event_stream(_create_project_steps(name, account, project_dir))


def _create_project_steps(name: str, account: str, project_dir: Path) -> Iterator[str]:
    yield _sse({"line": f"Creating project '{name}' ({account})..."})
    project_dir.mkdir(parents=True, exist_ok=True)
    yield _sse({"line": f"✓ Created {project_dir}"})
    if (yield from _stream_steps(["git", "init", "-b", "main"], cwd=project_dir)) != 0:
        yield _sse({"line": "ERROR: git init failed"})
        yield _sse({"done": True, "ok": False})
        return
    # A local identity, so the first commit works even without a global git config.
    subprocess.run(["git", "config", "user.name", "CodeConductor"], cwd=project_dir)
    subprocess.run(
        ["git", "config", "user.email", "code-conductor@ai-server.local"], cwd=project_dir
    )
    (project_dir / "README.md").write_text(f"# {name}\n")
    yield from _stream_steps(["git", "add", "."], cwd=project_dir)
    yield from _stream_steps(["git", "commit", "-m", "init"], cwd=project_dir)

    platform = platforms.detect_platform(account)
    if platform in ("github", "gitlab"):
        label, host = ("GitHub", "github.com") if platform == "github" else ("GitLab", "gitlab.com")
        tool = "gh" if platform == "github" else "glab"
        yield _sse({"line": f"Creating {label} repo '{name}' (private)..."})
        user_args = (
            ["gh", "api", "user", "--jq", ".login"]
            if platform == "github"
            else ["glab", "api", "user", "--field", "login"]
        )
        try:
            user = subprocess.run(
                _docker_gh(account, platform, *user_args), capture_output=True, text=True
            ).stdout.strip()
        except OSError as e:
            yield _sse({"line": f"WARNING: could not run Docker: {e}"})
            user = ""
        create_args = [tool, "repo", "create", name, "--private"]
        if platform == "github":
            create_args.append("--confirm")
        if (yield from _stream_steps(_docker_gh(account, platform, *create_args))) != 0:
            yield _sse(
                {
                    "line": f"WARNING: {tool} repo create failed — the repo may already exist "
                    f"or {tool} needs signing in"
                }
            )
        if user:
            remote = f"https://{host}/{user}/{name}.git"
            yield from _stream_steps(["git", "remote", "add", "origin", remote], cwd=project_dir)
            yield from _stream_steps(["git", "push", "-u", "origin", "main"], cwd=project_dir)
            yield _sse({"line": f"✓ Remote: {remote}"})
    else:
        yield _sse(
            {"line": "Note: Bitbucket repo creation isn't automated. Create the repo, then run:"}
        )
        yield _sse({"line": f"  git remote add origin https://bitbucket.org/YOUR_ORG/{name}.git"})
        yield _sse({"line": "  git push -u origin main"})
    yield _sse({"line": f"✓ Done — project ready at {project_dir}"})
    yield _sse({"done": True, "ok": True})


@code_app.route("/api/projects/clone", methods=["POST"])
def clone_project():
    body = _body()
    account = str(body.get("account", "")).strip()
    repo = str(body.get("repo", "")).strip()
    if not _known_account(account):
        return error_response("Choose an account")
    if not platforms.is_valid_repo(repo) or not is_name(repo.split("/")[-1]):
        return error_response("Choose a repo (owner/name)")
    # Streamed after this request's app context ends, so look up the folder now.
    return _event_stream(_clone_steps(account, repo, service().projects_dir / account))


def _clone_steps(account: str, repo: str, account_dir: Path) -> Iterator[str]:
    name = repo.split("/")[-1]
    project_dir = account_dir / name
    account_dir.mkdir(parents=True, exist_ok=True)
    yield _sse({"line": f"Cloning '{repo}'..."})
    if project_dir.is_dir() and any(project_dir.iterdir()):
        yield _sse({"line": f"WARNING: {project_dir} already exists and isn't empty."})
        yield _sse({"line": f"✓ Using existing directory at {project_dir}"})
        yield _sse({"done": True, "ok": True})
        return

    platform = platforms.detect_platform(account)
    scrub = None
    if platform in ("github", "gitlab"):
        tool = "gh" if platform == "github" else "glab"
        cmd = _docker_gh(
            account,
            platform,
            *(tool, "repo", "clone", repo, f"/workspace/{name}"),
            volumes=(f"{account_dir}:/workspace",),
        )
    else:
        username, password = platforms.bitbucket_credentials(account)
        if not username or not password:
            yield _sse({"line": "ERROR: Could not read Bitbucket credentials"})
            yield _sse({"done": True, "ok": False})
            return
        url = f"https://{username}:{password}@bitbucket.org/{repo}.git"
        cmd, scrub = ["git", "clone", url, str(project_dir)], password
    code = yield from _stream_steps(cmd, scrub=scrub)
    if code == 0:
        yield _sse({"line": f"✓ Cloned to {project_dir}"})
    else:
        yield _sse({"line": f"ERROR: Clone failed (exit {code})"})
    yield _sse({"done": True, "ok": code == 0})


# ── Pull request reviews ─────────────────────────────────────────────


def _review_project(account: str, project: str) -> Path | Response:
    """The project folder for a review route, or an error response."""
    if not _known_account(account):
        return error_response("Account not found", 404)
    if not is_name(project):
        return error_response("Invalid project name")
    project_dir = service().projects_dir / account / project
    if not project_dir.is_dir():
        return error_response("Project not found", 404)
    return project_dir


def _pr_number(number: int) -> Response | None:
    return None if 0 < number < 2**31 else error_response("Invalid pull request number")


def _stream_events(events: Iterator[dict | None]) -> Iterator[str]:
    for event in events:
        yield ": keep-alive\n\n" if event is None else _sse(event)


@code_app.route("/api/prs/<account>/<project>")
def list_prs(account: str, project: str):
    project_dir = _review_project(account, project)
    if isinstance(project_dir, Response):
        return project_dir
    try:
        return jsonify(platforms.list_pull_requests(account, project_dir))
    except platforms.PullRequestError as e:
        return error_response(e.message, e.status)


@code_app.route("/api/prs/<account>/<project>/<int:number>")
def get_pr(account: str, project: str, number: int):
    project_dir = _review_project(account, project)
    if isinstance(project_dir, Response):
        return project_dir
    if bad := _pr_number(number):
        return bad
    try:
        return jsonify(platforms.get_pull_request(account, project_dir, number))
    except platforms.PullRequestError as e:
        return error_response(e.message, e.status)


def _claude_missing() -> Response | None:
    if paths.find_bin("claude"):
        return None
    return error_response("Claude Code isn't installed. See the setup steps on the Code page.")


@code_app.route("/api/prs/<account>/<project>/<int:number>/review", methods=["POST"])
def review_pr(account: str, project: str, number: int):
    """Stream Claude's review of the PR (fetched here, not taken from the request)."""
    project_dir = _review_project(account, project)
    if isinstance(project_dir, Response):
        return project_dir
    if bad := _pr_number(number) or _claude_missing():
        return bad
    try:
        instructions = reviews.clean_text(
            _body().get("instructions"), reviews.MAX_INSTRUCTIONS, "instructions"
        )
        pr = platforms.get_pull_request(account, project_dir, number)
    except reviews.ReviewRequestError as e:
        return error_response(str(e))
    except platforms.PullRequestError as e:
        return error_response(e.message, e.status)
    prompt = reviews.review_prompt(pr, instructions, reviews.project_context(project_dir))
    return _event_stream(_stream_events(reviews.stream_review(prompt, project_dir, account)))


@code_app.route("/api/prs/<account>/<project>/<int:number>/fix", methods=["POST"])
def fix_pr(account: str, project: str, number: int):
    """Stream Claude fixing the review feedback on the PR branch, then push it."""
    project_dir = _review_project(account, project)
    if isinstance(project_dir, Response):
        return project_dir
    if bad := _pr_number(number) or _claude_missing():
        return bad
    body = _body()
    try:
        review_text = reviews.clean_text(
            body.get("review_text"), reviews.MAX_REVIEW_TEXT, "review_text"
        )
        comments = reviews.clean_comments(body.get("comments"))
    except reviews.ReviewRequestError as e:
        return error_response(str(e))
    if not review_text and not comments:
        return error_response("No feedback to address")
    try:
        pr = platforms.get_pull_request(account, project_dir, number)
    except platforms.PullRequestError as e:
        return error_response(e.message, e.status)
    prompt = reviews.fix_prompt(pr, review_text, comments, reviews.project_context(project_dir))
    return _event_stream(_stream_events(reviews.stream_fix(account, project_dir, pr, prompt)))


@code_app.route("/api/prs/<account>/<project>/<int:number>/submit", methods=["POST"])
def submit_pr_review(account: str, project: str, number: int):
    project_dir = _review_project(account, project)
    if isinstance(project_dir, Response):
        return project_dir
    if bad := _pr_number(number):
        return bad
    body = _body()
    event = str(body.get("event", "COMMENT"))
    if event not in platforms.REVIEW_EVENTS:
        return error_response("Unknown review type")
    try:
        comment = reviews.clean_text(body.get("comment"), reviews.MAX_REVIEW_TEXT, "comment")
    except reviews.ReviewRequestError as e:
        return error_response(str(e))
    if not comment:
        return error_response("Write the review first")
    try:
        note = platforms.submit_review(account, project_dir, number, comment, event)
    except platforms.PullRequestError as e:
        return error_response(e.message, e.status)
    return jsonify({"ok": True, "note": note})


@code_app.route("/api/prs/<account>/<project>/<int:number>/merge", methods=["POST"])
def merge_pr(account: str, project: str, number: int):
    project_dir = _review_project(account, project)
    if isinstance(project_dir, Response):
        return project_dir
    if bad := _pr_number(number):
        return bad
    body = _body()
    method = str(body.get("method", "merge"))
    if method not in platforms.MERGE_METHODS:
        return error_response("Choose merge, squash, or rebase")
    delete_branch = body.get("delete_branch", True)
    if not isinstance(delete_branch, bool):
        return error_response("delete_branch must be true or false")
    try:
        platforms.merge_pull_request(account, project_dir, number, method, delete_branch)
    except platforms.PullRequestError as e:
        return error_response(e.message, e.status)
    return jsonify({"ok": True})


@code_app.route("/api/prs/<account>/<project>/<int:number>/review-data")
def get_review_data(account: str, project: str, number: int):
    if not _known_account(account) or not is_name(project):
        return error_response("Project not found", 404)
    if bad := _pr_number(number):
        return bad
    return jsonify(service().reviews.load(account, project, number))


@code_app.route("/api/prs/<account>/<project>/<int:number>/review-data", methods=["PUT"])
def save_review_data(account: str, project: str, number: int):
    if not _known_account(account) or not is_name(project):
        return error_response("Project not found", 404)
    if bad := _pr_number(number):
        return bad
    try:
        return jsonify(service().reviews.save(account, project, number, _body()))
    except reviews.ReviewRequestError as e:
        return error_response(str(e))
