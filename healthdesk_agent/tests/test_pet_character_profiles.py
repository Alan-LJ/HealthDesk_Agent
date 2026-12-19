"""Offline role switching, profile preservation and pet-only startup."""

import json
from dataclasses import replace
from unittest.mock import Mock

import pytest

from healthdesk_agent import desktop_pet
from healthdesk_agent.pet_characters import CHARACTERS, DEFAULT_CHARACTER_ID
from healthdesk_agent.profile_ui import _preview_text
from healthdesk_agent.user_profile import (
    DEFAULT_PET_NAME,
    DEFAULT_STYLE_DESCRIPTION,
    UserProfileStore,
    default_profile,
    generate_profile,
    load_active_profile,
)


@pytest.mark.parametrize("character_id", CHARACTERS)
def test_defaults_follow_character_without_overwriting_preferences(tmp_path, character_id):
    store = UserProfileStore(tmp_path / "profile.json")
    profile = replace(default_profile(), character_id=character_id)
    store.save(profile)

    raw = store.load()
    assert raw.character_id == character_id
    assert raw.pet_name == DEFAULT_PET_NAME
    assert raw.style_description == DEFAULT_STYLE_DESCRIPTION
    active = load_active_profile()
    character = CHARACTERS[character_id]
    assert active == raw.effective() == active.effective()
    assert active.character_id == character_id
    assert active.pet_name == character.name
    assert active.style_description == character.style
    assert active.system_prompt.startswith(f"你叫{character.name}")
    assert character.style.rstrip("。") in active.system_prompt
    assert character.name in active.sample_greeting
    assert active.system_prompt in _preview_text(raw)
    assert active.system_prompt == json.loads(store.path.read_text(encoding="utf-8"))["system_prompt"]
    if character_id != DEFAULT_CHARACTER_ID:
        assert DEFAULT_PET_NAME not in _preview_text(raw)


def test_name_and_style_follow_independently_and_restore_reviewed_text(tmp_path):
    store = UserProfileStore(tmp_path / "profile.json")
    original = replace(
        default_profile(),
        style_description="语气简短",
        generation_mode="llm",
        rewritten_style=f"{DEFAULT_PET_NAME}不绕弯子",
        persona_instructions=f"{DEFAULT_PET_NAME}使用短句，先说结论",
        sample_greeting=f"{DEFAULT_PET_NAME}在这里。",
    )
    store.save(replace(original, character_id="jingchun"))
    active = load_active_profile()
    assert active.style_description == original.style_description
    assert active.generation_mode == "llm"
    assert f"{CHARACTERS['jingchun'].name}使用短句，先说结论" in active.system_prompt
    assert DEFAULT_PET_NAME not in _preview_text(store.load())
    assert store.load().persona_instructions == original.persona_instructions
    store.save(replace(store.load(), character_id=DEFAULT_CHARACTER_ID))
    assert load_active_profile().system_prompt == original.system_prompt

    custom = generate_profile("团团", DEFAULT_STYLE_DESCRIPTION, force_offline=True)
    store.save(replace(custom, character_id="jingchun"))
    assert load_active_profile().pet_name == "团团"
    assert load_active_profile().style_description == CHARACTERS["jingchun"].style
    both = generate_profile("团团", "简洁清楚", force_offline=True)
    store.save(replace(both, character_id="pikachu"))
    assert load_active_profile().system_prompt == both.system_prompt


@pytest.mark.parametrize("bad_id", [None, "../other", ["jingchun"]])
def test_missing_or_invalid_character_preserves_existing_profile(tmp_path, bad_id):
    store = UserProfileStore(tmp_path / "profile.json")
    custom = generate_profile("团团", "简洁清楚", force_offline=True)
    payload = custom.to_dict()
    if bad_id is None:
        payload.pop("character_id")
    else:
        payload["character_id"] = bad_id
    store.path.write_text(json.dumps(payload), encoding="utf-8")
    assert store.load() == load_active_profile() == custom
    assert json.loads(store.path.read_text(encoding="utf-8")) == payload


def test_pet_only_launch_reveals_pet_without_opening_usage_or_changing_preferences(monkeypatch):
    monkeypatch.setattr(desktop_pet, "_acquire_desktop_pet_instance", lambda: True)
    pet = Mock(profile_needs_onboarding=False)
    monkeypatch.setattr(desktop_pet, "HealthDeskPet", lambda url: pet)
    desktop_pet.main(show_pet=True)
    pet.wake_pet.assert_called_once_with(hold_ms=120_000, immediate=True)
    pet.root.after_idle.assert_not_called()
    pet.run.assert_called_once()
