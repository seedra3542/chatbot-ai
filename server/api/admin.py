"""PC-only API administration. Owner: CORE.

    .venv/Scripts/python -m server.api.admin token --show      print the access token (to type into the phone)
    .venv/Scripts/python -m server.api.admin token --rotate    make a new token; the old one stops working at once

The token lives in the project's .env as MIMIR_API_TOKEN (config.toml [api] token_file). It is never printed into a
log, never sent by the API and never committed. --token-file lets tests use a temporary file.

A running server notices the new token on its next request (it watches the file), so no restart is needed.
"""
import argparse
import os
import sys

from . import auth


def default_token_file():
    from ..engine.config import ROOT, load_config
    from .app import API_DEFAULTS
    try:
        tf = (load_config().get("api") or {}).get("token_file") or API_DEFAULTS["token_file"]
    except Exception:
        tf = API_DEFAULTS["token_file"]
    return tf if os.path.isabs(tf) else os.path.join(ROOT, tf)


def _parser():
    p = argparse.ArgumentParser(prog="python -m server.api.admin", description="Mimir API administration (PC only).")
    sub = p.add_subparsers(dest="command", required=True)
    t = sub.add_parser("token", help="show or change the access token the phone uses")
    g = t.add_mutually_exclusive_group(required=True)
    g.add_argument("--show", action="store_true", help="print the current token")
    g.add_argument("--rotate", action="store_true", help="make a new token (the old one stops working at once)")
    t.add_argument("--token-file", help="the env file that holds the token (default: [api] token_file, .env)")
    return p


def main(argv=None, out=None):
    """Exit code 0 on success, 1 when there is no token to show, 2 for wrong arguments."""
    out = out or sys.stdout
    try:
        args = _parser().parse_args(argv)
    except SystemExit as e:
        return int(e.code or 0)
    path = os.path.abspath(args.token_file or default_token_file())
    store = auth.TokenStore(path)
    if args.show:
        tok = store.value()
        if not tok:
            print(f"There is no access token in {path} yet. Make one with: "
                  "python -m server.api.admin token --rotate (or start the server once).", file=out)
            return 1
        print(tok, file=out)
        return 0
    tok = store.rotate()
    print(f"New access token (saved in {path}):", file=out)
    print(tok, file=out)
    print("The old token stopped working. Type the new one into the phone.", file=out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
