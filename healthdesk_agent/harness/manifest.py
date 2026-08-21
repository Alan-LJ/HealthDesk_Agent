"""Small, trusted plugin catalog inspired by capability-oriented harnesses.

This module deliberately does not load Python modules.  It describes reviewed
built-ins and resolves their dependencies; process-level permissions, dynamic
installation and hot reload are outside the current trust boundary.
"""

from __future__ import annotations

import re
import threading
from dataclasses import dataclass
from typing import Callable


_IDENTIFIER = re.compile(r"^[a-z0-9](?:[a-z0-9._-]{0,127})$")
_FEATURE_TYPES = frozenset({"ppg_vital", "environment", "posture", "sensor_health"})


def _validate_identifier(value: str, label: str) -> None:
    if not _IDENTIFIER.fullmatch(value):
        raise ValueError(f"Invalid {label}: {value!r}")


@dataclass(frozen=True, slots=True)
class PluginManifest:
    """Auditable metadata for one built-in capability provider."""

    plugin_id: str
    version: str
    name: str
    capabilities: tuple[str, ...]
    permissions: tuple[str, ...] = ()
    dependencies: tuple[str, ...] = ()
    output_feature_types: tuple[str, ...] = ()
    trusted_builtin: bool = True

    def __post_init__(self) -> None:
        _validate_identifier(self.plugin_id, "plugin id")
        if not self.version.strip() or not self.name.strip():
            raise ValueError("Plugin version and name must not be empty")
        if not self.capabilities:
            raise ValueError(f"Plugin {self.plugin_id!r} must declare a capability")
        for value in (*self.capabilities, *self.permissions, *self.dependencies):
            _validate_identifier(value, "manifest identifier")
        unsupported = set(self.output_feature_types) - _FEATURE_TYPES
        if unsupported:
            raise ValueError(
                f"Plugin {self.plugin_id!r} declares unsupported feature types: "
                f"{sorted(unsupported)}"
            )


@dataclass(frozen=True, slots=True)
class CapabilityProfile:
    """A named, deterministic composition of reviewed plugins."""

    profile_id: str
    description: str
    plugins: tuple[str, ...]

    def __post_init__(self) -> None:
        _validate_identifier(self.profile_id, "profile id")
        if not self.description.strip() or not self.plugins:
            raise ValueError("Capability profile needs a description and plugins")
        for plugin_id in self.plugins:
            _validate_identifier(plugin_id, "plugin id")


class PluginCatalog:
    """Thread-safe static registry with reversible registration effects."""

    def __init__(self, *, allow_untrusted: bool = False) -> None:
        self.allow_untrusted = allow_untrusted
        self._manifests: dict[str, PluginManifest] = {}
        self._profiles: dict[str, CapabilityProfile] = {}
        self._lock = threading.RLock()

    def register_manifest(self, manifest: PluginManifest) -> Callable[[], None]:
        if not manifest.trusted_builtin and not self.allow_untrusted:
            raise PermissionError(
                "External plugin loading is disabled; only reviewed built-ins are accepted"
            )
        with self._lock:
            if manifest.plugin_id in self._manifests:
                raise ValueError(f"Plugin already registered: {manifest.plugin_id}")
            self._manifests[manifest.plugin_id] = manifest

        def dispose() -> None:
            with self._lock:
                if self._manifests.get(manifest.plugin_id) is manifest:
                    self._manifests.pop(manifest.plugin_id, None)

        return dispose

    def register_profile(self, profile: CapabilityProfile) -> Callable[[], None]:
        with self._lock:
            if profile.profile_id in self._profiles:
                raise ValueError(f"Profile already registered: {profile.profile_id}")
            self._profiles[profile.profile_id] = profile

        def dispose() -> None:
            with self._lock:
                if self._profiles.get(profile.profile_id) is profile:
                    self._profiles.pop(profile.profile_id, None)

        return dispose

    def manifests(self) -> tuple[PluginManifest, ...]:
        with self._lock:
            return tuple(self._manifests.values())

    def profiles(self) -> tuple[CapabilityProfile, ...]:
        with self._lock:
            return tuple(self._profiles.values())

    def resolve_profile(self, profile_id: str) -> tuple[PluginManifest, ...]:
        """Resolve dependencies before dependants and reject cycles/missing IDs."""

        with self._lock:
            profile = self._profiles.get(profile_id)
            manifests = dict(self._manifests)
        if profile is None:
            available = ", ".join(item.profile_id for item in self.profiles())
            raise ValueError(f"Unknown capability profile: {profile_id}. Available: {available}")

        resolved: list[PluginManifest] = []
        resolved_ids: set[str] = set()
        visiting: set[str] = set()

        def visit(plugin_id: str) -> None:
            if plugin_id in resolved_ids:
                return
            if plugin_id in visiting:
                raise ValueError(f"Cyclic plugin dependency at {plugin_id}")
            manifest = manifests.get(plugin_id)
            if manifest is None:
                raise ValueError(f"Missing plugin dependency: {plugin_id}")
            visiting.add(plugin_id)
            for dependency in manifest.dependencies:
                visit(dependency)
            visiting.remove(plugin_id)
            resolved_ids.add(plugin_id)
            resolved.append(manifest)

        for plugin_id in profile.plugins:
            visit(plugin_id)
        return tuple(resolved)
