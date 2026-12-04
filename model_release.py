"""Resolve the immutable model release pinned when a day opens."""
import json
import os
from pathlib import Path
from engine import ROOT


def current_release():
    directory = os.environ.get("PULSO_RELEASES_DIR")
    if directory:
        return json.loads((Path(directory)/"active.json").read_text(encoding="utf8"))
    return None


def model_root(release):
    if release is None:
        return ROOT
    return Path(os.environ["PULSO_RELEASES_DIR"]) / release["id"]
