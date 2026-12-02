"""Command line: `wavedj serve` (default), `wavedj set-password`, `wavedj scan`."""
from __future__ import annotations

import argparse
import asyncio
import getpass
import logging
import sys

from .config import Config


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="wavedj")
    sub = p.add_subparsers(dest="cmd")
    s = sub.add_parser("serve", help="run the web server and player (default)")
    s.add_argument("--host")
    s.add_argument("--port", type=int)
    pw = sub.add_parser("set-password", help="set the admin web password")
    pw.add_argument("--stdin", action="store_true", help="read the password from stdin")
    sub.add_parser("scan", help="rescan the media folders")
    args = p.parse_args(argv)
    cfg = Config()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    if args.cmd == "set-password":
        from . import auth
        from .db import DB

        cfg.data_dir.mkdir(parents=True, exist_ok=True)
        if args.stdin:
            password = sys.stdin.readline().rstrip("\n")
        else:
            password = getpass.getpass("New admin password: ")
            if getpass.getpass("Repeat: ") != password:
                sys.exit("Passwords do not match")
        try:
            auth.set_password(DB(cfg.db_path), password)
        except ValueError as e:
            sys.exit(str(e))
        print("Password set.")
        return

    if args.cmd == "scan":
        from .db import DB
        from .library import Library

        cfg.ensure_dirs()
        changed = asyncio.run(Library(cfg, DB(cfg.db_path)).scan(notify=False))
        print("changed:", ", ".join(sorted(changed)) or "nothing")
        return

    import uvicorn

    from .main import create_app

    host = getattr(args, "host", None) or cfg.host
    port = getattr(args, "port", None) or cfg.port
    uvicorn.run(create_app(cfg), host=host, port=port, log_level="info", ws_ping_interval=20)


if __name__ == "__main__":
    main()
