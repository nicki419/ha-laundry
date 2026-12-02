#!/usr/bin/env python3
"""Gate a release: the tag, the manifest version and the notes must agree.

Run by the release workflow before anything is built, and usable by hand:

    python scripts/check_release.py --tag v0.1.0
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MANIFEST = ROOT / "custom_components" / "laundry_hub" / "manifest.json"
NOTES = ROOT / "docs" / "releases"
TAG_PATTERN = re.compile(r"^v(?P<version>\d+\.\d+\.\d+)$")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--tag",
        help="tag to check; defaults to v<version from manifest.json>",
    )
    args = parser.parse_args()

    manifest_version = json.loads(MANIFEST.read_text(encoding="utf-8"))["version"]
    tag = args.tag or f"v{manifest_version}"

    match = TAG_PATTERN.match(tag)
    if match is None:
        print(f"tag {tag!r} must look like v1.2.3", file=sys.stderr)
        return 1
    version = match.group("version")

    if manifest_version != version:
        print(
            f"manifest version {manifest_version} does not match tag {tag}",
            file=sys.stderr,
        )
        return 1

    notes = NOTES / f"{tag}.md"
    if not notes.is_file():
        print(f"release notes {notes.relative_to(ROOT)} are missing", file=sys.stderr)
        return 1
    if not notes.read_text(encoding="utf-8").strip():
        print(f"release notes {notes.relative_to(ROOT)} are empty", file=sys.stderr)
        return 1

    print(f"{tag}: manifest, tag and release notes agree")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
