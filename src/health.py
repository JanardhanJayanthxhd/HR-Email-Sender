from src.config import Settings
from src.llm.factory import get_llm
from src.logger import log


async def run_startup_health_check(settings: Settings) -> None:
    """Verify that a resume exists and the configured LLM can respond."""
    errors = []

    try:
        resumes = [path for path in settings.resume_dir.glob("*.pdf") if path.is_file()]
    except OSError:
        log.exception("Startup health check could not read the resume directory")
        errors.append("resume directory is not accessible")
    else:
        if resumes:
            log.info("Startup health check passed: resumes found", resume_count=len(resumes))
        else:
            log.error("Startup health check failed: no PDF resumes found")
            errors.append("no PDF resume found")

    try:
        await get_llm(settings).ainvoke("Reply with OK.")
    except Exception:
        log.exception(
            "Startup health check failed: configured LLM is not responding",
            provider=settings.llm_provider,
            model=settings.llm_model,
        )
        errors.append("configured LLM is not responding")
    else:
        log.info(
            "Startup health check passed: configured LLM responded",
            provider=settings.llm_provider,
            model=settings.llm_model,
        )

    if errors:
        raise RuntimeError("Startup health check failed: " + "; ".join(errors))
