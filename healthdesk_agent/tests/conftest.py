import pytest


@pytest.fixture(autouse=True)
def disable_external_llm_by_default(monkeypatch, tmp_path):
    """Keep tests offline even when the developer shell has model credentials."""

    for name in (
        "HDA_LLM_BASE_URL",
        "HDA_LLM_API_KEY",
        "HDA_LLM_MODEL",
        "DEEPSEEK_API_KEY",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HDA_PROFILE_PATH", str(tmp_path / "profile.json"))
