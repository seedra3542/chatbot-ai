"""Load config.toml."""
import os
import tomllib

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))


def load_config(path=None):
    with open(path or os.path.join(ROOT, "config.toml"), "rb") as f:
        return tomllib.load(f)
