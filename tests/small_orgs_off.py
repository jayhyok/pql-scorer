"""config.yaml with ``v2.small_orgs: null`` and nothing else changed (2026-12-31).

The older request files have companies under 100 employees that reached an AE before the small-org rule. Their tests
keep checking everything else on this copy; ``test_v2_small_orgs.py`` covers the rule itself, on the repo's config.
"""

from __future__ import annotations

import copy
import tempfile
from pathlib import Path

import yaml

REPO_CONFIG = Path(__file__).resolve().parents[1] / "config.yaml"
RAW_OFF = copy.deepcopy(yaml.safe_load(REPO_CONFIG.read_text()))
RAW_OFF["v2"]["small_orgs"] = None

_folder = tempfile.TemporaryDirectory(prefix="pql-small-off-")  # removed when the test process ends
SMALL_ORGS_OFF = Path(_folder.name) / "config.yaml"
SMALL_ORGS_OFF.write_text(yaml.safe_dump(RAW_OFF, sort_keys=False))
