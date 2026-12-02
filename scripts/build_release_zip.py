#!/usr/bin/env python3
"""Build the release asset HACS installs.

HACS extracts the release asset straight into ``config/custom_components/``
after it has resolved the integration directory, so the archive root must hold
the integration's own files (``manifest.json`` included), not a
``custom_components/laundry_hub/`` wrapper and not a git archive of the repo.

The build refuses to produce an archive that would install badly.
"""

from __future__ import annotations

import argparse
import json
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
INTEGRATION = ROOT / "custom_components" / "laundry_hub"

# Everything below would be dead weight or, for bytecode, actively confusing.
EXCLUDED_DIRS = {"__pycache__", ".pytest_cache", ".ruff_cache"}
EXCLUDED_SUFFIXES = {".pyc", ".pyo"}
EXCLUDED_NAMES = {".DS_Store"}

REQUIRED = (
    "__init__.py",
    "manifest.json",
    "strings.json",
    "services.yaml",
    "translations/en.json",
)


def iter_files() -> list[Path]:
    """Return the integration's files, sorted, minus build/runtime litter."""
    files: list[Path] = []
    for path in sorted(INTEGRATION.rglob("*")):
        if not path.is_file():
            continue
        if EXCLUDED_DIRS.intersection(path.parts):
            continue
        if path.suffix in EXCLUDED_SUFFIXES or path.name in EXCLUDED_NAMES:
            continue
        files.append(path)
    return files


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("-o", "--output", type=Path, default=ROOT / "laundry_hub.zip")
    parser.add_argument("--list", action="store_true", help="print every archived name")
    args = parser.parse_args()

    files = iter_files()
    names = [path.relative_to(INTEGRATION).as_posix() for path in files]

    problems: list[str] = []
    for required in REQUIRED:
        if required not in names:
            problems.append(f"{required} is missing from the integration directory")
    if any(name.startswith("custom_components/") for name in names):
        problems.append("custom_components/ leaked into the archive")
    if problems:
        print("\n".join(f"- {problem}" for problem in problems), file=sys.stderr)
        return 1

    args.output.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(args.output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for path, name in zip(files, names, strict=True):
            archive.write(path, name)

    version = json.loads((INTEGRATION / "manifest.json").read_text(encoding="utf-8"))["version"]
    size = args.output.stat().st_size
    print(f"{args.output} — laundry_hub {version}, {len(names)} files, {size} bytes")
    if args.list:
        for name in names:
            print(f"  {name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
