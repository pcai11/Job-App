"""Typer command line interface for local job and application management."""

from __future__ import annotations

import os
import shutil
from datetime import date
from pathlib import Path
from typing import NoReturn

import typer
from dotenv import load_dotenv
from openai import OpenAI, OpenAIError
from rich.console import Console
from rich.panel import Panel
from rich import box
from rich.table import Table
from rich.text import Text

from src.browser.session import (
    BrowserError,
    BrowserNavigationError,
    BrowserSession,
    BrowserSettings,
    InvalidStartURLError,
    normalize_start_url,
)
from src.discovery.greenhouse import GreenhouseClient
from src.discovery.ashby import AshbyClient
from src.discovery.lever import LeverClient
from src.discovery.runner import (
    MissingDiscoveryConfigError,
    resolve_ashby_boards,
    resolve_boards,
    resolve_sites,
    run_discovery,
    run_discovery_sources,
)
from src.discovery.service import DiscoverySummary
from src.job_service import JobService
from src.matcher import MatchResponseError, OpenAIJobMatcher
from src.models import (
    ApplicationStatus,
    JobCreate,
    JobPreferences,
    JobUpdate,
    MatchResult,
)
from src.profile import ConfigurationError, load_discovery_config, load_preferences, load_profile
from src.storage import (
    DuplicateJobError,
    InvalidJobURLError,
    JobNotFoundError,
    SQLiteStorage,
)


load_dotenv()

app = typer.Typer(
    no_args_is_help=True,
    help="Manage and evaluate job opportunities stored on this computer.",
)
console = Console()


def _configured_path(variable: str, default: str) -> Path:
    return Path(os.environ.get(variable, default))


def _storage() -> SQLiteStorage:
    return SQLiteStorage(
        _configured_path("JOB_AGENT_DATABASE", "data/jobs.db")
    )


def _service() -> JobService:
    return JobService(_storage())


def _profile_path() -> Path:
    return _configured_path("JOB_AGENT_PROFILE", "config/profile.json")


def _preferences_path() -> Path:
    return _configured_path("JOB_AGENT_PREFERENCES", "config/preferences.json")


def _abort(message: str, exit_code: int = 1) -> NoReturn:
    typer.echo(message, err=True)
    raise typer.Exit(exit_code)


def _show_job(job_id: int) -> None:
    storage = _storage()
    try:
        job = storage.get_job(job_id)
    except JobNotFoundError as exc:
        _abort(str(exc))

    fields = Table.grid(padding=(0, 1))
    fields.add_column(style="bold")
    fields.add_column()
    for label, value in (
        ("Company", job.company),
        ("Title", job.title),
        ("Status", job.status.value),
        ("Location", job.location or "Not specified"),
        ("Salary", job.salary_text or "Not specified"),
        ("URL", job.url or "Not specified"),
        ("Application date", job.application_date or "Not applied"),
        ("Notes", job.notes or "None"),
    ):
        fields.add_row(f"{label}:", value)
    console.print(Panel(fields, title=f"Job {job.id}", expand=False))
    console.print(Panel(job.description, title="Description", expand=False))

    result = storage.get_latest_match_result(job_id)
    if result is not None:
        _render_match(result)


def _render_match(result: MatchResult) -> None:
    console.print(
        Panel(
            f"[bold]{result.compatibility_score:.1f}/10[/bold] "
            f"— {result.recommendation.value}\n{result.scoring_explanation}",
            title="Latest match",
            expand=False,
        )
    )
    for title, items in (
        ("Matching skills", result.matching_skills),
        ("Relevant experience", result.relevant_experience),
        ("Strengths", result.strengths),
        ("Missing qualifications", result.missing_qualifications),
        ("Potential concerns", result.potential_concerns),
        ("Profile evidence", result.evidence),
    ):
        if items:
            console.print(f"[bold]{title}[/bold]")
            for item in items:
                console.print(f"  • {item}")

    if result.qualifications:
        table = Table(title="Qualification assessment")
        table.add_column("Type")
        table.add_column("Qualification")
        table.add_column("Status")
        table.add_column("Profile evidence")
        for item in result.qualifications:
            table.add_row(
                item.kind.value,
                item.qualification,
                item.status.value,
                item.evidence or "None stated",
            )
        console.print(table)


@app.command("init-config")
def init_config() -> None:
    """Create missing local profile/preferences files from blank examples."""
    for destination, source in (
        (_profile_path(), Path("config/profile.example.json")),
        (_preferences_path(), Path("config/preferences.example.json")),
    ):
        if destination.exists():
            console.print(f"Already exists; left unchanged: {destination}")
            continue
        if not source.is_file():
            _abort(f"Configuration template not found: {source}")
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, destination)
        console.print(f"Created {destination}")


@app.command("validate-config")
def validate_config() -> None:
    """Validate the local candidate profile and job preferences."""
    try:
        load_profile(_profile_path())
        load_preferences(_preferences_path())
    except ConfigurationError as exc:
        _abort(str(exc))
    console.print("Profile and preferences are valid.")


@app.command("add-job")
def add_job(
    company: str = typer.Option(..., help="Company name."),
    title: str = typer.Option(..., help="Job title."),
    description: str | None = typer.Option(
        None, help="Pasted job description text."
    ),
    description_file: Path | None = typer.Option(
        None, help="Path to a text file containing the job description."
    ),
    url: str | None = typer.Option(None, help="Job posting URL."),
    location: str | None = typer.Option(None, help="Job location."),
    salary: str | None = typer.Option(None, help="Salary range or description."),
    notes: str | None = typer.Option(None, help="Private application notes."),
) -> None:
    """Save a job from pasted text or a description file."""
    if description is not None and description_file is not None:
        _abort("Use either --description or --description-file, not both.")
    if description_file is not None:
        try:
            description = _service().import_description(description_file)
        except ValueError as exc:
            _abort(str(exc))
    if description is None:
        _abort("Provide --description or --description-file.")

    try:
        job = _service().add_job(
            JobCreate(
                company=company,
                title=title,
                url=url,
                location=location,
                salary_text=salary,
                description=description,
                notes=notes,
            )
        )
    except (DuplicateJobError, InvalidJobURLError, ValueError) as exc:
        _abort(str(exc))
    console.print(f"Saved job [bold]#{job.id}[/bold]: {job.title} at {job.company}")


@app.command("jobs")
def list_jobs(
    status: ApplicationStatus | None = typer.Option(
        None, help="Show only jobs with this application status."
    ),
) -> None:
    """List saved jobs, optionally filtered by application status."""
    jobs = _service().list_jobs(status)
    if not jobs:
        console.print("No jobs found.")
        return

    table = Table(title="Saved jobs")
    table.add_column("ID", justify="right")
    table.add_column("Company")
    table.add_column("Title")
    table.add_column("Location")
    table.add_column("Salary")
    table.add_column("Status")
    for job in jobs:
        table.add_row(
            str(job.id),
            job.company,
            job.title,
            job.location or "—",
            job.salary_text or "—",
            job.status.value,
        )
    console.print(table)


@app.command("show")
def show_job(job_id: int) -> None:
    """Show job details and the latest saved match, if available."""
    _show_job(job_id)


@app.command("update-status")
def update_status(
    job_id: int,
    status: ApplicationStatus,
    application_date: str | None = typer.Option(
        None, help="Application date in YYYY-MM-DD format."
    ),
) -> None:
    """Update an opportunity's application status."""
    if application_date is not None:
        try:
            parsed_date = date.fromisoformat(application_date)
        except ValueError:
            _abort("Application date must use YYYY-MM-DD format.")
        if parsed_date.isoformat() != application_date:
            _abort("Application date must use YYYY-MM-DD format.")
    try:
        job = _service().update_status(job_id, status, application_date)
    except (JobNotFoundError, ValueError) as exc:
        _abort(str(exc))
    console.print(f"Job #{job.id} status updated to {job.status.value}.")
    if job.application_date:
        console.print(f"Application date: {job.application_date}")


@app.command("update-job")
def update_job(
    job_id: int,
    company: str | None = typer.Option(None, help="Updated company name."),
    title: str | None = typer.Option(None, help="Updated job title."),
    url: str | None = typer.Option(None, help="Updated job URL."),
    location: str | None = typer.Option(None, help="Updated job location."),
    salary: str | None = typer.Option(None, help="Updated salary details."),
    description: str | None = typer.Option(None, help="Updated job description."),
    description_file: Path | None = typer.Option(
        None, help="Text file containing the updated description."
    ),
    notes: str | None = typer.Option(None, help="Updated private notes."),
) -> None:
    """Update saved job information."""
    if description is not None and description_file is not None:
        _abort("Use either --description or --description-file, not both.")
    if description_file is not None:
        try:
            description = _service().import_description(description_file)
        except ValueError as exc:
            _abort(str(exc))

    changes = {
        "company": company,
        "title": title,
        "url": url,
        "location": location,
        "salary_text": salary,
        "description": description,
        "notes": notes,
    }
    changes = {key: value for key, value in changes.items() if value is not None}
    if not changes:
        _abort("Provide at least one field to update.")
    try:
        job = _service().update_job(job_id, JobUpdate(**changes))
    except (DuplicateJobError, InvalidJobURLError, JobNotFoundError, ValueError) as exc:
        _abort(str(exc))
    console.print(f"Updated job #{job.id}.")


@app.command("delete-job")
def delete_job(
    job_id: int,
    yes: bool = typer.Option(
        False, "--yes", "-y", help="Delete without an interactive confirmation."
    ),
) -> None:
    """Delete a saved job and its match history."""
    if not yes and not typer.confirm(f"Delete job #{job_id}?"):
        raise typer.Abort()
    try:
        _service().delete_job(job_id)
    except JobNotFoundError as exc:
        _abort(str(exc))
    console.print(f"Deleted job #{job_id}.")


@app.command("score")
def score_job(job_id: int) -> None:
    """Score a saved job against the local profile and preferences."""
    try:
        job = _storage().get_job(job_id)
        profile = load_profile(_profile_path())
        preferences: JobPreferences = load_preferences(_preferences_path())
    except (ConfigurationError, JobNotFoundError) as exc:
        _abort(str(exc))

    api_key = os.environ.get("OPENAI_API_KEY")
    if not api_key:
        _abort("Set OPENAI_API_KEY in .env or the environment before scoring.")

    model = os.environ.get("OPENAI_MODEL", "gpt-4o-mini")
    client = OpenAI(api_key=api_key)
    try:
        result = OpenAIJobMatcher(client, model).score(job, profile, preferences)
        _storage().save_match_result(result)
    except (OpenAIError, MatchResponseError) as exc:
        _abort(f"Job scoring failed: {exc}")
    finally:
        client.close()
    _render_match(result)


MAX_ADDED_ROWS_SHOWN = 40


def _discovery_path() -> Path:
    return _configured_path("JOB_AGENT_DISCOVERY", "config/discovery.json")


def _discovery_boards(board: str | None) -> tuple[list[str], str]:
    """The boards to check, and a label for where they came from."""
    if board is not None and not board.strip():
        _abort("--board needs a Greenhouse board token, for example: --board figma")
    try:
        return resolve_boards(board, _discovery_path())
    except MissingDiscoveryConfigError as exc:
        _abort(
            f"No discovery configuration found at {exc.path}.\n"
            "Create it from the template, then edit the list of boards:\n"
            "  PowerShell/cmd:  copy config\\discovery.example.json config\\discovery.json\n"
            "  macOS/Linux:     cp config/discovery.example.json config/discovery.json\n"
            "Or try a single board without a config file: "
            "python -m src.main discover --board <token>"
        )
    except ConfigurationError as exc:
        _abort(str(exc))


def _discovery_sites(site: str | None) -> tuple[list[str], str]:
    """The Lever sites to check, and a label for where they came from."""
    try:
        return resolve_sites(site, _discovery_path())
    except MissingDiscoveryConfigError as exc:
        _abort(
            f"No discovery configuration found at {exc.path}.\n"
            "Create it from config/discovery.example.json and list your Lever sites under "
            '"lever": {"sites": [...]}, or try one without a config file: '
            "python -m src.main discover --source lever --site <name>"
        )
    except ConfigurationError as exc:
        _abort(str(exc))


def _discovery_ashby_boards(board: str | None) -> tuple[list[str], str]:
    """The Ashby job boards to check, and a label for where they came from."""
    try:
        return resolve_ashby_boards(board, _discovery_path())
    except MissingDiscoveryConfigError as exc:
        _abort(
            f"No discovery configuration found at {exc.path}.\n"
            "Create it from config/discovery.example.json and list your Ashby boards under "
            '"ashby": {"boards": [...]}, or try one without a config file: '
            "python -m src.main discover --source ashby --board <name>"
        )
    except ConfigurationError as exc:
        _abort(str(exc))


def _configured_lists() -> tuple[list[str], list[str], list[str]]:
    """Every configured Greenhouse board, Lever site and Ashby board (for ``--source all``)."""
    path = _discovery_path()
    if not path.is_file():
        _abort(f"No discovery configuration found at {path}. Create it from config/discovery.example.json.")
    try:
        config = load_discovery_config(path)
    except ConfigurationError as exc:
        _abort(str(exc))
    if not config.greenhouse.boards and not config.lever.sites and not config.ashby.boards:
        _abort(f"No Greenhouse boards, Lever sites or Ashby boards are listed in {path}.")
    return config.greenhouse.boards, config.lever.sites, config.ashby.boards


def _print_lines(heading: str, style: str, lines: list[str]) -> None:
    if not lines:
        return
    console.print(f"[{style}]{heading} ({len(lines)})[/{style}]")
    for line in lines:
        console.print(Text(f"  • {line}"), soft_wrap=True)  # Text: never parsed as markup


_STATUS_LABELS = {"success": "success", "partial_success": "partial success", "failed": "FAILED", "skipped": "skipped"}
_STATUS_STYLES = {"success": "green", "partial_success": "yellow", "failed": "bold red", "skipped": "dim"}


def _render_discovery(summary: DiscoverySummary) -> None:
    title = "Discovery dry run: nothing was saved" if summary.dry_run else "Discovery complete"
    console.print(title, style="bold")
    table = Table(show_header=False)
    table.add_column(style="bold")
    table.add_column(justify="right")
    rows = [
        ("Boards attempted", summary.boards_attempted),
        ("Boards succeeded", summary.boards_succeeded),
        ("Jobs listed", summary.jobs_listed),
        ("Pre-filtered out", summary.prefiltered_out),
        ("Duplicates skipped", summary.duplicates_skipped),
        ("Details fetched", summary.details_fetched),
        ("Detail failures", summary.detail_failures),
        ("Filtered after details", summary.filtered_after_details),
        ("Filtered by salary", summary.salary_filtered),
        ("Skipped (no description)", summary.skipped_no_description),
        ("Jobs added (not saved)" if summary.dry_run else "Jobs added", summary.jobs_added),
    ]
    for label, value in rows:
        table.add_row(label, str(value))
    console.print(table)

    if len(summary.per_source) > 1 or any(part.status != "success" for part in summary.per_source.values()):
        by_source = Table(title=f"By source (run: {_STATUS_LABELS[summary.status]})", box=box.SIMPLE_HEAD, pad_edge=False)
        by_source.add_column("Source", no_wrap=True)
        by_source.add_column("Status", no_wrap=True)
        # found = what the source returned; bad = the part of it that was malformed; the rest are of the valid ones
        for column in ("Found", "Bad", "Filtered", "Dupes", "Added"):
            by_source.add_column(column, justify="right", no_wrap=True)
        for name, part in sorted(summary.per_source.items()):
            if not part.configured:
                by_source.add_row(name, Text("not configured", style="dim"), *("-",) * 5)
                continue
            by_source.add_row(
                name,
                Text(_STATUS_LABELS[part.status], style=_STATUS_STYLES[part.status]),
                *(str(value) for value in (part.retrieved, part.malformed, part.filtered_out,
                                           part.duplicates_skipped, part.jobs_added)),
            )  # fmt: skip
        console.print(by_source)
    for board in summary.per_board:
        if board.status != "success":
            console.print(
                Text(f"  ! {board.source}/{board.board}: {_STATUS_LABELS[board.status]}"
                     f"{' - ' + board.error_summary if board.error_summary else ''}", style=_STATUS_STYLES[board.status]),
                soft_wrap=True,
            )  # fmt: skip

    if summary.prefilter_reasons:
        reasons = ", ".join(
            f"{reason.replace('_', ' ')} {count}"
            for reason, count in sorted(summary.prefilter_reasons.items())
        )
        console.print(Text(f"Pre-filtered because: {reasons}"), style="dim", soft_wrap=True)

    if summary.added:
        added = Table(title="Would be added" if summary.dry_run else "Added for review")
        added.add_column("ID", justify="right")
        added.add_column("Source")
        added.add_column("Company")
        added.add_column("Title")
        added.add_column("Review")
        for job in summary.added[:MAX_ADDED_ROWS_SHOWN]:
            added.add_row(
                str(job.job_id) if job.job_id is not None else "-",
                job.source,
                job.company,
                job.title,
                ", ".join(flag.value.replace("_", " ") for flag in job.review_flags),
            )
        console.print(added)
        hidden = len(summary.added) - MAX_ADDED_ROWS_SHOWN
        if hidden > 0:
            console.print(f"... and {hidden} more")

    _print_lines("Errors", "bold red", summary.errors)
    _print_lines("Warnings", "yellow", summary.warnings)

    if summary.dry_run:
        console.print("Run again without --dry-run to save these jobs.")
    elif summary.added:
        console.print("Review them with: python -m src.main jobs --status DISCOVERED")
    console.print(
        "Listings are not verified as currently open; check each posting before applying.",
        style="dim",
    )


@app.command("discover")
def discover(
    dry_run: bool = typer.Option(
        False, "--dry-run", help="Find and filter jobs, but save nothing."
    ),
    board: str | None = typer.Option(
        None,
        "--board",
        help="Check only this Greenhouse board token, or with --source ashby this Ashby job board (config/discovery.json is not needed).",
    ),
    source: str = typer.Option(
        "greenhouse",
        "--source",
        help="Where to look: greenhouse (the default), lever, ashby, or all (every configured source).",
    ),
    site: str | None = typer.Option(
        None,
        "--site",
        help="With --source lever: check only this Lever site name (config/discovery.json is not needed).",
    ),
) -> None:
    """Find software engineering jobs on Greenhouse boards, Lever sites and/or Ashby boards and save them for review."""
    source = source.strip().lower()
    if source not in ("greenhouse", "lever", "ashby", "all"):
        _abort("--source must be greenhouse, lever, ashby or all.")
    if source == "all" and (board is not None or site is not None):
        _abort("--board and --site narrow one source; leave them out with --source all.")
    if source == "lever" and board is not None:
        _abort("--board is a Greenhouse option; use --site with --source lever.")
    if source in ("greenhouse", "ashby") and site is not None:
        _abort("--site is a Lever option; use --board for Greenhouse or Ashby.")
    try:
        preferences = load_preferences(_preferences_path())
    except ConfigurationError as exc:
        _abort(str(exc))

    boards: list[str] = []
    sites: list[str] = []
    ashby_boards: list[str] = []
    if source == "all":
        boards, sites, ashby_boards = _configured_lists()
        origin = str(_discovery_path())
    elif source == "lever":
        sites, origin = _discovery_sites(site)
    elif source == "ashby":
        ashby_boards, origin = _discovery_ashby_boards(board)
    else:
        boards, origin = _discovery_boards(board)
    database = _configured_path("JOB_AGENT_DATABASE", "data/jobs.db")

    note = " (read-only snapshot; the file itself is not touched)" if dry_run else ""
    console.print(Text(f"Database: {database}{note}"), soft_wrap=True)
    if boards:
        console.print(Text(f"{'Boards' if source == 'greenhouse' else 'Greenhouse boards'}: {len(boards)} from {origin}"), soft_wrap=True)
    if sites:
        console.print(Text(f"Lever sites: {len(sites)} from {origin}"), soft_wrap=True)
    if ashby_boards:
        console.print(Text(f"Ashby boards: {len(ashby_boards)} from {origin}"), soft_wrap=True)

    try:
        with GreenhouseClient() as greenhouse, LeverClient() as lever, AshbyClient() as ashby:
            with console.status(f"Checking {len(boards) + len(sites) + len(ashby_boards)} board(s) and site(s)..."):
                if source == "greenhouse":
                    summary = run_discovery(database, preferences, boards, greenhouse, dry_run=dry_run)
                elif source == "lever":
                    summary = run_discovery(database, preferences, sites, lever, dry_run=dry_run)
                elif source == "ashby":
                    summary = run_discovery(database, preferences, ashby_boards, ashby, dry_run=dry_run)
                else:
                    everything = (("greenhouse", greenhouse, boards), ("lever", lever, sites), ("ashby", ashby, ashby_boards))
                    summary = run_discovery_sources(
                        database,
                        preferences,
                        [(client, tokens) for _, client, tokens in everything if tokens],
                        dry_run=dry_run,
                        not_configured=[name for name, _, tokens in everything if not tokens],
                    )
    except Exception as exc:  # the CLI boundary: report cleanly instead of a traceback
        _abort(f"Discovery failed unexpectedly ({type(exc).__name__}): {exc}")

    _render_discovery(summary)
    if any(part.status == "failed" for part in summary.per_source.values()):
        raise typer.Exit(1)  # a requested source could not be checked at all (the others' results are shown above)
    if summary.boards_attempted and not summary.boards_succeeded:
        raise typer.Exit(1)  # nothing could be checked at all


@app.command("open-browser")
def open_browser(
    url: str | None = typer.Argument(
        None, help="Optional web address to open first, e.g. https://www.linkedin.com/login"
    ),
) -> None:
    """Open a visible browser with the job agent's own persistent profile.

    Log in to any site yourself; the session is saved in the profile and reused next time. Nothing is filled in, uploaded, or submitted for you.
    """
    try:
        start_url = normalize_start_url(url)
        settings = BrowserSettings.from_environment()
    except (InvalidStartURLError, BrowserError) as exc:
        _abort(str(exc))

    console.print(Text(f"Browser profile: {settings.profile_dir}"), soft_wrap=True)
    console.print(
        "A browser window will open. Log in to any site yourself: your logins are saved "
        "in this profile and reused next time. Nothing is filled in or submitted for you."
    )
    console.print("Close the browser window when you are done (or press Ctrl+C here).")

    try:
        with BrowserSession(settings) as session:
            try:
                session.open(start_url)
            except BrowserNavigationError as exc:
                console.print(Text(f"Warning: {exc}"), style="yellow", soft_wrap=True)
            session.wait_until_closed()
    except KeyboardInterrupt:
        console.print("Closing the browser...")
    except BrowserError as exc:
        _abort(str(exc))
    console.print("Browser closed. Your session is saved in the profile.")


if __name__ == "__main__":
    app()
