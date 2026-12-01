"""Run the server: ``hooty-ai`` or ``python -m hooty_ai``."""

from __future__ import annotations

import logging

from .app import create_app
from .settings import Settings


def main() -> None:
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s [%(name)s] %(levelname)s: %(message)s"
    )
    settings = Settings.load()
    app = create_app(settings)
    state = app.extensions["hooty"]
    state.registry.sync()
    logging.getLogger("hooty-ai").info(
        "Ready on %s:%s (Ollama: %s, data: %s)",
        settings.get("server", "host"),
        settings.get("server", "port"),
        state.client.base_url,
        settings.data_dir.resolve(),
    )
    app.run(host=settings.get("server", "host"), port=settings.get("server", "port"), threaded=True)


if __name__ == "__main__":
    main()
