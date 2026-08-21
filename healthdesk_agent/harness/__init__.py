"""Trusted capability metadata and static composition profiles."""

from .manifest import CapabilityProfile, PluginCatalog, PluginManifest
from .profiles import DEFAULT_CAPABILITY_PROFILE, build_builtin_catalog

__all__ = [
    "CapabilityProfile",
    "DEFAULT_CAPABILITY_PROFILE",
    "PluginCatalog",
    "PluginManifest",
    "build_builtin_catalog",
]
