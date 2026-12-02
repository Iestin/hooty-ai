"""GitHub, GitLab, and Bitbucket: detection, issues, pull requests, repos, and logins.

gh and glab run inside the `claude-base` Docker image with the account's credentials
mounted, as in Code Conductor. Bitbucket has no CLI, so it uses git and its REST API.
"""

from __future__ import annotations

import base64
import json
import os
import re
import shlex
import shutil
import string
import subprocess
from pathlib import Path

import httpx

from . import paths
from .console import BLUE, GREEN, RED, YELLOW, fail, log

PLATFORMS = ("github", "gitlab", "bitbucket")
DOCKER_IMAGE = "claude-base"
HTTP_TIMEOUT = 10


def detect_platform(account: str) -> str:
    """'github', 'gitlab', or 'bitbucket', from the account's credential folders.

    A `.platform` file (written when the account is created in the UI) wins; otherwise
    gh's hosts.yml means GitHub, glab's config.yml means GitLab, and anything else Bitbucket.
    """
    marker = paths.gh_dir(account) / ".platform"
    if marker.exists():
        chosen = marker.read_text().strip()
        if chosen in PLATFORMS:
            return chosen
    if (paths.gh_dir(account) / "hosts.yml").exists():
        return "github"
    if (paths.glab_dir(account) / "config.yml").exists():
        return "gitlab"
    return "bitbucket"


def credential_mount(account: str, platform: str) -> list[str]:
    if platform == "gitlab":
        return ["-v", f"{paths.glab_dir(account)}:/root/.config/glab-cli:ro"]
    return ["-v", f"{paths.gh_dir(account)}:/root/.config/gh:ro"]


def docker_run(account: str, project_dir: Path, sh_cmd: str) -> subprocess.CompletedProcess:
    """Run a shell command in claude-base with the account's credentials and the project."""
    platform = detect_platform(account)
    safe_git = "git config --global --add safe.directory /workspace && "
    return subprocess.run(
        [
            paths.command("docker"),
            "run",
            "--rm",
            *credential_mount(account, platform),
            "-v",
            f"{project_dir}:/workspace",
            "-w",
            "/workspace",
            DOCKER_IMAGE,
            "sh",
            "-c",
            safe_git + sh_cmd,
        ],
        capture_output=True,
        text=True,
    )


# ── Cloning ──────────────────────────────────────────────────────────

_REPO = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]*/[A-Za-z0-9_.][A-Za-z0-9_.-]*$")


def is_valid_repo(repo: str) -> bool:
    """True for an `owner/name` repo with no path tricks."""
    return bool(_REPO.match(repo)) and ".." not in repo


def ensure_repo_cloned(project_dir: Path, repo: str | None, account: str) -> None:
    """Clone `repo` (owner/name) into project_dir unless it's already a git repo."""
    if (project_dir / ".git").exists():
        log(f"  ✓ Repo already cloned at {project_dir}", GREEN)
        return
    if not repo:
        if project_dir.exists() and any(project_dir.iterdir()):
            log(f"  ⚠ {project_dir} exists but is not a git repo. Proceeding anyway.", YELLOW)
            return
        raise fail(
            "--project-dir does not exist and --repo was not provided.",
            "Either clone the repo manually, or pass --repo owner/repo-name",
        )
    if not is_valid_repo(repo):
        raise fail(f"--repo must be in owner/repo format, got: {repo!r}")

    platform = detect_platform(account)
    project_dir.parent.mkdir(parents=True, exist_ok=True)
    log(f"  Cloning {repo} → {project_dir} ...", BLUE)
    if platform == "github":
        cmd = [paths.command("gh"), "repo", "clone", repo, str(project_dir)]
    elif platform == "gitlab":
        cmd = [paths.command("glab"), "repo", "clone", repo, str(project_dir)]
    else:  # Bitbucket relies on the git credential store configured on the host
        cmd = ["git", "clone", f"https://bitbucket.org/{repo}.git", str(project_dir)]
    result = subprocess.run(cmd, capture_output=True, text=True, env=paths.build_env(account))
    if result.returncode != 0:
        log(result.stderr, YELLOW)
        raise fail(f"Failed to clone {repo}")
    log(f"  ✓ Cloned {repo}", GREEN)


# ── Issues ───────────────────────────────────────────────────────────


def normalize_issue(raw: dict, platform: str) -> dict:
    """gh or glab issue JSON -> {number, title, body, url}."""
    if platform == "gitlab":
        return {
            "number": raw.get("iid", raw.get("number")),
            "title": raw.get("title", ""),
            "body": raw.get("description", "") or "",
            "url": raw.get("web_url", raw.get("url", "")),
        }
    return {
        "number": raw.get("number"),
        "title": raw.get("title", ""),
        "body": raw.get("body", "") or "",
        "url": raw.get("url", ""),
    }


def normalize_title(title: str) -> str:
    """Lowercase, no punctuation, single spaces: for spotting duplicate issues."""
    stripped = title.lower().translate(str.maketrans("", "", string.punctuation))
    return " ".join(stripped.split())


def mark_issue_in_progress(account: str, project_dir: Path, number: int) -> None:
    platform = detect_platform(account)
    message = shlex.quote("🤖 Code Conductor picked up this issue. Work in progress.")
    if platform == "github":
        docker_run(
            account,
            project_dir,
            "gh label create in-progress --description 'Work in progress' --color FBCA04 "
            "2>/dev/null || true",
        )
        docker_run(account, project_dir, f"gh issue edit {number} --add-label in-progress")
        docker_run(account, project_dir, f"gh issue comment {number} --body {message}")
    elif platform == "gitlab":
        docker_run(
            account,
            project_dir,
            "glab label create in-progress --description 'Work in progress' --color FBCA04 "
            "2>/dev/null || true",
        )
        docker_run(account, project_dir, f"glab issue update {number} --label in-progress")
        docker_run(account, project_dir, f"glab issue note create {number} --message {message}")
    # Bitbucket has no issue CLI, so there's nothing to mark.


def close_issue(account: str, project_dir: Path, number: int, branch_name: str) -> None:
    platform = detect_platform(account)
    message = shlex.quote(
        f"🤖 Code Conductor completed work on this issue. Branch: `{branch_name}`"
    )
    if platform == "github":
        docker_run(account, project_dir, f"gh issue comment {number} --body {message}")
        docker_run(
            account,
            project_dir,
            f"gh issue edit {number} --remove-label in-progress 2>/dev/null || true",
        )
        docker_run(account, project_dir, f"gh issue close {number}")
    elif platform == "gitlab":
        docker_run(account, project_dir, f"glab issue note create {number} --message {message}")
        docker_run(account, project_dir, f"glab issue close {number}")


def fetch_issue(account: str, project_dir: Path, number: int) -> dict:
    platform = detect_platform(account)
    if platform == "github":
        cmd = f"gh issue view {number} --json number,title,body,url"
    else:
        cmd = f"glab issue view {number} --output json"
    result = docker_run(account, project_dir, cmd)
    if result.returncode != 0:
        raise fail(f"Could not fetch issue #{number}.")
    try:
        return normalize_issue(json.loads(result.stdout.strip()), platform)
    except json.JSONDecodeError as e:
        raise fail(f"Could not parse issue #{number}: {e}") from e


def fetch_next_issue(account: str, project_dir: Path) -> dict:
    platform = detect_platform(account)
    if platform == "github":
        cmd = "gh issue list --state open --limit 1 --json number,title,body,url --jq '.[0]'"
    else:  # glab prints a JSON array; take the first element
        cmd = (
            "glab issue list --state opened --per-page 1 --output json "
            '| python3 -c "import json,sys; d=json.load(sys.stdin); '
            'print(json.dumps(d[0] if d else {}))"'
        )
    result = docker_run(account, project_dir, cmd)
    output = result.stdout.strip()
    if result.returncode != 0 or output in ("", "{}", "null"):
        log(result.stderr, YELLOW)
        raise fail(f"Could not fetch {platform.capitalize()} issues.")
    try:
        return normalize_issue(json.loads(output), platform)
    except json.JSONDecodeError as e:
        raise fail("Could not parse issue response.") from e


def create_or_update_issues(
    issues: list[dict], account: str, project_dir: Path, label: str
) -> list[int]:
    """Create each issue, or update an existing one with a matching title. Returns numbers."""
    platform = detect_platform(account)
    quoted_label = shlex.quote(label)
    if platform == "github":
        docker_run(
            account,
            project_dir,
            f"gh label create {quoted_label} --description 'Created by Code Conductor' "
            "--color 0366d6 2>/dev/null || true",
        )
        list_cmd = f"gh issue list --label {quoted_label} --state all --json number,title,state"
    elif platform == "gitlab":
        docker_run(
            account,
            project_dir,
            f"glab label create {quoted_label} --description 'Created by Code Conductor' "
            "--color 0366d6 2>/dev/null || true",
        )
        list_cmd = (
            f"glab issue list --label {quoted_label} --output json "
            '| python3 -c "import json,sys; d=json.load(sys.stdin); '
            "print(json.dumps([{'number': i.get('iid'), 'title': i.get('title'), "
            "'state': i.get('state','opened')} for i in d]))\""
        )
    else:
        log("  Note: Bitbucket has no issue CLI — skipping issue creation.", YELLOW)
        return []

    existing: dict[str, int] = {}  # normalized title -> number
    listed = docker_run(account, project_dir, list_cmd)
    if listed.returncode == 0 and listed.stdout.strip():
        try:
            for item in json.loads(listed.stdout.strip()):
                existing[normalize_title(item.get("title", ""))] = item["number"]
        except (json.JSONDecodeError, KeyError, TypeError):
            pass  # no duplicate detection, but issues can still be created

    numbers: list[int] = []
    for i, issue in enumerate(issues, 1):
        title = issue.get("title", f"Task {i}")
        body = issue.get("body", issue.get("description", ""))
        match = existing.get(normalize_title(title))
        if match is not None:
            flag = "--body" if platform == "github" else "--description"
            verb = "edit" if platform == "github" else "update"
            tool = "gh" if platform == "github" else "glab"
            result = docker_run(
                account, project_dir, f"{tool} issue {verb} {match} {flag} {shlex.quote(body)}"
            )
            if result.returncode == 0:
                numbers.append(match)
                log(f"  ✓ Updated issue #{match}: {title}", GREEN)
            else:
                log(f"  ✗ Failed to update issue #{match}: {title}", RED)
            continue

        if platform == "github":
            result = docker_run(
                account,
                project_dir,
                f"gh issue create --title {shlex.quote(title)} --body {shlex.quote(body)} "
                f"--label {quoted_label}",
            )
            number = _issue_number_from_url(result.stdout) if result.returncode == 0 else None
        else:
            result = docker_run(
                account,
                project_dir,
                f"glab issue create --title {shlex.quote(title)} "
                f"--description {shlex.quote(body)} --label {quoted_label} --output json",
            )
            number = _issue_number_from_json(result.stdout) if result.returncode == 0 else None
        if number is not None:
            numbers.append(number)
            log(f"  ✓ Created issue #{number}: {title}", GREEN)
        else:
            log(f"  ✗ Failed to create issue: {title}", RED)
            if result.stderr.strip():
                log(f"    {result.stderr.strip()}", YELLOW)
    return numbers


def _issue_number_from_url(output: str) -> int | None:
    try:
        return int(output.strip().split("/")[-1])
    except ValueError:
        return None


def _issue_number_from_json(output: str) -> int | None:
    try:
        number = json.loads(output.strip()).get("iid")
    except (json.JSONDecodeError, AttributeError):
        return None
    return number if isinstance(number, int) else None


# ── Pull requests ────────────────────────────────────────────────────


def create_pull_request(
    account: str, project_dir: Path, branch: str, title: str, body: str, env: dict
) -> None:
    """Open a PR (GitHub) or MR (GitLab) from branch into main. Bitbucket is manual."""
    platform = detect_platform(account)
    if platform == "github":
        cmd = [paths.command("gh"), "pr", "create", "--title", title, "--body", body]
        cmd += ["--head", branch, "--base", "main"]
        label = "gh pr create"
    elif platform == "gitlab":
        cmd = [paths.command("glab"), "mr", "create", "--title", title, "--description", body]
        cmd += ["--source-branch", branch, "--target-branch", "main"]
        label = "glab mr create"
    else:
        log("  Note: Bitbucket PRs aren't automated — open one in the web UI.", YELLOW)
        return
    result = subprocess.run(cmd, capture_output=True, text=True, cwd=project_dir, env=env)
    if result.returncode == 0:
        kind = "PR" if platform == "github" else "MR"
        log(f"  ✓ {kind} created: {result.stdout.strip()}", GREEN)
    else:
        log(f"  ✗ {label} failed: {result.stderr.strip()}", RED)


# ── Repo listing (for the Clone dialog) ──────────────────────────────


class RepoListError(Exception):
    pass


def list_repos(account: str) -> list[str]:
    platform = detect_platform(account)
    if platform == "github":
        return _github_repos(account)
    if platform == "gitlab":
        return _gitlab_repos(account)
    return _bitbucket_repos(account)


def _github_repos(account: str) -> list[str]:
    cmd = [paths.command("docker"), "run", "--rm", *credential_mount(account, "github")]
    cmd += [DOCKER_IMAGE, "gh", "repo", "list", "--json", "nameWithOwner", "--limit", "100"]
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise RepoListError(str(e)) from e
    if result.returncode != 0:
        raise RepoListError(
            result.stderr.strip() or result.stdout.strip() or f"exit code {result.returncode}"
        )
    try:
        return [repo["nameWithOwner"] for repo in json.loads(result.stdout)]
    except (json.JSONDecodeError, KeyError, TypeError) as e:
        raise RepoListError(f"Unexpected gh output: {e}") from e


def gitlab_token(account: str) -> str | None:
    config = paths.glab_dir(account) / "config.yml"
    if config.exists():
        for line in config.read_text().splitlines():
            if "token:" in line:
                return line.split("token:", 1)[1].strip().strip("\"'")
    return os.environ.get("GITLAB_TOKEN")


def _gitlab_repos(account: str) -> list[str]:
    token = gitlab_token(account)
    if not token:
        return []
    repos: list[str] = []
    page = 1
    try:
        with httpx.Client(timeout=HTTP_TIMEOUT, headers={"PRIVATE-TOKEN": token}) as client:
            while True:
                response = client.get(
                    "https://gitlab.com/api/v4/projects",
                    params={"membership": "true", "per_page": 100, "page": page},
                )
                response.raise_for_status()
                data = response.json()
                if not data:
                    break
                repos.extend(project["path_with_namespace"] for project in data)
                page += 1
    except (httpx.HTTPError, ValueError, KeyError) as e:
        raise RepoListError(f"GitLab: {e}") from e
    return sorted(repos)


def bitbucket_credentials(account: str) -> tuple[str | None, str | None]:
    """(username, app password) from the account's git credential store."""
    path = paths.gh_dir(account) / ".git-credentials"
    if not path.exists():
        return None, None
    match = re.match(r"https://([^:]+):([^@]+)@", path.read_text().strip())
    return (match.group(1), match.group(2)) if match else (None, None)


def _bitbucket_repos(account: str) -> list[str]:
    username, password = bitbucket_credentials(account)
    if not username or not password:
        return []
    repos: list[str] = []
    url: str | None = "https://api.bitbucket.org/2.0/repositories?role=member&pagelen=100"
    try:
        with httpx.Client(timeout=HTTP_TIMEOUT, auth=(username, password)) as client:
            while url:
                response = client.get(url)
                response.raise_for_status()
                data = response.json()
                repos.extend(repo["full_name"] for repo in data.get("values", []))
                url = data.get("next")
    except (httpx.HTTPError, ValueError, KeyError) as e:
        raise RepoListError(f"Bitbucket: {e}") from e
    return sorted(repos)


# ── Accounts ─────────────────────────────────────────────────────────


def account_details(account: str, projects_dir: Path) -> dict:
    """Login status and project count for the Accounts tab."""
    gh, glab = paths.gh_dir(account), paths.glab_dir(account)
    account_projects = projects_dir / account
    return {
        "name": account,
        "platform": detect_platform(account),
        "claude_ok": (paths.claude_dir(account) / ".credentials.json").exists(),
        "sc_ok": (gh / "hosts.yml").exists()
        or (glab / "config.yml").exists()
        or (gh / ".git-credentials").exists(),
        "project_count": sum(1 for p in account_projects.iterdir() if p.is_dir())
        if account_projects.is_dir()
        else 0,
        "projects_dir": str(account_projects),
        "claude_dir": str(paths.claude_dir(account)),
        "gh_dir": str(gh),
    }


def create_account(account: str, platform: str, projects_dir: Path) -> None:
    (projects_dir / account).mkdir(parents=True, exist_ok=True)
    paths.claude_dir(account).mkdir(parents=True, exist_ok=True)
    paths.gh_dir(account).mkdir(parents=True, exist_ok=True)
    if platform == "gitlab":
        paths.glab_dir(account).mkdir(parents=True, exist_ok=True)
    (paths.gh_dir(account) / ".platform").write_text(platform)


class AccountInUseError(Exception):
    pass


# Files macOS and Windows drop into folders on their own; they don't count as content.
_JUNK_FILES = {".DS_Store", "Thumbs.db"}


def remove_account(account: str, projects_dir: Path) -> None:
    """Delete an account's logins and its (empty) projects folder.

    Projects are never deleted here: the account must have none left, so no code is lost.
    """
    account_projects = projects_dir / account
    if account_projects.is_dir():
        leftovers = [p.name for p in account_projects.iterdir() if p.name not in _JUNK_FILES]
        if leftovers:
            raise AccountInUseError(
                f"{account_projects} isn't empty. Move or delete its projects first."
            )
        shutil.rmtree(account_projects)
    for folder in (paths.claude_dir(account), paths.gh_dir(account), paths.glab_dir(account)):
        shutil.rmtree(folder, ignore_errors=True)


class LoginError(Exception):
    pass


def _write_private(path: Path, content: str) -> None:
    """Write a credentials file readable only by this user."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.touch(mode=0o600, exist_ok=True)
    path.chmod(0o600)
    path.write_text(content)


def save_source_control_login(account: str, platform: str, token: str, username: str) -> None:
    """Check a token against the platform's API, then save it where gh/glab/git look."""
    headers = {"User-Agent": "hooty-ai"}
    try:
        with httpx.Client(timeout=HTTP_TIMEOUT, headers=headers) as client:
            if platform == "github":
                response = client.get(
                    "https://api.github.com/user", headers={"Authorization": f"token {token}"}
                )
                response.raise_for_status()
                login = response.json().get("login") or username or "unknown"
                _write_private(
                    paths.gh_dir(account) / "hosts.yml",
                    f"github.com:\n    oauth_token: {token}\n    user: {login}\n"
                    "    git_protocol: https\n",
                )
            elif platform == "gitlab":
                response = client.get(
                    "https://gitlab.com/api/v4/user", headers={"PRIVATE-TOKEN": token}
                )
                response.raise_for_status()
                _write_private(
                    paths.glab_dir(account) / "config.yml",
                    "git_protocol: https\napi_protocol: https\nhosts:\n  gitlab.com:\n"
                    f"    token: {token}\n    api_host: gitlab.com\n    git_protocol: https\n"
                    "    api_protocol: https\n",
                )
            else:
                basic = base64.b64encode(f"{username}:{token}".encode()).decode()
                response = client.get(
                    "https://api.bitbucket.org/2.0/user",
                    headers={"Authorization": f"Basic {basic}"},
                )
                response.raise_for_status()
                _write_private(
                    paths.gh_dir(account) / ".git-credentials",
                    f"https://{username}:{token}@bitbucket.org\n",
                )
    except httpx.HTTPStatusError as e:
        status = e.response.status_code
        raise LoginError(f"Authentication failed: {status} {e.response.reason_phrase}") from e
    except (httpx.HTTPError, ValueError) as e:
        raise LoginError(f"Request failed: {e}") from e


# ── Pull request reviews (the Reviews tab) ───────────────────────────
# gh and glab run on this machine with the account's credential folders (as Code Conductor
# did for reviews), always as argument lists. Bitbucket uses its REST API.

MERGE_METHODS = ("merge", "squash", "rebase")
REVIEW_EVENTS = ("COMMENT", "APPROVE", "REQUEST_CHANGES")
CLI_TIMEOUT = 30
DIFF_TIMEOUT = 60
MAX_DIFF_CHARS = 2_000_000
_BRANCH = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,199}$")
_BITBUCKET_REMOTE = re.compile(
    r"bitbucket\.org[:/]([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+?)(?:\.git)?/?$"
)
BITBUCKET_API = "https://api.bitbucket.org/2.0"


class PullRequestError(Exception):
    """A pull request call that failed. `status` is the HTTP status to report."""

    def __init__(self, message: str, status: int = 502):
        super().__init__(message)
        self.message = message
        self.status = status


def platform_env(account: str) -> dict[str, str]:
    """build_env, plus glab's config folder so GitLab calls use the account's login."""
    env = paths.build_env(account)
    env["GLAB_CONFIG_DIR"] = str(paths.glab_dir(account))
    return env


def run_cli(
    account: str, project_dir: Path, args: list[str], timeout: int = CLI_TIMEOUT
) -> subprocess.CompletedProcess:
    """Run gh, glab, or git (args[0]) in the project with the account's credentials."""
    cmd = [paths.command(args[0]), *args[1:]]
    try:
        return subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
            cwd=project_dir,
            env=platform_env(account),
        )
    except subprocess.TimeoutExpired as e:
        raise PullRequestError(f"{args[0]} timed out after {timeout}s", 504) from e
    except OSError as e:
        raise PullRequestError(f"Could not run {args[0]}: {e}") from e


def _checked(result: subprocess.CompletedProcess) -> str:
    if result.returncode != 0:
        raise PullRequestError(
            result.stderr.strip() or result.stdout.strip() or f"exit code {result.returncode}"
        )
    return result.stdout


def _json(text: str, what: str):
    try:
        return json.loads(text)
    except json.JSONDecodeError as e:
        raise PullRequestError(f"Unexpected {what} output: {e}") from e


def _author(raw) -> str:
    if isinstance(raw, dict):
        return str(raw.get("login") or raw.get("username") or raw.get("display_name") or "")
    return str(raw or "")


def normalize_pr(raw: dict, platform: str) -> dict:
    """gh, glab, or Bitbucket pull request JSON -> one shape for the page."""
    if platform == "gitlab":
        return {
            "number": raw.get("iid"),
            "title": raw.get("title", ""),
            "body": raw.get("description") or "",
            "author": _author(raw.get("author")),
            "branch": raw.get("source_branch", ""),
            "base": raw.get("target_branch", ""),
            "state": raw.get("state", ""),
            "url": raw.get("web_url", ""),
            "additions": None,
            "deletions": None,
            "changed_files": None,
            "created_at": raw.get("created_at", ""),
        }
    if platform == "bitbucket":
        return {
            "number": raw.get("id"),
            "title": raw.get("title", ""),
            "body": raw.get("description") or "",
            "author": _author(raw.get("author")),
            "branch": ((raw.get("source") or {}).get("branch") or {}).get("name", ""),
            "base": ((raw.get("destination") or {}).get("branch") or {}).get("name", ""),
            "state": raw.get("state", ""),
            "url": ((raw.get("links") or {}).get("html") or {}).get("href", ""),
            "additions": None,
            "deletions": None,
            "changed_files": None,
            "created_at": raw.get("created_on", ""),
        }
    return {
        "number": raw.get("number"),
        "title": raw.get("title", ""),
        "body": raw.get("body") or "",
        "author": _author(raw.get("author")),
        "branch": raw.get("headRefName", ""),
        "base": raw.get("baseRefName", ""),
        "state": raw.get("state", ""),
        "url": raw.get("url", ""),
        "additions": raw.get("additions"),
        "deletions": raw.get("deletions"),
        "changed_files": raw.get("changedFiles"),
        "created_at": raw.get("createdAt", ""),
    }


_GH_FIELDS = "number,title,body,author,state,createdAt,headRefName,baseRefName,url,"
_GH_FIELDS += "additions,deletions,changedFiles"


def list_pull_requests(account: str, project_dir: Path) -> list[dict]:
    """Open pull requests (merge requests on GitLab) for the project's repo."""
    platform = detect_platform(account)
    if platform == "github":
        args = ["gh", "pr", "list", "--state", "open", "--limit", "50", "--json", _GH_FIELDS]
        raw = _json(_checked(run_cli(account, project_dir, args)), "gh")
    elif platform == "gitlab":
        args = ["glab", "mr", "list", "--per-page", "50", "--output", "json"]
        raw = _json(_checked(run_cli(account, project_dir, args)), "glab")
    else:
        data = _bitbucket(account, project_dir, "GET", "pullrequests", params={"state": "OPEN"})
        raw = data.get("values", []) if isinstance(data, dict) else []
    if not isinstance(raw, list):
        raise PullRequestError("Unexpected pull request list")
    return [normalize_pr(item, platform) for item in raw if isinstance(item, dict)]


def get_pull_request(account: str, project_dir: Path, number: int) -> dict:
    """One pull request with its diff (cut to MAX_DIFF_CHARS)."""
    platform = detect_platform(account)
    if platform == "github":
        view = ["gh", "pr", "view", str(number), "--json", _GH_FIELDS]
        pr = normalize_pr(_json(_checked(run_cli(account, project_dir, view)), "gh"), platform)
        diff = run_cli(account, project_dir, ["gh", "pr", "diff", str(number)], DIFF_TIMEOUT)
    elif platform == "gitlab":
        view = ["glab", "mr", "view", str(number), "--output", "json"]
        pr = normalize_pr(_json(_checked(run_cli(account, project_dir, view)), "glab"), platform)
        diff = run_cli(account, project_dir, ["glab", "mr", "diff", str(number)], DIFF_TIMEOUT)
    else:
        path = f"pullrequests/{number}"
        pr = normalize_pr(_bitbucket(account, project_dir, "GET", path), platform)
        diff_text = _bitbucket(account, project_dir, "GET", f"{path}/diff", text=True)
        pr["diff"] = diff_text[:MAX_DIFF_CHARS]
        return pr
    pr["diff"] = diff.stdout[:MAX_DIFF_CHARS] if diff.returncode == 0 else ""
    return pr


def submit_review(account: str, project_dir: Path, number: int, comment: str, event: str) -> str:
    """Post a review. Returns a note when the platform only allowed a plain comment."""
    if event not in REVIEW_EVENTS:
        raise PullRequestError("Unknown review type", 400)
    platform = detect_platform(account)
    n = str(number)
    if platform == "github":
        if event == "COMMENT":
            _checked(run_cli(account, project_dir, ["gh", "pr", "comment", n, "--body", comment]))
            return ""
        flag = "--approve" if event == "APPROVE" else "--request-changes"
        result = run_cli(account, project_dir, ["gh", "pr", "review", n, flag, "--body", comment])
        if result.returncode != 0 and "own pull request" in result.stderr:
            _checked(run_cli(account, project_dir, ["gh", "pr", "comment", n, "--body", comment]))
            return "GitHub doesn't allow that on your own PR, so it was posted as a comment."
        _checked(result)
        return ""
    if platform == "gitlab":
        _checked(run_cli(account, project_dir, ["glab", "mr", "note", n, "--message", comment]))
        if event == "APPROVE":
            _checked(run_cli(account, project_dir, ["glab", "mr", "approve", n]))
        elif event == "REQUEST_CHANGES":
            return "GitLab has no 'request changes', so it was posted as a comment."
        return ""
    _bitbucket(
        account,
        project_dir,
        "POST",
        f"pullrequests/{number}/comments",
        body={"content": {"raw": comment}},
    )
    if event == "APPROVE":
        _bitbucket(account, project_dir, "POST", f"pullrequests/{number}/approve")
    elif event == "REQUEST_CHANGES":
        _bitbucket(account, project_dir, "POST", f"pullrequests/{number}/request-changes")
    return ""


def merge_pull_request(
    account: str, project_dir: Path, number: int, method: str, delete_branch: bool
) -> None:
    """Approve (best effort, it fails on your own PR) and merge with the chosen method."""
    if method not in MERGE_METHODS:
        raise PullRequestError("Unknown merge method", 400)
    platform = detect_platform(account)
    n = str(number)
    if platform == "github":
        run_cli(account, project_dir, ["gh", "pr", "review", n, "--approve"])  # may fail: fine
        args = ["gh", "pr", "merge", n, f"--{method}"]
        if delete_branch:
            args.append("--delete-branch")
        _checked(run_cli(account, project_dir, args, DIFF_TIMEOUT))
    elif platform == "gitlab":
        args = ["glab", "mr", "merge", n, "--yes"]
        if method == "squash":
            args.append("--squash")
        elif method == "rebase":
            args.append("--rebase")
        if delete_branch:
            args.append("--remove-source-branch")
        _checked(run_cli(account, project_dir, args, DIFF_TIMEOUT))
    else:
        strategy = {"merge": "merge_commit", "squash": "squash"}.get(method)
        if strategy is None:
            raise PullRequestError("Bitbucket merges here support merge commit or squash", 400)
        _bitbucket(
            account,
            project_dir,
            "POST",
            f"pullrequests/{number}/merge",
            body={"merge_strategy": strategy, "close_source_branch": delete_branch},
        )


def checkout_pull_request(account: str, project_dir: Path, pr: dict) -> None:
    """Check out the pull request's branch in the project folder."""
    platform = detect_platform(account)
    n = str(pr["number"])
    if platform == "github":
        _checked(run_cli(account, project_dir, ["gh", "pr", "checkout", n], DIFF_TIMEOUT))
    elif platform == "gitlab":
        _checked(run_cli(account, project_dir, ["glab", "mr", "checkout", n], DIFF_TIMEOUT))
    else:
        branch = str(pr.get("branch", ""))
        if not is_valid_branch(branch):
            raise PullRequestError(f"Unexpected branch name: {branch!r}")
        _checked(run_cli(account, project_dir, ["git", "fetch", "origin", branch], DIFF_TIMEOUT))
        _checked(run_cli(account, project_dir, ["git", "checkout", branch]))


def is_valid_branch(name: str) -> bool:
    """A plain branch name that can't be mistaken for an option or a path trick."""
    return bool(_BRANCH.match(name)) and ".." not in name and not name.endswith((".lock", "/"))


def bitbucket_repo(project_dir: Path) -> tuple[str, str]:
    """(workspace, repo slug) from the project's `origin` remote."""
    try:
        result = subprocess.run(
            ["git", "remote", "get-url", "origin"],
            capture_output=True,
            text=True,
            cwd=project_dir,
            timeout=CLI_TIMEOUT,
        )
    except (OSError, subprocess.TimeoutExpired) as e:
        raise PullRequestError(f"Could not read the git remote: {e}") from e
    match = _BITBUCKET_REMOTE.search(result.stdout.strip())
    if result.returncode != 0 or not match:
        raise PullRequestError("The project's origin remote isn't a Bitbucket repo", 400)
    return match.group(1), match.group(2)


def _bitbucket(
    account: str,
    project_dir: Path,
    method: str,
    path: str,
    params: dict | None = None,
    body: dict | None = None,
    text: bool = False,
):
    """A Bitbucket REST call for the project's repo. Returns parsed JSON, or text."""
    username, password = bitbucket_credentials(account)
    if not username or not password:
        raise PullRequestError("Sign in to Bitbucket for this account in Manage → Accounts", 400)
    workspace, slug = bitbucket_repo(project_dir)
    url = f"{BITBUCKET_API}/repositories/{workspace}/{slug}/{path}"
    try:
        with httpx.Client(
            timeout=DIFF_TIMEOUT, auth=(username, password), follow_redirects=True
        ) as client:
            response = client.request(method, url, params=params, json=body)
            response.raise_for_status()
            if text:
                return response.text
            return response.json() if response.content else {}
    except httpx.HTTPStatusError as e:
        status = e.response.status_code
        raise PullRequestError(f"Bitbucket: {status} {e.response.text[:300]}") from e
    except (httpx.HTTPError, ValueError) as e:
        raise PullRequestError(f"Bitbucket: {e}") from e
