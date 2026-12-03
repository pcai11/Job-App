"""FastAPI application factory.

Run with: python -m src.api   (binds 127.0.0.1 only; see src/api/__main__.py)

Security model: this is a single-user, local-only service with no
authentication. It exposes the candidate profile (including contact details),
so it must only be reachable from this machine: it binds to loopback by
default, only accepts loopback Host headers (DNS-rebinding defence), and only
allows CORS from the local Vite dev server.
"""

from __future__ import annotations

import logging
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from openai import OpenAIError

from src.answer_generation import AnswerGenerationError
from src.api.deps import MissingAPIKeyError, shutdown_browser_manager
from src.api.routers import answers, application, builtin, config, discovery, jobs, meta, uploads, validation, workflow
from src.application_answers import AnswerNotFoundError, AnswerRuleError, AnswerValidationError
from src.browser.autofill import AutofillRefusedError
from src.browser.inspection import InspectionError
from src.browser.session import (
    BrowserLaunchError,
    BrowserNotInstalledError,
    BrowserProfileError,
    BrowserProfileInUseError,
    BrowserUnavailableError,
    InvalidStartURLError,
)
from src.matcher import MatchResponseError
from src.profile import ConfigurationError
from src.storage import (
    DuplicateJobError,
    InvalidApplicationDateError,
    InvalidJobURLError,
    JobNotFoundError,
)
from src.storage import AlreadyAppliedError

logger = logging.getLogger(__name__)

FRONTEND_DIST = Path(__file__).resolve().parents[2] / "frontend" / "dist"
DEFAULT_ALLOWED_HOSTS = "localhost,127.0.0.1"


def _allowed_hosts() -> list[str]:
    configured = os.environ.get("JOB_AGENT_ALLOWED_HOSTS", DEFAULT_ALLOWED_HOSTS)
    return [host.strip() for host in configured.split(",") if host.strip()]


def _error(status_code: int, message: str) -> JSONResponse:
    return JSONResponse(status_code=status_code, content={"detail": message})


@asynccontextmanager
async def _lifespan(_: FastAPI) -> AsyncIterator[None]:
    yield
    # A browser the dashboard opened must not outlive the server (and keep the profile locked).
    await run_in_threadpool(shutdown_browser_manager)


def create_app() -> FastAPI:
    load_dotenv()
    app = FastAPI(title="Job Agent API", version="0.2.0", lifespan=_lifespan)

    # Added first so it sits inside CORS: a 500 produced here still carries CORS
    # headers and the browser can read the message instead of a network error.
    @app.middleware("http")
    async def internal_error_boundary(request: Request, call_next):
        try:
            return await call_next(request)
        except Exception:
            logger.exception("Unhandled error for %s %s", request.method, request.url.path)
            return _error(500, "Internal server error.")

    app.add_middleware(
        CORSMiddleware,
        allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=_allowed_hosts())

    @app.exception_handler(JobNotFoundError)
    async def not_found(_: Request, exc: JobNotFoundError) -> JSONResponse:
        return _error(404, str(exc))

    @app.exception_handler(AlreadyAppliedError)
    async def already_applied(_: Request, exc: AlreadyAppliedError) -> JSONResponse:
        return _error(409, str(exc))

    @app.exception_handler(DuplicateJobError)
    async def duplicate(_: Request, exc: DuplicateJobError) -> JSONResponse:
        return _error(409, str(exc))

    # Only the specific, user-correctable errors are mapped to 422. A blanket
    # ValueError handler would also hide internal bugs and pydantic
    # ValidationErrors raised while reading stored data as client errors.
    @app.exception_handler(InvalidJobURLError)
    async def invalid_url(_: Request, exc: InvalidJobURLError) -> JSONResponse:
        return _error(422, str(exc))

    @app.exception_handler(InvalidApplicationDateError)
    async def invalid_date(_: Request, exc: InvalidApplicationDateError) -> JSONResponse:
        return _error(422, str(exc))

    @app.exception_handler(ConfigurationError)
    async def bad_configuration(_: Request, exc: ConfigurationError) -> JSONResponse:
        return _error(422, str(exc))

    @app.exception_handler(MissingAPIKeyError)
    async def missing_key(_: Request, exc: MissingAPIKeyError) -> JSONResponse:
        return _error(503, str(exc))

    @app.exception_handler(OpenAIError)
    async def openai_failure(_: Request, exc: OpenAIError) -> JSONResponse:
        return _error(502, f"Job scoring failed: {exc}")

    @app.exception_handler(MatchResponseError)
    async def bad_match(_: Request, exc: MatchResponseError) -> JSONResponse:
        return _error(502, f"Job scoring failed: {exc}")

    # Browser problems each get their own status so the dashboard can say what to do.
    @app.exception_handler(InvalidStartURLError)
    async def unopenable_url(_: Request, exc: InvalidStartURLError) -> JSONResponse:
        return _error(422, f"This job's application URL can't be opened: {exc}")

    @app.exception_handler(BrowserProfileInUseError)
    async def browser_in_use(_: Request, exc: BrowserProfileInUseError) -> JSONResponse:
        return _error(409, str(exc))

    @app.exception_handler(BrowserNotInstalledError)
    async def browser_not_installed(_: Request, exc: BrowserNotInstalledError) -> JSONResponse:
        return _error(503, str(exc))

    @app.exception_handler(BrowserUnavailableError)
    async def browser_unavailable(_: Request, exc: BrowserUnavailableError) -> JSONResponse:
        return _error(503, str(exc))

    @app.exception_handler(BrowserProfileError)
    async def browser_profile_unusable(_: Request, exc: BrowserProfileError) -> JSONResponse:
        return _error(422, str(exc))

    @app.exception_handler(InspectionError)
    async def inspection_failed(_: Request, exc: InspectionError) -> JSONResponse:
        return _error(502, str(exc))  # the application page itself did not load or could not be read

    # Application answers: the user's own mistakes are 4xx; an AI failure is a gateway error.
    @app.exception_handler(AnswerNotFoundError)
    async def answer_not_found(_: Request, exc: AnswerNotFoundError) -> JSONResponse:
        return _error(404, str(exc))

    @app.exception_handler(AnswerRuleError)
    async def answer_rule(_: Request, exc: AnswerRuleError) -> JSONResponse:
        return _error(409, str(exc))

    @app.exception_handler(AnswerValidationError)
    async def answer_invalid(_: Request, exc: AnswerValidationError) -> JSONResponse:
        return _error(422, str(exc))

    @app.exception_handler(AnswerGenerationError)
    async def answer_generation_failed(_: Request, exc: AnswerGenerationError) -> JSONResponse:
        return _error(502, f"AI answer suggestion failed: {exc}")

    @app.exception_handler(AutofillRefusedError)
    async def autofill_refused(_: Request, exc: AutofillRefusedError) -> JSONResponse:
        return _error(409, str(exc))  # the page or form is not what was inspected; nothing was typed or uploaded

    @app.exception_handler(BrowserLaunchError)
    async def browser_launch_failed(_: Request, exc: BrowserLaunchError) -> JSONResponse:
        return _error(500, str(exc))  # the message is already a short, sanitized summary

    app.include_router(meta.router)
    app.include_router(jobs.router)
    app.include_router(builtin.router)
    app.include_router(config.router)
    app.include_router(discovery.router)
    app.include_router(application.router)
    app.include_router(answers.router)
    app.include_router(uploads.router)
    app.include_router(workflow.router)
    app.include_router(validation.router)

    if FRONTEND_DIST.is_dir():
        app.mount("/assets", StaticFiles(directory=FRONTEND_DIST / "assets"), name="assets")

        @app.get("/{path:path}", include_in_schema=False)
        def spa(path: str) -> FileResponse:
            if path.startswith("api/"):
                raise HTTPException(status_code=404, detail="Not found")
            candidate = (FRONTEND_DIST / path).resolve()
            if path and candidate.is_file() and FRONTEND_DIST in candidate.parents:
                return FileResponse(candidate)
            return FileResponse(FRONTEND_DIST / "index.html")

    return app


app = create_app()
