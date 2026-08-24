#!/usr/bin/env python
"""Start the server.

    python run.py

Works from any working directory: it anchors itself to the project root so the
SQLite file, the .env and the static assets all resolve the same way whether you
run it locally, from an IDE, or from a platform that sets $PORT.

Environment overrides: HOST, PORT, RELOAD (true/false), LOG_LEVEL.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
os.chdir(ROOT)
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import uvicorn  # noqa: E402  (import after sys.path is set)

from app.config import settings  # noqa: E402


def _flag(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def main() -> None:
    # Bind to loopback in development: a dev server has no business being
    # reachable from the LAN, and editors that auto-open the logged URL choke
    # on 0.0.0.0 (a wildcard bind address, not a destination). Containers and
    # PaaS do need every interface, so production still binds 0.0.0.0.
    default_host = "0.0.0.0" if settings.is_production else "127.0.0.1"
    host = os.getenv("HOST", default_host)
    # Render, Railway and Fly all inject $PORT.
    port = int(os.getenv("PORT", "8000"))
    reload = _flag("RELOAD", not settings.is_production)

    print(f"{settings.app_name} -> http://localhost:{port}  (docs at /docs)")
    uvicorn.run(
        "app.main:app",
        host=host,
        port=port,
        reload=reload,
        log_level=os.getenv("LOG_LEVEL", "info"),
    )


if __name__ == "__main__":
    main()
