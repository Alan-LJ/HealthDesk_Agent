"""Reviewed manifests and deployment profiles shipped with HealthDesk."""

from __future__ import annotations

from .manifest import CapabilityProfile, PluginCatalog, PluginManifest


DEFAULT_CAPABILITY_PROFILE = "polar-office"


BUILTIN_MANIFESTS = (
    PluginManifest(
        plugin_id="hda.core.feature-contract",
        version="1.0.0",
        name="HealthDesk trusted FeatureEnvelope contract",
        capabilities=("feature.validation",),
        output_feature_types=("ppg_vital", "environment", "posture", "sensor_health"),
    ),
    PluginManifest(
        plugin_id="hda.tools.semantic-health",
        version="1.0.0",
        name="HealthDesk semantic health tools",
        capabilities=("agent.semantic-tools",),
        permissions=("health.features.read", "health.history.read"),
        dependencies=("hda.core.feature-contract",),
    ),
    PluginManifest(
        plugin_id="hda.ble.standard-heart-rate",
        version="1.0.0",
        name="Bluetooth Heart Rate GATT decoder",
        capabilities=("ble.gatt-decoder",),
        permissions=("ble.gatt.notify",),
        dependencies=("hda.core.feature-contract",),
        output_feature_types=("ppg_vital",),
    ),
    PluginManifest(
        plugin_id="hda.ble.polar-pmd",
        version="1.0.0",
        name="Polar PMD built-in protocol decoder",
        capabilities=("ble.advertisement-matcher", "ble.gatt-decoder"),
        permissions=("ble.scan", "ble.gatt.notify", "ble.gatt.write"),
        dependencies=("hda.core.feature-contract", "hda.ble.standard-heart-rate"),
        output_feature_types=("ppg_vital",),
    ),
    PluginManifest(
        plugin_id="hda.ble.ess",
        version="1.0.0",
        name="Bluetooth Environmental Sensing GATT decoder",
        capabilities=("ble.gatt-decoder",),
        permissions=("ble.gatt.read", "ble.gatt.notify"),
        dependencies=("hda.core.feature-contract",),
        output_feature_types=("environment",),
    ),
    PluginManifest(
        plugin_id="hda.ble.bthome-v2",
        version="1.0.0",
        name="BTHome v2 advertisement decoder",
        capabilities=("ble.advertisement-decoder",),
        permissions=("ble.scan",),
        dependencies=("hda.core.feature-contract",),
        output_feature_types=("environment", "sensor_health"),
    ),
    PluginManifest(
        plugin_id="hda.ble.ykt-s06",
        version="1.0.0",
        name="YKT-S06 private advertisement decoder",
        capabilities=("ble.advertisement-decoder",),
        permissions=("ble.scan",),
        dependencies=("hda.core.feature-contract",),
        output_feature_types=("environment", "sensor_health"),
    ),
    PluginManifest(
        plugin_id="hda.ble.demo-advertisement",
        version="1.0.0",
        name="HealthDesk deterministic demo advertisement decoder",
        capabilities=("ble.advertisement-decoder",),
        permissions=("ble.scan",),
        dependencies=("hda.core.feature-contract",),
        output_feature_types=("environment",),
    ),
)


BUILTIN_PROFILES = (
    CapabilityProfile(
        profile_id="polar-office",
        description="Polar HR/PMD plus ESS, BTHome and YKT-S06 office sensors",
        plugins=(
            "hda.tools.semantic-health",
            "hda.ble.polar-pmd",
            "hda.ble.ess",
            "hda.ble.bthome-v2",
            "hda.ble.ykt-s06",
        ),
    ),
    CapabilityProfile(
        profile_id="generic-ble",
        description="Standard Heart Rate plus common ESS and broadcast sensors",
        plugins=(
            "hda.tools.semantic-health",
            "hda.ble.standard-heart-rate",
            "hda.ble.ess",
            "hda.ble.bthome-v2",
            "hda.ble.ykt-s06",
        ),
    ),
    CapabilityProfile(
        profile_id="ykt-s06",
        description="YKT-S06 private advertisements plus standard ESS GATT",
        plugins=(
            "hda.tools.semantic-health",
            "hda.ble.ess",
            "hda.ble.ykt-s06",
        ),
    ),
    CapabilityProfile(
        profile_id="demo",
        description="Offline deterministic advertisement demo",
        plugins=("hda.tools.semantic-health", "hda.ble.demo-advertisement"),
    ),
)


def build_builtin_catalog() -> PluginCatalog:
    catalog = PluginCatalog(allow_untrusted=False)
    for manifest in BUILTIN_MANIFESTS:
        catalog.register_manifest(manifest)
    for profile in BUILTIN_PROFILES:
        catalog.register_profile(profile)
    return catalog
