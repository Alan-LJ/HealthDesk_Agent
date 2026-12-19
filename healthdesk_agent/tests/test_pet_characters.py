"""Offline desktop character checks. Never start the monitor, camera, or Agent."""

import json
import os
import shutil
import tkinter as tk
from dataclasses import replace
from unittest.mock import Mock

import pytest

from healthdesk_agent import companion, pet_portraits
from healthdesk_agent.desktop_pet import HealthDeskPet, _report_pet_startup
from healthdesk_agent.pet_characters import CHARACTERS, DEFAULT_CHARACTER_ID
from healthdesk_agent.user_profile import (
    UserProfileStore, default_profile, load_active_profile, offline_profile,
)


@pytest.fixture(autouse=True)
def isolate_pet(monkeypatch, tmp_path):
    monkeypatch.delenv("HDA_PET_ART_DIR", raising=False)
    monkeypatch.setenv("HDA_DESKTOP_DIR", str(tmp_path / "desktop-context"))


@pytest.mark.parametrize("character", [c for c in CHARACTERS.values() if c.artwork])
def test_static_portraits_fit_the_desktop_canvas(character):
    assert character.artwork == "companions.png"
    image = pet_portraits.render_portrait(character)
    assert (image.width(), image.height()) == (192, 208)
    assert all(image.pixelColor(x, y).alpha() == 0 for x in (0, 191) for y in (0, 207))
    assert all(image.pixelColor(x, 104).alpha() == 0 for x in (0, 191))
    assert image.pixelColor(92, 120).alpha() > 0
    assert pet_portraits.portrait_png(character).startswith(b"\x89PNG")


def test_external_art_is_opt_in_with_bundled_fallback(monkeypatch, tmp_path):
    character = CHARACTERS["pikachu"]
    bundled, _ = pet_portraits._load_portrait(character)
    filename, _, height = character.local_portrait
    external = tmp_path / filename
    shutil.copyfile(pet_portraits.PORTRAIT_DIR / character.artwork, external)
    assert pet_portraits._load_portrait(character)[0] == bundled
    monkeypatch.setenv("HDA_PET_ART_DIR", str(tmp_path))
    loaded, actual_height = pet_portraits._load_portrait(character)
    assert actual_height == height and loaded.width() == 1536
    assert loaded != bundled
    external.write_bytes(b"invalid local file")
    assert pet_portraits._load_portrait(character)[0] == bundled


@pytest.fixture(scope="module")
def tk_desktop():
    # PhotoImages belong to a Tcl interpreter. Keep one interpreter and one
    # real set of animation frames alive across the independent pet windows.
    try:
        root = tk.Tk()
    except tk.TclError as exc:
        if os.name != "nt" and "display" in str(exc).lower():
            pytest.skip(f"No Tk display available: {exc}")
        raise
    try:
        root.withdraw()
        loader = companion.CompanionPetBase.__new__(companion.CompanionPetBase)
        loader.root = root
        yield root, loader._load_frames()
    finally:
        root.destroy()


@pytest.fixture
def start_pet(tmp_path, monkeypatch, tk_desktop):
    root, frames = tk_desktop
    monkeypatch.setattr(tk, "Tk", lambda: tk.Toplevel(root))
    monkeypatch.setattr(HealthDeskPet, "_load_frames", lambda self: frames)
    original = tk.Toplevel.__init__

    def withdrawn_window(window, *args, **options):
        original(window, *args, **options)
        window.withdraw()

    monkeypatch.setattr(tk.Toplevel, "__init__", withdrawn_window)
    monkeypatch.setattr(companion, "PET_DATA_DIR", tmp_path / "pet")
    monkeypatch.setattr(companion, "CONFIG_PATH", tmp_path / "pet/config.json")
    monkeypatch.setattr(HealthDeskPet, "_start_runtime_services", Mock())
    monkeypatch.setattr(companion.messagebox, "showerror", Mock())
    monkeypatch.setattr(companion.messagebox, "showwarning", Mock())
    UserProfileStore().save(default_profile())
    yield HealthDeskPet
    # destroy() removes Python callbacks but leaves Tcl's timers queued.
    for timer in root.tk.call("after", "info"):
        root.tk.call("after", "cancel", timer)
    for window in root.winfo_children():
        window.destroy()
    root.update_idletasks()


def choose(pet, key):
    pet.character_menu.invoke(list(CHARACTERS).index(key))


def test_launcher_reports_real_character_menu(start_pet, tmp_path):
    pet = start_pet()
    assert sum(map(len, pet.frames.values())) == len(list(companion.ASSET_DIR.glob("*/*.png")))
    assert all((frame.width(), frame.height()) == (192, 208)
               for sequence in pet.frames.values() for frame in sequence)
    report = tmp_path / "ready.json"
    _report_pet_startup(pet, report)
    actual = json.loads(report.read_text(encoding="utf-8"))
    assert actual["pid"] == os.getpid()
    assert actual["project"] == str(companion.PROJECT_ROOT)
    assert actual["menu"] == "切换形象"
    assert actual["characters"] == [f"{c.name} · {c.role}" for c in CHARACTERS.values()]


@pytest.mark.parametrize("mode", ["work", "rest", "exercise", "meal"])
def test_manual_care_from_menu_and_chat_survives_quiet_mode(start_pet, monkeypatch, mode):
    pet = start_pet()
    choose(pet, "nuanshu")
    pet.open_chat()
    pet.chat_entry.insert(0, "草稿")
    pet.activity_mode = mode
    pet.config["reminder_messages"] = ["小加陪你喝杯水。"]
    pet._request_healthdesk = Mock()
    timer = pet.reminder_after_id
    pet.show_bubble("自动提醒")
    (automatic,) = pet._bubbles

    monkeypatch.setattr("healthdesk_agent.desktop_pet.desktop_blocked", lambda: True)
    pet.menu.invoke("现在关心我一下")
    pet._sync_desktop_quiet()
    assert not automatic.winfo_exists()
    (first,) = pet._bubbles
    assert first.winfo_exists()
    pet.study_reminder()  # Scheduled fallback must remain quiet.
    assert pet._bubbles == {first}

    button = next(w for w in pet.theme.widgets if isinstance(w, tk.Button)
                  and w.cget("text") == "现在关心我一下")
    button.invoke()
    (second,) = pet._bubbles
    assert not first.winfo_exists() and second.winfo_exists()
    label = second.winfo_children()[0].winfo_children()[0]
    message = "小加陪你喝杯水。" if mode == "work" else companion.activity_feedback(mode).message
    assert label.cget("text") == companion.personalize_text(message, pet.pet_name)
    assert pet.chat_entry.get() == "草稿" and pet.reminder_after_id == timer
    pet._request_healthdesk.assert_not_called()
    pet._close_bubble(second)
    assert not pet._bubbles


def test_select_all_characters_from_menu_and_keep_chat_and_reminders(start_pet):
    pet = start_pet()
    assert pet.character_var.get() == DEFAULT_CHARACTER_ID
    assert "切换形象" in [
        pet.menu.entrycget(i, "label") for i in range(pet.menu.index("end") + 1)
        if pet.menu.type(i) == "cascade"
    ]
    pet._show_character_icons()
    assert len(pet._character_icons) == len(CHARACTERS) == 7
    original_frames = pet.frames
    pet.open_chat()
    pet.chat_entry.insert(0, "还没发送的草稿")
    pet.play_state("waving", 20)
    reminder = pet.reminder_after_id
    tracker = pet.activity_tracker
    for key in ("nuanshu", "jingchun", "nailoong", "asong", "maituan", "pikachu", "xiaojia"):
        choose(pet, key)
        name = CHARACTERS[key].name
        assert pet.profile.character_id == pet.character_var.get() == key
        assert pet.pet_name == load_active_profile().pet_name == name
        assert pet.menu.entrycget(pet.chat_menu_index, "label") == f"和{name}聊天"
        assert name in pet.root.title() and name in pet.chat_window.title()
        assert name in pet.chat_heading.cget("text")
        assert pet.chat_entry.get() == "还没发送的草稿"
        assert pet.messages[0]["content"] == pet.client.config["system_prompt"] == pet.profile.system_prompt
        assert (pet.state, pet.frame_index) == ("idle", 0)
        assert pet.canvas.itemcget(pet.canvas_image, "image") == str(pet.frames["idle"][0])
        assert pet.activity_tracker is tracker and pet.reminder_after_id == reminder
        if key != DEFAULT_CHARACTER_ID:
            assert set(pet.frames) == {"idle"}
            pet.play_state("jumping")
            assert pet.state == "idle"
    assert pet.frames is original_frames and len(pet.frames["waving"]) > 1
    companion.messagebox.showerror.assert_not_called()


def test_restart_restores_portrait_and_custom_preferences(start_pet):
    store = UserProfileStore()
    store.save(offline_profile("圆圆", "开门见山"))
    pet = start_pet()
    choose(pet, "jingchun")
    pet.exit_app()
    restored = start_pet()
    assert restored.character_var.get() == "jingchun"
    assert restored.pet_name == "圆圆"
    assert "开门见山" in restored.messages[0]["content"]
    assert restored.canvas.itemcget(restored.canvas_image, "image") == str(restored.frames["idle"][0])
    assert restored.frames["idle"][0].transparency_get(0, 0)
    assert not restored.frames["idle"][0].transparency_get(96, 104)


@pytest.mark.parametrize("provider", ["healthdesk_agent", "openai_compatible"])
def test_chat_answer_keeps_original_sender_after_switch(start_pet, monkeypatch, provider):
    pet = start_pet()
    pet.config["chat_provider"] = provider
    pet.open_chat()
    pet.chat_entry.insert(0, "你好")
    pet._request_healthdesk = Mock()
    pet.client.chat = Mock(return_value="刚才的回答")
    monkeypatch.setattr("healthdesk_agent.desktop_pet.threading.Thread.start",
                        lambda thread: thread.run())
    pet.send_chat()
    choose(pet, "pikachu")
    if provider == "healthdesk_agent":
        completed = pet._request_healthdesk.call_args.args[1]
        completed({"output": {"summary": "刚才的回答"}}, None)
    else:
        completed, value, error = pet.agent_ui_callbacks.get_nowait()
        completed(value, error)
    assert "小加\n刚才的回答" in pet.chat_log.get("1.0", "end")
    assert CHARACTERS["pikachu"].name in pet.chat_window.title()
    assert pet.chat_entry.cget("state") == "normal"


@pytest.mark.parametrize("failure", ["save", "art"])
def test_failed_switch_preserves_menu_profile_and_portrait(start_pet, tmp_path, monkeypatch, failure):
    pet = start_pet()
    before = pet.profile_store.path.read_bytes()
    original = pet.frames
    if failure == "save":
        monkeypatch.setattr(pet.profile_store, "save", Mock(side_effect=OSError("只读")))
    else:
        monkeypatch.setattr(pet_portraits, "PORTRAIT_DIR", tmp_path)
    choose(pet, "maituan")
    assert pet.frames is original
    assert pet.character_var.get() == pet.profile.character_id == DEFAULT_CHARACTER_ID
    assert before == pet.profile_store.path.read_bytes()
    companion.messagebox.showerror.assert_called_once()


def test_missing_art_on_startup_preserves_saved_selection(start_pet, tmp_path, monkeypatch):
    store = UserProfileStore()
    store.save(replace(default_profile(), character_id="pikachu"))
    monkeypatch.setattr(pet_portraits, "PORTRAIT_DIR", tmp_path)
    pet = start_pet()
    assert pet.character_var.get() == DEFAULT_CHARACTER_ID
    assert "waving" in pet.frames
    assert store.load().character_id == "pikachu"
    assert pet.pet_name == load_active_profile().pet_name == CHARACTERS["pikachu"].name
    companion.messagebox.showwarning.assert_called_once()
    choose(pet, "xiaojia")
    assert store.load().character_id == DEFAULT_CHARACTER_ID
