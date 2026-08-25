import pytest


@pytest.fixture(autouse=True)
def disable_external_llm_by_default(monkeypatch, tmp_path):
    """Keep tests offline even when the developer shell has model credentials."""

    for name in (
        "HDA_LLM_BASE_URL",
        "HDA_LLM_API_KEY",
        "HDA_LLM_MODEL",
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
    monkeypatch.setenv("HDA_PROFILE_PATH", str(tmp_path / "profile.json"))
