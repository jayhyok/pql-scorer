"""config.yaml with ``v2.adoption_alert: true`` and nothing else changed (2026-12-31).

The daily-use adoption alert is off by default; its code is kept, and its tests run with it on, on this copy.
"""

from __future__ import annotations

import copy
import tempfile
from pathlib import Path

import yaml

REPO_CONFIG = Path(__file__).resolve().parents[1] / "config.yaml"
RAW = yaml.safe_load(REPO_CONFIG.read_text())
RAW_ON = copy.deepcopy(RAW)
RAW_ON["v2"]["adoption_alert"] = True

_folder = tempfile.TemporaryDirectory(prefix="pql-adoption-on-")  # removed when the test process ends
ADOPTION_CONFIG = Path(_folder.name) / "config.yaml"
ADOPTION_CONFIG.write_text(yaml.safe_dump(RAW_ON, sort_keys=False))
