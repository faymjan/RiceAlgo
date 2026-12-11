"""Create a consistent, non-overwriting online backup of Gateway metadata."""

from __future__ import annotations

import argparse
from pathlib import Path
import sys


REPOSITORY = Path(__file__).resolve().parents[1]
if str(REPOSITORY) not in sys.path:
    sys.path.insert(0, str(REPOSITORY))

from algorithm_runtime.platform_store import PlatformJobStore  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    created = PlatformJobStore().backup_to(args.output)
    print(f"PLATFORM_METADATA_BACKUP={created}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
