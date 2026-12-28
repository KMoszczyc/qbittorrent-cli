#!/usr/bin/env python3
from __future__ import annotations

import os
import sys

QBIT_URL = "http://127.0.0.1:8085"
DESTINATIONS = {
    "1": ("Movies", "/media/plex/Movies"),
    "2": ("Series", "/media/plex/Series"),
}


def _bootstrap() -> int:
    repo_dir = os.path.dirname(os.path.realpath(__file__))
    if repo_dir not in sys.path:
        sys.path.insert(0, repo_dir)
    from qbit_cli.subs_cli import main

    return main(QBIT_URL, DESTINATIONS, script_path=os.path.realpath(__file__))


if __name__ == "__main__":
    raise SystemExit(_bootstrap())
