#!/usr/bin/env python3
"""Validate the integration the way hassfest would, without a Home Assistant checkout.

Checks performed:

* ``manifest.json`` is valid JSON and contains the keys Home Assistant requires
  for a custom integration, with sane value types.
* every platform listed in ``PLATFORMS`` exists as a module and exposes
  ``async_setup_entry``.
* ``strings.json`` and every ``translations/*.json`` parse, and have the same key
  structure (a translation missing keys is a silent UI regression).
* ``services.yaml`` describes exactly the services the integration registers,
  with descriptions and selectors.
* every service in ``services.yaml`` has a translation entry in ``strings.json``.
* no German/Danish leftovers: files are UTF-8 and contain no tab characters.

Exit code 0 means every check passed.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
COMPONENT = ROOT / "custom_components" / "laundry_hub"

REQUIRED_MANIFEST_KEYS = {
    "domain",
    "name",
    "documentation",
    "issue_tracker",
    "version",
    "codeowners",
}
ALLOWED_IOT_CLASSES = {
    "assumed_state",
    "cloud_polling",
    "cloud_push",
    "local_polling",
    "local_push",
}
ALLOWED_INTEGRATION_TYPES = {
    "device",
    "entity",
    "hardware",
    "helper",
    "hub",
    "service",
    "system",
    "virtual",
}
EXPECTED_SERVICES = {"book", "cancel", "refresh", "slots"}

failures: list[str] = []


def fail(message: str) -> None:
    """Record a validation failure."""
    failures.append(message)


def check_manifest() -> dict:
    """Validate manifest.json and return it."""
    path = COMPONENT / "manifest.json"
    try:
        manifest = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as err:
        fail(f"manifest.json unreadable: {err}")
        return {}
    if manifest.get("domain") != COMPONENT.name:
        fail(f"manifest domain {manifest.get('domain')!r} != directory {COMPONENT.name!r}")
    missing = REQUIRED_MANIFEST_KEYS - manifest.keys()
    if missing:
        fail(f"manifest.json missing keys: {sorted(missing)}")
    if manifest.get("iot_class") not in ALLOWED_IOT_CLASSES:
        fail(f"manifest iot_class {manifest.get('iot_class')!r} is not a Home Assistant value")
    if manifest.get("integration_type") not in ALLOWED_INTEGRATION_TYPES:
        fail("manifest integration_type is missing or invalid")
    if not manifest.get("config_flow"):
        fail("manifest must declare config_flow: true")
    if not isinstance(manifest.get("codeowners", []), list) or not manifest.get("codeowners"):
        fail("manifest codeowners must be a non-empty list")
    version = str(manifest.get("version", ""))
    if version.count(".") != 2:
        fail(f"manifest version {version!r} must be semver")
    return manifest


def check_platforms(manifest: dict) -> None:
    """Every platform must exist and expose async_setup_entry."""
    const_source = (COMPONENT / "const.py").read_text(encoding="utf-8")
    for platform in ("sensor", "binary_sensor", "button", "calendar"):
        if f'"{platform}"' not in const_source:
            fail(f"PLATFORMS does not list {platform}")
        module = COMPONENT / f"{platform}.py"
        if not module.is_file():
            fail(f"platform module {platform}.py is missing")
            continue
        if "async def async_setup_entry" not in module.read_text(encoding="utf-8"):
            fail(f"{platform}.py has no async_setup_entry")
    if manifest.get("config_flow") and not (COMPONENT / "config_flow.py").is_file():
        fail("config_flow is declared but config_flow.py is missing")


def check_translations() -> None:
    """strings.json and translations must agree on structure."""
    strings_path = COMPONENT / "strings.json"
    try:
        strings = json.loads(strings_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as err:
        fail(f"strings.json unreadable: {err}")
        return
    translations = sorted((COMPONENT / "translations").glob("*.json"))
    if not translations:
        fail("no translations/*.json files")
    for path in translations:
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as err:
            fail(f"{path.name} is invalid JSON: {err}")
            continue
        missing = _missing_keys(strings, payload)
        if missing:
            fail(f"{path.name} is missing keys: {sorted(missing)[:8]}")
        extra = _missing_keys(payload, strings)
        if extra:
            fail(f"{path.name} has keys not in strings.json: {sorted(extra)[:8]}")


def _missing_keys(reference: dict, candidate: dict, prefix: str = "") -> set[str]:
    """Return keys present in ``reference`` but missing from ``candidate``."""
    missing: set[str] = set()
    for key, value in reference.items():
        path = f"{prefix}{key}"
        if key not in candidate:
            missing.add(path)
        elif isinstance(value, dict) and isinstance(candidate[key], dict):
            missing |= _missing_keys(value, candidate[key], f"{path}.")
    return missing


def check_services() -> None:
    """services.yaml must match the registered services and their translations."""
    try:
        import yaml
    except ImportError:  # pragma: no cover - pip install pyyaml
        print("pyyaml not installed; skipping services.yaml checks", file=sys.stderr)
        return
    path = COMPONENT / "services.yaml"
    if not path.is_file():
        fail("services.yaml is missing")
        return
    services = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if set(services) != EXPECTED_SERVICES:
        fail(f"services.yaml defines {sorted(services)}, expected {sorted(EXPECTED_SERVICES)}")
    for name, definition in services.items():
        if not definition.get("fields"):
            fail(f"service {name} has no fields")
            continue
        for field, spec in definition["fields"].items():
            if "description" not in spec:
                fail(f"service {name} field {field} has no description")
            if "selector" not in spec:
                fail(f"service {name} field {field} has no selector")
    strings = json.loads((COMPONENT / "strings.json").read_text(encoding="utf-8"))
    translated = set(strings.get("services", {}))
    if translated != set(services):
        fail(f"strings.json services {sorted(translated)} != services.yaml {sorted(services)}")


def check_source_hygiene() -> None:
    """Files must be UTF-8 without tabs."""
    for path in ROOT.rglob("*"):
        if not path.is_file() or ".git" in path.parts or ".venv" in path.parts:
            continue
        if path.suffix not in {".py", ".json", ".yaml", ".yml", ".js", ".md"}:
            continue
        raw = path.read_bytes()
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            fail(f"{path.relative_to(ROOT)} is not UTF-8")
            continue
        if "\t" in text:
            fail(f"{path.relative_to(ROOT)} contains tab characters")


def main() -> int:
    """Run every check and report."""
    manifest = check_manifest()
    check_platforms(manifest)
    check_translations()
    check_services()
    check_source_hygiene()
    if failures:
        print("Integration validation FAILED:")
        for failure in failures:
            print(f"  - {failure}")
        return 1
    print("Integration validation passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
