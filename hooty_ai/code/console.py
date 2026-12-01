"""Coloured terminal output for pipeline runs, and the error that stops a run."""

from __future__ import annotations

GREEN = "\033[92m"
YELLOW = "\033[93m"
RED = "\033[91m"
BLUE = "\033[94m"
BOLD = "\033[1m"
RESET = "\033[0m"


class ConductError(Exception):
    """Stops a pipeline run. The message has already been logged."""


def log(message: str, colour: str = RESET) -> None:
    print(f"{colour}{message}{RESET}", flush=True)


def log_phase(title: str) -> None:
    print(f"\n{BOLD}{BLUE}{'─' * 60}{RESET}")
    print(f"{BOLD}{BLUE}  {title}{RESET}")
    print(f"{BOLD}{BLUE}{'─' * 60}{RESET}\n", flush=True)


def fail(message: str, *hints: str) -> ConductError:
    """Log an error (and hints) and return an exception to raise: `raise fail(...)`."""
    log(f"ERROR: {message}", RED)
    for hint in hints:
        log(f"  {hint}", YELLOW)
    return ConductError(message)
