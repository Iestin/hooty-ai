"""Command line: ``hooty-ai`` runs the server; ``hooty-ai password`` sets the web UI password."""

from __future__ import annotations

import argparse
import getpass
import logging
import sys

from .settings import Settings


def main() -> None:
    parser = argparse.ArgumentParser(prog="hooty-ai", description="Local AI workspace for Ollama.")
    commands = parser.add_subparsers(dest="command")
    commands.add_parser("serve", help="run the server (the default)")
    commands.add_parser("password", help="set or change the web UI password")
    args = parser.parse_args()

    if args.command == "password":
        sys.exit(set_password())
    serve()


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
    from .app import create_app

    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s [%(name)s] %(levelname)s: %(message)s"
    )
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
