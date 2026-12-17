import os

import pytest


@pytest.fixture(autouse=True)
def disable_external_llm_by_default(monkeypatch, tmp_path):
    """Keep tests offline even when the developer shell has model credentials."""

    # Avoid downloading the memory model during an agent's timed planning loop.
    monkeypatch.setenv("HDA_MEMORY_DENSE", "0")

    for name in (
        "HDA_LLM_BASE_URL",
        "HDA_LLM_API_KEY",
        "HDA_LLM_MODEL",
        "HDA_LLM_THINKING_MODE",
        "HDA_LLM_REASONING_EFFORT",
        "HDA_LLM_MAX_OUTPUT_TOKENS",
        "DEEPSEEK_API_KEY",
        "HDA_VLM_BASE_URL",
        "HDA_VLM_API_KEY",
        "HDA_VLM_MODEL",
        "HDA_VISUAL_REMOTE_ENABLED",
        "HDA_VLM_INPUT_USD_PER_1M",
        "HDA_VLM_OUTPUT_USD_PER_1M",
        "HDA_VISUAL_EMBEDDING_BASE_URL",
        "HDA_VISUAL_EMBEDDING_API_KEY",
        "HDA_VISUAL_EMBEDDING_MODEL",
        "HDA_VISUAL_EMBEDDING_REMOTE_ENABLED",
    ):
        monkeypatch.delenv(name, raising=False)
    def process_environment(name: str) -> str:
        return str(os.getenv(name) or "").strip()
    monkeypatch.setattr(
        "healthdesk_agent.reasoner.read_environment_variable",
        process_environment,
    )
    monkeypatch.setattr(
        "healthdesk_agent.user_profile.read_environment_variable",
        process_environment,
    )
    monkeypatch.setattr(
        "healthdesk_agent.companion.read_environment_variable",
        process_environment,
    )
    monkeypatch.setenv("HDA_PROFILE_PATH", str(tmp_path / "profile.json"))
