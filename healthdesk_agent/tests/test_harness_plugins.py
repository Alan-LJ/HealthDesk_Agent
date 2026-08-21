import pytest

from healthdesk_agent.harness import (
    CapabilityProfile,
    PluginCatalog,
    PluginManifest,
    build_builtin_catalog,
)
from healthdesk_agent.tools import HealthDeskTools, ToolDefinition, ToolRegistry


def test_builtin_profiles_resolve_dependencies_before_plugins():
    catalog = build_builtin_catalog()
    resolved = catalog.resolve_profile("polar-office")
    ids = [manifest.plugin_id for manifest in resolved]

    assert ids[0] == "hda.core.feature-contract"
    assert "hda.ble.standard-heart-rate" in ids
    assert ids.index("hda.ble.standard-heart-rate") < ids.index("hda.ble.polar-pmd")
    assert {profile.profile_id for profile in catalog.profiles()} == {
        "polar-office",
        "generic-ble",
        "ykt-s06",
        "demo",
    }


def test_catalog_rejects_untrusted_plugins_and_registration_is_reversible():
    catalog = PluginCatalog()
    with pytest.raises(PermissionError):
        catalog.register_manifest(
            PluginManifest(
                plugin_id="third-party.unknown",
                version="1.0.0",
                name="Unreviewed plugin",
                capabilities=("ble.decoder",),
                trusted_builtin=False,
            )
        )

    manifest = PluginManifest(
        plugin_id="test.builtin",
        version="1.0.0",
        name="Test built-in",
        capabilities=("test.capability",),
    )
    dispose_manifest = catalog.register_manifest(manifest)
    dispose_profile = catalog.register_profile(
        CapabilityProfile("test-profile", "Test composition", (manifest.plugin_id,))
    )
    assert catalog.resolve_profile("test-profile") == (manifest,)
    dispose_profile()
    dispose_manifest()
    assert catalog.manifests() == ()


def test_tool_registry_can_inject_and_revoke_semantic_tools():
    registry = ToolRegistry()
    dispose = registry.register(
        ToolDefinition("get_workspace_state", "Read an injected semantic state", lambda: {"ok": True})
    )
    tools = HealthDeskTools(object(), registry=registry, install_defaults=False)  # type: ignore[arg-type]

    assert tools.definitions() == [
        {"name": "get_workspace_state", "description": "Read an injected semantic state"}
    ]
    assert tools.call("get_workspace_state") == {"ok": True}
    dispose()
    with pytest.raises(ValueError, match="Unknown tool"):
        tools.call("get_workspace_state")
