"""Start, stop or check a local PostgreSQL server for development.

Uses the PostgreSQL binaries shipped in the `pgserver` wheel (requirements-dev.txt):
a real PostgreSQL, no system install, no service, data in .pgdata/ (git-ignored).
The server keeps running after this script exits.

    venv\\Scripts\\python.exe scripts\\dev_postgres.py            start, print DATABASE_URL
    venv\\Scripts\\python.exe scripts\\dev_postgres.py --status   is it running?
    venv\\Scripts\\python.exe scripts\\dev_postgres.py --stop     clean shutdown

Two things are done by hand here rather than through pgserver.get_server():
  - the port is fixed (default 54329), so the DATABASE_URL in .env stays valid
    across restarts instead of pointing at a port nothing listens on;
  - the server log is written outside the data folder. With the log inside it,
    crash recovery stalls for 30 seconds on Windows ("could not open file ./log:
    sharing violation") because recovery syncs every file in the data folder.
The server listens on 127.0.0.1 only and trusts local connections; it is a
development database and holds nothing secret.
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

import pgserver

ROOT = Path(__file__).resolve().parent.parent
PGDATA = ROOT / ".pgdata"
LOG = ROOT / "tmp" / "postgres.log"
BIN = Path(pgserver.__file__).resolve().parent / "pginstall" / "bin"
DEFAULT_PORT = 54329
NO_WINDOW = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0


def tool(name: str) -> str:
    return str(BIN / (name + (".exe" if os.name == "nt" else "")))


def run(args: list[str], timeout: int = 120) -> subprocess.CompletedProcess:
    return subprocess.run(args, capture_output=True, text=True, timeout=timeout, creationflags=NO_WINDOW)


def running_port() -> int | None:
    """The port of the server using .pgdata, or None when it is not running."""
    if run([tool("pg_ctl"), "-D", str(PGDATA), "status"]).returncode != 0:
        return None
    lines = (PGDATA / "postmaster.pid").read_text().splitlines()
    return int(lines[3])


def url(port: int) -> str:
    return f"postgresql://postgres@127.0.0.1:{port}/postgres"


def main() -> None:
    parser = argparse.ArgumentParser(description="Local PostgreSQL for development.")
    parser.add_argument("--stop", action="store_true")
    parser.add_argument("--status", action="store_true")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    args = parser.parse_args()

    port = running_port() if PGDATA.exists() else None
    if args.status:
        print(f"running: {url(port)}" if port else "not running")
        return
    if args.stop:
        if port:
            done = run([tool("pg_ctl"), "-D", str(PGDATA), "-m", "fast", "-w", "stop"])
            if done.returncode != 0:
                sys.exit(done.stderr.strip() or "pg_ctl stop failed")
        print("stopped")
        return
    if port:
        print(url(port))
        return

    if not (PGDATA / "PG_VERSION").exists():
        done = run([tool("initdb"), "-D", str(PGDATA), "-U", "postgres", "--auth=trust", "-E", "UTF8"])
        if done.returncode != 0:
            sys.exit(done.stderr.strip() or "initdb failed")
    LOG.parent.mkdir(parents=True, exist_ok=True)
    # pg_ctl hands its own output handles to the server, so it must not be given
    # pipes here: the server would hold them open and this call would never return.
    started = subprocess.run(
        [tool("pg_ctl"), "-D", str(PGDATA), "-l", str(LOG), "-w", "-t", "90",
         "-o", f'-h 127.0.0.1 -p {args.port}', "start"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=150, creationflags=NO_WINDOW,
    )
    if started.returncode != 0:
        sys.exit(f"PostgreSQL did not start; see {LOG}")
    print(url(args.port))


if __name__ == "__main__":
    main()
