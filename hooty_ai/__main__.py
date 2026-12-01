"""Command line: ``hooty-ai`` runs the server; ``hooty-ai password`` sets the web UI password;
``hooty-ai conduct`` runs the Code pipeline once."""

from __future__ import annotations

import argparse
import getpass
import logging
import sys

from .code import pipeline
from .settings import Settings


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="hooty-ai", description="Local AI workspace for Ollama.")
    commands = parser.add_subparsers(dest="command")
    commands.add_parser("serve", help="run the server (the default)")
    commands.add_parser("password", help="set or change the web UI password")
    conduct = commands.add_parser(
        "conduct",
        help="run the Code pipeline: plan, draft with local agents, review, open a PR",
        description="Plan a task with Claude Code, draft it with local Ollama agents, "
        "review and fix it with Claude, then commit, push, and open a pull request.",
    )
    pipeline.add_arguments(conduct)
    return parser


def main(argv: list[str] | None = None) -> None:
    args = build_parser().parse_args(argv)
    if args.command == "password":
        sys.exit(set_password())
    if args.command == "conduct":
        sys.exit(conduct(args))
    serve()


def conduct(args: argparse.Namespace) -> int:
    settings = Settings.load()
    config = pipeline.CodeConfig(settings.data_dir / "code", settings.get("ollama", "url"))
    return pipeline.main(args, config)


def set_password() -> int:
    from .auth import hash_password  # imported here so this command stays light

    settings = Settings.load()
    first = getpass.getpass("New password: ")
    if first != getpass.getpass("Repeat it: "):
        print("The passwords don't match. Nothing changed.")
        return 1
    try:
        settings.set_password_hash(hash_password(first))
    except ValueError as e:
        print(f"{e}. Nothing changed.")
        return 1
    print(f"Password saved in {settings.data_dir.resolve() / 'hooty.yaml'} (as a hash).")
    print("Anyone already signed in will need to sign in again. No restart needed.")
    return 0


def serve() -> None:
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s [%(name)s] %(levelname)s: %(message)s"
    )
    from .app import create_app  # imported here so `conduct` starts fast and quietly

    settings = Settings.load()
    app = create_app(settings)
    state = app.extensions["hooty"]
    state.registry.sync()
    log = logging.getLogger("hooty-ai")
    if not settings.get("auth", "password_hash"):
        log.warning("No web UI password yet: run `hooty-ai password` to set one.")
    log.info(
        "Ready on %s:%s (Ollama: %s, data: %s)",
        settings.get("server", "host"),
        settings.get("server", "port"),
        state.client.base_url,
        settings.data_dir.resolve(),
    )
    app.run(host=settings.get("server", "host"), port=settings.get("server", "port"), threaded=True)


if __name__ == "__main__":
    main()
