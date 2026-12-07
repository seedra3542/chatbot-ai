"""PC-only account administration.

    python -m server.library.admin adult --status
    python -m server.library.admin adult --confirm     (asks you to type: I confirm that I am 18 or over)
    python -m server.library.admin adult --revoke

IMPORTANT: this is a SELF-DECLARATION on this PC. It is not real age verification. It only records that the person
at this keyboard typed the sentence. It is never read from or changed by a chat message, a side note, a card, a story
or the phone app; this command (or editing userdata/settings.json by hand) is the only way to change it.
"""
import argparse
import os
import sys

from .settings import SettingsError, load_settings, set_adult_confirmed

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
SENTENCE = "I confirm that I am 18 or over"


def main(argv=None, stdin=None, out=None):
    stdin = stdin or sys.stdin
    out = out or sys.stdout
    ap = argparse.ArgumentParser(prog="python -m server.library.admin",
                                 description="PC-only account settings. The 18+ flag is a self-declaration, "
                                             "not real age verification.")
    ap.add_argument("--userdata", default=os.path.join(ROOT, "userdata"))
    sub = ap.add_subparsers(dest="cmd", required=True)
    ad = sub.add_parser("adult", help="the 18+ self-declaration")
    g = ad.add_mutually_exclusive_group(required=True)
    g.add_argument("--confirm", action="store_true", help="turn it on (asks you to type a sentence)")
    g.add_argument("--revoke", action="store_true", help="turn it off")
    g.add_argument("--status", action="store_true", help="show it")
    a = ap.parse_args(argv)

    if a.status:
        s = load_settings(a.userdata)
        if s["adult_confirmed"]:
            print(f"18+ confirmed (self-declared on this PC) on {s['adult_confirmed_at']}", file=out)
        else:
            print("18+ not confirmed", file=out)
        return 0
    if a.revoke:
        try:
            set_adult_confirmed(a.userdata, False)
        except SettingsError as e:
            print(f"Nothing was changed: {e}. Until it is fixed, the 18+ confirmation counts as off.", file=out)
            return 1
        print("18+ confirmation turned off.", file=out)
        return 0
    print("This is a self-declaration on this PC, not real age verification.", file=out)
    print(f'To confirm, type exactly: {SENTENCE}', file=out)
    out.flush()
    line = stdin.readline()
    if line.rstrip("\r\n") != SENTENCE:
        print("That did not match. Nothing was changed.", file=out)
        return 1
    try:
        s = set_adult_confirmed(a.userdata, True)
    except SettingsError as e:
        print(f"Nothing was changed: {e}.", file=out)
        return 1
    print(f"18+ confirmed on {s['adult_confirmed_at']}.", file=out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
