"""Start (or reuse) a local PostgreSQL server for development.

Uses the `pgserver` wheel from requirements-dev.txt: a real PostgreSQL, no
system install, data kept in .pgdata/ (git-ignored). Prints the DATABASE_URL
to put in .env. The server keeps running after this script exits.

    venv\\Scripts\\python.exe scripts\\dev_postgres.py          start and print the URL
    venv\\Scripts\\python.exe scripts\\dev_postgres.py --stop   stop the server
"""
from __future__ import annotations

import sys
from pathlib import Path

import pgserver

PGDATA = Path(__file__).resolve().parent.parent / ".pgdata"


def main() -> None:
    if "--stop" in sys.argv:
        server = pgserver.get_server(PGDATA, cleanup_mode="stop")
        server.cleanup()
        print("stopped")
        return
    server = pgserver.get_server(PGDATA, cleanup_mode=None)
    print(server.get_uri())


if __name__ == "__main__":
    main()
