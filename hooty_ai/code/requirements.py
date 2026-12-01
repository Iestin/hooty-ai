"""Which external programs Code needs, whether they're installed, and how to get them."""

from __future__ import annotations

from dataclasses import asdict, dataclass

from . import paths


@dataclass
class Requirement:
    name: str
    command: str
    required: bool
    purpose: str
    install: str
    path: str | None = None

    @property
    def found(self) -> bool:
        return self.path is not None


_REQUIREMENTS = (
    (
        "Claude Code",
        "claude",
        True,
        "plans each task, reviews the agents' work, and commits",
        "npm install -g @anthropic-ai/claude-code",
    ),
    ("Git", "git", True, "branches and commits", "brew install git"),
    (
        "GitHub CLI",
        "gh",
        False,
        "opens, reviews, and merges pull requests for GitHub accounts",
        "brew install gh",
    ),
    (
        "GitLab CLI",
        "glab",
        False,
        "opens, reviews, and merges merge requests for GitLab accounts",
        "brew install glab",
    ),
    (
        "Docker",
        "docker",
        False,
        "runs gh/glab in the claude-base image for issues, cloning, and repo lists",
        "Install Docker Desktop: https://www.docker.com/products/docker-desktop/",
    ),
    (
        "tmux",
        "tmux",
        False,
        "keeps jobs running in a session you can attach to (without it, jobs run as "
        "background processes)",
        "brew install tmux",
    ),
)


def check() -> list[Requirement]:
    return [
        Requirement(name, command, required, purpose, install, paths.find_bin(command))
        for name, command, required, purpose, install in _REQUIREMENTS
    ]


def as_dicts(requirements: list[Requirement]) -> list[dict]:
    return [{**asdict(r), "found": r.found} for r in requirements]
