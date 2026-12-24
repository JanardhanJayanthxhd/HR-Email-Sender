from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from src.health import run_startup_health_check


@pytest.mark.asyncio
async def test_startup_health_check_verifies_resume_and_llm(tmp_path):
    (tmp_path / "resume.pdf").write_bytes(b"fake")
    settings = SimpleNamespace(
        resume_dir=tmp_path,
        llm_provider="ollama",
        llm_model="test-model",
    )
    llm = MagicMock()
    llm.ainvoke = AsyncMock()

    with patch("src.health.get_llm", return_value=llm):
        await run_startup_health_check(settings)

    llm.ainvoke.assert_awaited_once_with("Reply with OK.")


@pytest.mark.asyncio
async def test_startup_health_check_fails_without_resume(tmp_path):
    settings = SimpleNamespace(
        resume_dir=tmp_path,
        llm_provider="ollama",
        llm_model="test-model",
    )
    llm = MagicMock()
    llm.ainvoke = AsyncMock()

    with (
        patch("src.health.get_llm", return_value=llm),
        pytest.raises(RuntimeError, match="no PDF resume found"),
    ):
        await run_startup_health_check(settings)

    llm.ainvoke.assert_awaited_once()


@pytest.mark.asyncio
async def test_startup_health_check_fails_when_llm_does_not_respond(tmp_path):
    (tmp_path / "resume.pdf").write_bytes(b"fake")
    settings = SimpleNamespace(
        resume_dir=tmp_path,
        llm_provider="ollama",
        llm_model="test-model",
    )
    llm = MagicMock()
    llm.ainvoke = AsyncMock(side_effect=ConnectionError("offline"))

    with (
        patch("src.health.get_llm", return_value=llm),
        pytest.raises(RuntimeError, match="configured LLM is not responding"),
    ):
        await run_startup_health_check(settings)
