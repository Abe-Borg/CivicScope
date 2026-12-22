"""Command line: python -m civicscope serve | refresh | demo"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

from . import __version__
from .config import LOCAL_HOSTS, Settings
from .connectors.demo import load_scenario
from .db import connect
from .refresh import RefreshBusy, install_region, load_region, refresh


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="civicscope", description="Track public construction projects with evidence.")
    parser.add_argument("--version", action="version", version=__version__)
    commands = parser.add_subparsers(dest="command", required=True)

    def server_options(command: argparse.ArgumentParser) -> None:
        command.add_argument("--host", default="127.0.0.1")
        command.add_argument("--port", type=int, default=8000)

    serve = commands.add_parser("serve", help="run the web app on live data")
    server_options(serve)
    serve.add_argument("--refresh-every", type=float, default=0, metavar="HOURS",
                       help="also refresh on this schedule while running")
    commands.add_parser("refresh", help="check every source once, then exit")
    demo = commands.add_parser("demo", help="run the web app on made-up data")
    server_options(demo)
    demo.add_argument("--keep", action="store_true", help="continue the last demo instead of starting over")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    settings = Settings()

    if args.command == "demo":
        settings.db_path = settings.db_path.with_name("demo.db")
        if not args.keep:
            try:
                _start_over(settings.db_path)
            except PermissionError:  # Windows will not delete a file that is open
                print("The demo is already running. Close it first, or add --keep to continue it.", file=sys.stderr)
                return 1
        conn = connect(settings.db_path)
        install_region(conn, load_scenario(), demo=True)
        if not conn.execute("SELECT 1 FROM projects LIMIT 1").fetchone():
            refresh(conn, settings)
        conn.close()
        return _serve(settings, args)

    conn = connect(settings.db_path)
    try:
        install_region(conn, load_region(settings.region))
        if args.command == "refresh":
            try:
                result = refresh(conn, settings)
            except RefreshBusy as exc:
                print(exc, file=sys.stderr)
                return 1
            print(json.dumps(result, indent=2))
            return 0 if result["status"] != "failed" else 1
        empty = not conn.execute("SELECT 1 FROM projects LIMIT 1").fetchone()
    finally:
        conn.close()
    settings.refresh_hours = args.refresh_every
    if empty and not args.refresh_every:
        print("No projects yet. Open the app and choose Refresh, or run: python -m civicscope refresh")
    return _serve(settings, args)


def _start_over(path: Path) -> None:
    for suffix in ("", "-wal", "-shm"):
        path.with_name(path.name + suffix).unlink(missing_ok=True)


def _serve(settings: Settings, args: argparse.Namespace) -> int:
    import uvicorn

    from .api import create_app
    if args.host not in LOCAL_HOSTS and not settings.editor_key:
        print("Refusing to listen beyond this computer without CIVICSCOPE_EDITOR_KEY.\n"
              "Set it to a long random value, and set CIVICSCOPE_ALLOWED_HOSTS to the site's host name.", file=sys.stderr)
        return 2
    print(f"CivicScope is at http://{'localhost' if args.host in LOCAL_HOSTS else args.host}:{args.port}")
    uvicorn.run(create_app(settings), host=args.host, port=args.port, log_level="warning")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
