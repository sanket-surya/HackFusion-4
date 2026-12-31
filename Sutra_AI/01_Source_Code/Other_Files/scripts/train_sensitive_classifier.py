"""Train, evaluate, and save the dedicated sensitive-case ML classifier."""

from __future__ import annotations

import json
import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from backend.app.ml.sensitive_classifier import train_and_save_sensitive_classifier


def main() -> None:
    report = train_and_save_sensitive_classifier()
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
