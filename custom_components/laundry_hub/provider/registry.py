"""Provider plugin registry: in-tree providers, entry points and drop-ins.

A provider plugin is any Python class subclassing
:class:`~.base.LaundryProvider` that declares a non-empty ``provider_id``. The
registry knows how to find such classes in three places:

``builtin``
    Shipped inside this integration (``custom_components/laundry_hub/providers``).
``entry_point``
    Installed separately as a distribution exposing the entry point group
    ``laundry_hub.providers``. This is the supported way to add a vendor without
    forking the integration.
``dropin``
    A single ``.py`` file in ``config/custom_components/laundry_hub/providers/``
    that defines ``PROVIDER_CLASS``. Zero packaging, useful for one-offs.

Discovery is lazy: importing this module never imports a provider module, so a
broken third-party plugin cannot stop Home Assistant from starting.
"""

from __future__ import annotations

import importlib
import importlib.util
import logging
import sys
from dataclasses import dataclass
from importlib.metadata import EntryPoint, entry_points
from pathlib import Path
from typing import Any

from .base import LaundryError, LaundryProvider

_LOGGER = logging.getLogger(__name__)

PROVIDER_ENTRY_POINT_GROUP = "laundry_hub.providers"
"""Entry point group a third-party provider distribution registers itself in."""

BUILTIN_PROVIDERS: dict[str, str] = {
    # provider_id: "module:ClassName"
    "kombine_flex": "..providers.kombine_flex:KombineFlexProvider",
    "rco_vision": "..providers.rco_vision:RcoVisionProvider",
    "payperwash": "..providers.payperwash:PayPerWashProvider",
}
"""Providers shipped with the integration. Kept as strings so imports stay lazy."""


class ProviderNotFoundError(LaundryError):
    """No provider plugin is registered under the requested id."""


class ProviderLoadError(LaundryError):
    """A provider plugin exists but could not be imported or is not a provider."""


@dataclass(frozen=True, slots=True)
class ProviderInfo:
    """Discovery metadata for one provider plugin."""

    provider_id: str
    name: str
    source: str
    target: str
    version: str = ""
    description: str = ""

    @property
    def capabilities(self) -> dict[str, bool]:
        """Return the provider's capability flags (empty if it cannot be loaded)."""
        try:
            cls = get_provider_class(self.provider_id)
        except LaundryError:
            return {}
        from dataclasses import fields

        return {
            field.name: bool(getattr(cls.capabilities, field.name))
            for field in fields(cls.capabilities)
        }


def _iter_entry_points() -> list[EntryPoint]:
    """Return entry points for the provider group across Python versions."""
    eps = entry_points()
    if hasattr(eps, "select"):  # Python 3.10+
        return list(eps.select(group=PROVIDER_ENTRY_POINT_GROUP))
    return list(eps.get(PROVIDER_ENTRY_POINT_GROUP, ()))  # pragma: no cover - legacy


def _dropin_dir() -> Path:
    """Return the directory scanned for drop-in provider modules."""
    return Path(__file__).resolve().parent.parent / "providers"


def discover(dropin_dir: Path | None = None) -> dict[str, ProviderInfo]:
    """Return every known provider keyed by ``provider_id``.

    Later sources win over earlier ones in this order: builtin, drop-in,
    entry point. That lets a site override a bundled provider with a local
    build without uninstalling anything.
    """
    found: dict[str, ProviderInfo] = {}

    for provider_id, target in BUILTIN_PROVIDERS.items():
        found[provider_id] = ProviderInfo(
            provider_id=provider_id,
            name=_name_from_target(target, provider_id),
            source="builtin",
            target=target,
        )

    directory = dropin_dir or _dropin_dir()
    if directory.is_dir():
        for path in sorted(directory.glob("*.py")):
            if path.name.startswith("_"):
                continue
            provider_id = path.stem
            if provider_id in BUILTIN_PROVIDERS:
                continue
            found[provider_id] = ProviderInfo(
                provider_id=provider_id,
                name=provider_id.replace("_", " ").title(),
                source="dropin",
                target=f"{path}",
            )

    for entry_point in _iter_entry_points():
        name = entry_point.name
        if not name:
            continue
        provider_id = str(name)
        found[provider_id] = ProviderInfo(
            provider_id=provider_id,
            name=provider_id.replace("_", " ").title(),
            source="entry_point",
            target=f"{entry_point.value}",
        )

    resolved: dict[str, ProviderInfo] = {}
    for provider_id, info in found.items():
        resolved[provider_id] = _with_metadata(info)
    return resolved


def _name_from_target(target: str, fallback: str) -> str:
    """Best-effort human name from a ``module:Class`` target."""
    return fallback.replace("_", " ").title()


def _with_metadata(info: ProviderInfo) -> ProviderInfo:
    """Return ``info`` enriched with the provider's declared name/version.

    Resolves the target directly (never through :func:`get_provider_class`) so
    discovery cannot recurse into itself.
    """
    try:
        obj = _load_target(info.target, __package__ or "custom_components.laundry_hub.provider")
        if hasattr(obj, "PROVIDER_CLASS"):
            obj = obj.PROVIDER_CLASS
        if not (isinstance(obj, type) and issubclass(obj, LaundryProvider)):
            raise ProviderLoadError(f"{info.provider_id} is not a LaundryProvider subclass")
        cls = obj
    except LaundryError as err:
        _LOGGER.debug("Provider %s could not be inspected: %s", info.provider_id, err)
        return info
    except Exception as err:
        _LOGGER.debug("Provider %s could not be inspected: %s", info.provider_id, err)
        return info
    return ProviderInfo(
        provider_id=info.provider_id,
        name=cls.display_name or info.name,
        source=info.source,
        target=info.target,
        version=cls.version,
        description=(cls.__doc__ or "").strip().splitlines()[0] if cls.__doc__ else "",
    )


def _load_target(target: str, package: str) -> Any:
    """Import and return the object referenced by ``target``.

    Accepts ``"module:attribute"``, a plain module path, or an absolute path to a
    ``.py`` file (drop-in providers).
    """
    if target.endswith(".py") and ("/" in target or "\\" in target):
        path = Path(target)
        module_name = f"laundry_hub_dropin_{path.stem}"
        if module_name in sys.modules:
            return sys.modules[module_name]
        spec = importlib.util.spec_from_file_location(module_name, path)
        if spec is None or spec.loader is None:  # pragma: no cover - defensive
            raise ProviderLoadError(f"Cannot load provider file {path}")
        module = importlib.util.module_from_spec(spec)
        sys.modules[module_name] = module
        spec.loader.exec_module(module)
        return module

    module_path, _, attribute = target.partition(":")
    module = importlib.import_module(module_path, package)
    if not attribute:
        return module
    try:
        return getattr(module, attribute)
    except AttributeError as err:
        raise ProviderLoadError(f"{module_path} has no attribute {attribute!r}") from err


def get_provider_class(
    provider_id: str, *, dropin_dir: Path | None = None, package: str = __package__
) -> type[LaundryProvider]:
    """Return the provider class registered under ``provider_id``.

    Raises :class:`ProviderNotFoundError` when the id is unknown and
    :class:`ProviderLoadError` when the module fails to import or does not expose
    a valid provider class.
    """
    if provider_id in BUILTIN_PROVIDERS:
        target = BUILTIN_PROVIDERS[provider_id]
        package_name = "custom_components.laundry_hub.provider"
        try:
            obj = _load_target(target, package_name)
        except ModuleNotFoundError:
            obj = _load_target(target, package)
    else:
        known = discover(dropin_dir)
        if provider_id not in known:
            raise ProviderNotFoundError(f"Unknown laundry provider {provider_id!r}")
        info = known[provider_id]
        try:
            obj = _load_target(info.target, package)
        except Exception as err:
            raise ProviderLoadError(f"Provider {provider_id!r} failed to import: {err}") from err
        if hasattr(obj, "PROVIDER_CLASS"):
            obj = obj.PROVIDER_CLASS

    if isinstance(obj, type) and issubclass(obj, LaundryProvider):
        if not obj.provider_id:
            obj.provider_id = provider_id
        return obj
    raise ProviderLoadError(
        f"Provider target for {provider_id!r} is not a LaundryProvider subclass: {obj!r}"
    )


def create_provider(
    provider_id: str,
    config: dict[str, Any],
    *,
    session: Any = None,
    options: dict[str, Any] | None = None,
    dropin_dir: Path | None = None,
    package: str = __package__,
) -> LaundryProvider:
    """Instantiate a provider by id with the given config."""
    cls = get_provider_class(provider_id, dropin_dir=dropin_dir, package=package)
    return cls(config, session=session, options=options)


def provider_choices(dropin_dir: Path | None = None) -> list[tuple[str, str]]:
    """Return ``(provider_id, display_name)`` pairs for the config flow."""
    return sorted(
        ((info.provider_id, info.name) for info in discover(dropin_dir).values()),
        key=lambda item: item[1].lower(),
    )
