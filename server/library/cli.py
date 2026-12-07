"""Command-line front end for the definitions catalog.

    python -m server.library.cli [--userdata DIR] [--yes] KIND ACTION [ARGS]

KIND is character, persona, story or lore. Lore entries live inside a story, so lore commands that make or list
entries need --story STORY_ID.

Actions:
    new [FIELD=VALUE ...]          make a draft; prints its id. Example: character new name="Baek Soha" age=19
    show ID                        print the definition (JSON)
    list [--archived] [--no-drafts]
    search WORDS...
    set ID FIELD VALUE             change one field. VALUE may be JSON: set chr_x tags '["Mentor","Sword"]'
                                   age 19 / innocence false / status ready all work. Plain text is kept as text
    ready ID / draft ID            mark ready (lists what is missing if it can't be) or back to draft
    dup ID                         duplicate (new id, name + " (copy)", pictures copied)
    archive ID / restore ID
    delete ID                      asks first (skip with --yes). If chats use it, offers to archive instead
    picture add ID PATH --slot SLOT   SLOT: avatar, expression:neutral|happy|angry|sad, gallery, cover
    picture remove ID --slot SLOT [--name img_....png]
    export ID PATH [--with-characters]   .zip with pictures, or .json for the bare card
    import PATH                    a .zip export or a .json card; always gets new ids (lore: needs --story)
    flagged                        cards whose text reads as childlike, for review (KIND is ignored)

Exit code 0 on success, 1 on a refused action, 2 on bad arguments.
"""
import argparse
import json
import os
import sys

from ..engine.models import DefinitionError
from .catalog import Catalog, InUse, KINDS, MissingFields
from .images import ImageError

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))


def _value(text):
    try:
        return json.loads(text)
    except ValueError:
        return text


def _print(obj, out):
    print(json.dumps(obj, ensure_ascii=False, indent=1), file=out)


def _ask(prompt, stdin, out):
    print(prompt, end=" ", file=out)
    out.flush()
    return stdin.readline().strip().lower() in ("y", "yes")


def build_parser():
    ap = argparse.ArgumentParser(prog="python -m server.library.cli", description="Mimir definitions catalog",
                                 formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    ap.add_argument("--userdata", default=os.path.join(ROOT, "userdata"))
    ap.add_argument("--yes", action="store_true", help="do not ask before deleting")
    ap.add_argument("--story", help="story id (lore commands)")
    ap.add_argument("kind", choices=KINDS)
    ap.add_argument("action")
    ap.add_argument("args", nargs="*")
    ap.add_argument("--archived", action="store_true")
    ap.add_argument("--no-drafts", action="store_true")
    ap.add_argument("--slot")
    ap.add_argument("--name")
    ap.add_argument("--with-characters", action="store_true")
    return ap


def main(argv=None, stdin=None, out=None, catalog=None):
    stdin = stdin or sys.stdin
    out = out or sys.stdout
    ap = build_parser()
    a = ap.parse_intermixed_args(argv)
    cat = catalog or Catalog(a.userdata)
    k, act, args = a.kind, a.action, a.args
    sid = a.story

    def need(n):
        if len(args) < n:
            print(f"{act}: needs {n} argument(s); see --help", file=out)
            raise SystemExit(2)

    try:
        if act == "new":
            fields = {}
            for x in args:
                if "=" not in x:
                    print(f"new: expected FIELD=VALUE, got {x!r}", file=out)
                    return 2
                f, v = x.split("=", 1)
                fields[f] = _value(v)
            print(cat.create(k, fields, story_id=sid), file=out)
        elif act == "show":
            need(1)
            _print(cat.get(k, args[0], story_id=sid), out)
        elif act == "list":
            for s in cat.list(k, include_archived=a.archived, include_drafts=not a.no_drafts, story_id=sid):
                flags = [x for x in ("draft" if s.get("status") == "draft" else "",
                                     "archived" if s.get("archived") else "") if x]
                extra = f"  [{', '.join(flags)}]" if flags else ""
                miss = f"  missing: {', '.join(s['missing'])}" if s.get("missing") else ""
                err = f"  ERROR: {s['error']}" if s.get("error") else ""
                print(f"{s['id']}  {s.get('name') or '(no name)'}{extra}{miss}{err}", file=out)
        elif act == "search":
            need(1)
            for s in cat.search(" ".join(args), kind=k, include_archived=a.archived):
                print(f"{s['id']}  {s.get('name') or '(no name)'}  (score {s['score']})", file=out)
        elif act == "set":
            need(3)
            cat.update(k, args[0], {args[1]: _value(" ".join(args[2:]))}, story_id=sid)
            print("saved", file=out)
        elif act in ("ready", "draft"):
            need(1)
            cat.set_status(k, args[0], act)
            print(f"{args[0]} is now {act}", file=out)
        elif act == "dup":
            need(1)
            print(cat.duplicate(k, args[0], story_id=sid), file=out)
        elif act in ("archive", "restore"):
            need(1)
            getattr(cat, act)(k, args[0], story_id=sid)
            print(f"{args[0]}: {act}d", file=out)
        elif act == "delete":
            need(1)
            if not a.yes and not _ask(f"Delete {k} {args[0]} for good? [y/N]", stdin, out):
                print("Nothing deleted.", file=out)
                return 0
            try:
                cat.delete(k, args[0], story_id=sid)
                print("deleted", file=out)
            except InUse as e:
                print(str(e), file=out)
                if _ask("Archive instead? [y/N]", stdin, out):
                    cat.archive(k, args[0], story_id=sid)
                    print(f"{args[0]}: archived", file=out)
                else:
                    print("Nothing changed.", file=out)
                return 1
        elif act == "picture":
            need(2)
            if not a.slot:
                print("picture: give --slot", file=out)
                return 2
            if args[0] == "add":
                need(3)
                print(cat.add_picture(k, args[1], args[2], a.slot), file=out)
            elif args[0] == "remove":
                removed = cat.remove_picture(k, args[1], a.slot, a.name)
                print(f"removed from {a.slot}; files deleted: {', '.join(removed) or 'none'}", file=out)
            else:
                print("picture: add or remove", file=out)
                return 2
        elif act == "export":
            need(2)
            print(cat.export(k, args[0], args[1], with_characters=a.with_characters, story_id=sid), file=out)
        elif act == "import":
            need(1)
            res = cat.import_file(args[0], story_id=sid, kind=k)
            _print(res, out)
        elif act == "flagged":
            for f in cat.flagged():
                print(f"{f['kind']} {f['id']} {f.get('name') or ''}: {', '.join(f['phrases'])}", file=out)
        else:
            print(f"unknown action {act!r}; see --help", file=out)
            return 2
    except MissingFields as e:
        print(f"Not ready: missing {', '.join(e.missing)}", file=out)
        return 1
    except (DefinitionError, ImageError, OSError) as e:
        print(f"Refused: {e}", file=out)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
