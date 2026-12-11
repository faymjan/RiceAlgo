"""Generate or validate docs/ALGORITHM_PLATFORM_OPENAPI.json."""

from __future__ import annotations

import argparse
from pathlib import Path
import sys


REPOSITORY = Path(__file__).resolve().parents[1]
if str(REPOSITORY) not in sys.path:
    sys.path.insert(0, str(REPOSITORY))

from algorithm_hub.main import app  # noqa: E402
from algorithm_hub.platform_openapi import (  # noqa: E402
    build_platform_openapi,
    canonical_json,
    check_committed_openapi,
    validate_platform_openapi,
)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true", help="fail if the committed document differs")
    args = parser.parse_args()
    destination = REPOSITORY / "docs" / "ALGORITHM_PLATFORM_OPENAPI.json"
    if args.check:
        check_committed_openapi(app, destination)
        print("OPENAPI_VALIDATION_GATE=PASS")
        return 0
    document = build_platform_openapi(app)
    validate_platform_openapi(document)
    destination.write_text(canonical_json(document), encoding="utf-8")
    print(destination)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
