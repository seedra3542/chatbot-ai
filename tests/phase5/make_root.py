"""Build a throwaway copy of the Mimir project for the Phase 5 live test, so the real userdata/ and .env are never
touched.

The copy has: server/ and scripts/ (byte copies of the current code), .venv/ (a copy, about 21 MB), config.toml (the
real one with [server] exe and model paths made absolute, so the real tools/ and models/ are only read, and
optionally a different [api] idle_unload_minutes), and userdata/ (a fresh copy of tests/fixtures/userdata). No .env:
the server makes its own test token there on the first start, as it would on a new PC.

    .venv/Scripts/python tests/phase5/make_root.py --dest <folder> [--idle-minutes 0.5] [--keep-venv]

The start and stop scripts are then run from <folder>/scripts/, exactly as a person would double-click them.
"""
import argparse
import os
import re
import shutil
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))


def patch_config(text, idle_minutes=None, api_port=None):
    def absolute(m):
        key, rel = m.group(1), m.group(2)
        return f'{key} = "{os.path.join(ROOT, rel).replace(os.sep, "/")}"'

    text = re.sub(r'^(exe|model|fallback_model) = "([^"]+)"', absolute, text, flags=re.M)
    if idle_minutes is not None:
        text, n = re.subn(r"^idle_unload_minutes = [0-9.]+", f"idle_unload_minutes = {idle_minutes}", text, flags=re.M)
        assert n == 1, "idle_unload_minutes not found in config.toml"
    if api_port is not None:
        # the [api] port is the only "port = " line after the [api] header
        head, sep, tail = text.partition("[api]")
        tail, n = re.subn(r"^port = \d+", f"port = {api_port}", tail, count=1, flags=re.M)
        assert sep and n == 1
        text = head + sep + tail
    return text


def build(dest, idle_minutes=None, keep_venv=False, api_port=None):
    dest = os.path.abspath(dest)
    if os.path.splitdrive(dest)[0].lower() == os.path.splitdrive(ROOT)[0].lower() and \
            os.path.commonpath([dest.lower(), ROOT.lower()]) == ROOT.lower():
        raise SystemExit("the test root must be outside the project")
    os.makedirs(dest, exist_ok=True)
    ign = shutil.ignore_patterns("__pycache__", "*.pyc")
    for d in ("server", "scripts", "userdata"):
        p = os.path.join(dest, d)
        if os.path.isdir(p):
            shutil.rmtree(p)
    shutil.copytree(os.path.join(ROOT, "server"), os.path.join(dest, "server"), ignore=ign)
    shutil.copytree(os.path.join(ROOT, "scripts"), os.path.join(dest, "scripts"), ignore=ign)
    shutil.copytree(os.path.join(ROOT, "tests", "fixtures", "userdata"), os.path.join(dest, "userdata"))
    venv = os.path.join(dest, ".venv")
    if not (keep_venv and os.path.isdir(venv)):
        if os.path.isdir(venv):
            shutil.rmtree(venv)
        shutil.copytree(os.path.join(ROOT, ".venv"), venv, ignore=ign)
    with open(os.path.join(ROOT, "config.toml"), encoding="utf-8") as f:
        cfg = f.read()
    with open(os.path.join(dest, "config.toml"), "w", encoding="utf-8", newline="") as f:
        f.write(patch_config(cfg, idle_minutes, api_port))
    env = os.path.join(dest, ".env")
    if os.path.exists(env):
        os.remove(env)                   # a fresh test token on the first start
    return dest


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--dest", required=True)
    ap.add_argument("--idle-minutes", type=float)
    ap.add_argument("--keep-venv", action="store_true")
    a = ap.parse_args(argv)
    print(build(a.dest, a.idle_minutes, a.keep_venv))


if __name__ == "__main__":
    sys.exit(main())
