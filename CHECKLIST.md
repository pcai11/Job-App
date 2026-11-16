# Development Checklist

Legend: `[x]` implemented and verified as described under "Verification";
`[ ]` not done. Anything under "Remaining work" is **not** implemented.

## Phase 1 — CLI and matching

- [x] Inspect the workspace and confirm prerequisites.
- [x] Create the Python package, dependency manifest, and private local configuration.
- [x] Define candidate profile and job preference models.
- [x] Implement SQLite persistence and job management.
- [x] Implement structured AI job matching.
- [x] Implement the CLI workflows.
- [x] Add automated tests, including mocked matching.
- [x] Document setup, configuration, commands, and limitations.

## Phase 2 — Web UI

### Backend stabilization (FastAPI)

- [x] Adopt the existing `src/api/` FastAPI app (jobs CRUD, status, match run/history, profile, preferences, overview, health).
- [x] Declare `fastapi`, `uvicorn`, `httpx` as dependencies.
- [x] Replace the blanket `ValueError` → 422 handler with specific handlers; unexpected errors return a JSON 500 (with CORS headers).
- [x] Cache `SQLiteStorage` per database path; one storage instance per request.
- [x] Remove the quadratic lookup in `/api/overview`.
- [x] Loopback-only by default (`python -m src.api`), Host-header allow-list, documented local-only security model.
- [x] Isolate tests from `.env`, the real database, and private config (`tests/conftest.py`).
- [x] Regression tests for each fix.

### Frontend scaffold

- [x] React + TypeScript + Vite 6 app in `frontend/`.
- [x] Tailwind CSS v4, shadcn/ui, TanStack Query, React Router.
- [x] API types generated from the backend OpenAPI schema; typed client for every existing endpoint.
- [x] Vite dev proxy: `/api` → `http://127.0.0.1:8000`.
- [x] Dark-by-default responsive layout: sidebar (drawer on small screens), header with live API status.
- [x] Reusable components: stat card, loading, empty, and error states, status/score badges, bar list, page header.
- [x] Overview page backed by `/api/overview`.

### Jobs and Job Detail pages

- [x] Jobs table: company, title, status, match score + recommendation, date added; cards on small screens.
- [x] Search (company/title), status filter, recommendation filter (incl. "Not scored"), column sorting; state kept in the URL.
- [x] Add, edit (changed fields only), and delete-with-confirmation, with validation and server-error handling (409 duplicate URL shown on the URL field).
- [x] Job detail `/jobs/:id`: details, status selector, Run/Re-run match with pending and error states, edit, delete.
- [x] Match analysis from the real `MatchResult` fields: required and preferred qualification analysis, matching skills, missing qualifications, strengths, experience, concerns, evidence; match history with selectable runs.
- [x] Mutations invalidate the job list, details, matches, and overview; deleting from the detail page does not refetch the deleted job.

## Phase 3 — Automated job discovery (Greenhouse)

- [x] **Step 1 — Storage migration:** additive, idempotent migration adding nullable `source`, `external_id` and `posted_at` columns plus a unique `(source, external_id)` index; existing rows and match history untouched.
- [x] **Step 2 — Pure filters** (`src/discovery/filters.py`): title (preferences-based, excludes senior/intern/level III+), US/US-remote location with ambiguous kept and flagged, salary (drop only when the stated maximum is below the minimum), excluded companies.
- [x] **Step 3 — Greenhouse client** (`src/discovery/greenhouse.py`): board listing and job detail (with `pay_transparency=true` for structured pay), HTML-to-text descriptions, salary and timestamp mapping, timeouts, identifying User-Agent, graceful errors.
- [x] **Step 4 — Discovery service** (`src/discovery/service.py`): pre-filter before detail requests, duplicate skipping by Greenhouse ID and URL, salary filtering, persistence as `DISCOVERED`, per-board and per-job failure isolation, structured summary.
- [x] **Step 5 — CLI:** `python -m src.main discover [--dry-run] [--board <token>]`, `config/discovery.json` (private, ignored) with `config/discovery.example.json` (18 boards checked on 2026-11-12), 0.3 s pacing, Rich summary, exit codes; dry runs use a read-only snapshot so they never write to the database.
- [x] **Step 6 — API:** `POST /api/discovery/run` (dry run by default, optional single board, one run at a time, safe 4xx/5xx), sharing its wiring with the CLI via `src/discovery/runner.py`.
- [x] **Step 7 — Frontend:** Discover Jobs dialog (dry run on by default, separate confirmation before saving, loading state, results with counters/errors/warnings and links to saved jobs), "Discovered" badge, "Needs review" filter in the URL, regenerated API types.
- [x] **Step 8 — Documentation and final verification:** README rewritten; this checklist updated.

## Phase 4 — Browser automation (Playwright)

### 9.1 — Setup and persistent browser session (implemented)

- [x] `playwright` added to `pyproject.toml` and `requirements.txt`; Chromium installed separately with `python -m playwright install chromium` (documented; never needed by the test suite).
- [x] `src/browser/session.py`: persistent-context launch (visible/headed by default) in a dedicated profile folder, `data/browser-profile/` (or `JOB_AGENT_BROWSER_PROFILE`), created automatically.
- [x] Safety: bundled Chromium only (never an installed Chrome/Edge, no `channel`); refuses any profile path that is, is inside, or contains a regular Chrome/Edge/Chromium/Brave/Vivaldi/Opera data folder; only `http(s)` start URLs.
- [x] One session per profile: an operating-system lock beside the profile folder (released automatically if the process dies); clean shutdown of context, Playwright and lock, even after errors.
- [x] CLI: `python -m src.main open-browser [URL]`; clear one-line errors for a missing package, missing Chromium, a profile in use, an unsafe profile path, and a bad URL.
- [x] `data/browser-profile/` and its lock file in `.gitignore`; `JOB_AGENT_BROWSER_PROFILE` in `.env.example`.
- [x] Tests with a fake Playwright (91 tests); the suite blocks real browser starts and the real profile folder.
- [x] README documentation: install, Chromium setup, launch, profile location, manual login, what persists.

### 9.2 — Open Application from the Job Detail page (implemented; opens pages only)

- [x] `POST /api/jobs/{id}/open-application` (`src/api/routers/application.py`): opens the job's URL in the visible persistent-profile browser; changes nothing in the job; returns `{url, warning}`.
- [x] `src/browser/manager.py` `BrowserManager`: one dedicated worker thread owns the Playwright session (sync Playwright is thread-bound); the route is a plain `def`, so it runs in FastAPI's thread pool and never blocks the event loop; requests are queued with a timeout.
- [x] Reuses the 9.1 profile, safety checks and lock; always headed; one browser for the API process, a new tab per click (a tab in use is never replaced); no unmanaged process: closed on API shutdown (lifespan) and at interpreter exit.
- [x] User closes the window: next click starts a fresh browser once (a repeat failure is reported); an idle check releases the profile lock within about 2 s so `open-browser` works again. A page that fails to load is a `200` with a warning, not an error.
- [x] Missing/blank URL → 422 with a clear message; unusable URL (`javascript:`, `file:`, `ftp:`, credentials, bad port) → 422; bare `example.com/x` opened as `https://`. Browser failures map to their own statuses: 409 profile in use, 503 Chromium/Playwright missing, 422 unsafe profile folder, 500 launch failure (short message).
- [x] `Origin` check on this POST: another website cannot make the server open a window (403); allowed origins kept in step with the CORS list by a test.
- [x] Dashboard: "Open Application" button (disabled with the reason when there is no usable URL, pending state, success/warning/error messages with the server's text). `schema.d.ts` regenerated with `npm run gen:api`, not hand-edited.
- [x] Tests (61 new): `tests/test_browser_manager.py` (23), `tests/api/test_open_application_api.py` (38), shared `tests/fake_playwright.py`; mutation-checked (16 deliberate breaks, all caught).
- [x] README: Open Application behaviour, endpoint, error statuses, `Origin` check, limitations.
- [ ] Not done in 9.2 (by design): form detection, filling, uploads, answers, submission, CAPTCHA handling, attaching to a browser the user started by hand.

### Not started (each needs its own milestone; submission always needs explicit human approval)

- [ ] Application form detection.
- [ ] Automatic form filling from approved profile answers.
- [ ] Resume upload.
- [ ] Custom application-question answering.
- [ ] Application submission (human approval gate required).

## Remaining work (not implemented)

- [ ] **Application automation on top of the browser:** see Phase 4 "Not started". Recommended first scope: assisted filling of Greenhouse application forms that stops for human review and never submits on its own.
- [ ] Discovery sources other than Greenhouse (for example Lever or Ashby, which expose similar public APIs).
- [ ] Discovery quality: tighter title matching (false positives such as "Support Engineer, Infrastructure"), a recency cutoff, remembering jobs already rejected or dismissed so they are not re-fetched or rediscovered after deletion.
- [ ] Long discovery runs: run per board or in the background with progress instead of one synchronous request.
- [ ] Shortlist/dismiss buttons directly in the jobs list.
- [ ] Persist review flags (currently only in the job notes and the run results) so the UI can filter on "location unconfirmed".
- [ ] Profile and preferences editors in the web UI.
- [ ] Frontend automated tests (none exist; `src/lib/jobs.ts` and `src/components/jobs/jobFormModel.ts` hold pure, test-ready logic).
- [ ] Route-level code splitting (the JS bundle is about 588 kB, 185 kB gzipped; Vite warns above 500 kB).
- [ ] Resume tailoring and cover-letter drafts (not started; AI scoring is unchanged since Phase 1).

## Verification (Step 9.2: Python suite and frontend checks re-run)

Automated, run after the last code change:

| Check | Result |
|---|---|
| `python -m pytest -q` | **623 passed** (562 before Step 9.2, plus 61 new) |
| `npm run typecheck` / `npm run lint` / `npm run build` | all passed (exit 0; build prints Vite's existing >500 kB chunk warning) |
| API contract vs committed `schema.d.ts` | regenerated with `npm run gen:api` against a temporary-database server; the diff is purely additive (the new endpoint and `OpenApplicationResponse`) |
| Real `config/profile.json`, `config/preferences.json`, `.env`, `data/jobs.db` | SHA-256 identical to the baseline taken before Step 9.2; `jobs.db` modification time unchanged (2026-11-12 01:27:47) |
| Real `data/browser-profile` | file listing unchanged; tests assert no browser start and no profile access |
| Mutation checks | 16 deliberate breaks (forced headless, no lock release on idle, idle check discarding a live browser, treating `ERR_CONNECTION_CLOSED` as a closed browser, no retry, closed window not discarded, no cleanup when the worker stops, navigation failure raising, page load awaited fully, tab never brought to front, `Origin` check skipped, blank-URL check skipped, URL validation skipped, in-use mapped to 500, shutdown hook removed, route made `async`) each failed at least one test; two first attempts that could not change behaviour were replaced with real breaks; sources restored byte-identical |
| Real Chromium, **headless**, temporary profile, local test server (not part of the suite) | the manager opened two tabs on one worker thread; lock held while open; an unreachable page returned a warning; closing the window freed the lock and the next click started a new browser; `close()` freed the lock; 0 leftover processes; the real profile was untouched |
| Dashboard in a real (headless) browser against a fake-browser backend on a temporary database | button enabled/disabled correctly (no URL, `ftp://` URL), "Opening…" pending state, success message, page-load warning, and the 409 error message shown; button re-enabled after an error |
| Not verified | the **headed** (visible) window opened from the dashboard was not launched during development; see the manual steps in the Step 9.2 report |

The Step 9.1 and earlier rows below are kept for history.

### Earlier verification (Step 9.1; frontend checks last run in Step 8 at that time)

| Check | Result |
|---|---|
| `python -m pytest -q` | 562 passed in Step 9.1 (471 before it, plus 91 new) |
| `npm run typecheck` / `npm run lint` / `npm run build` | passed in Step 8 (exit 0; 2282 modules; JS 588 kB, 185 kB gzipped); no frontend files changed in Step 9.1 |
| API contract vs committed `schema.d.ts` | identical in Step 8; no API changes in Step 9.1 |
| Real `config/profile.json`, `config/preferences.json`, `.env` | byte-identical to the baseline taken before the web UI work |
| Real `data/jobs.db` | **changed outside the development work.** It matched the baseline at the end of Step 8 (13 `jobs` columns, 2 jobs). It was next written on 2026-11-12 at 01:27, after the v1 commit and before Step 9.1 began at about 18:30; it now has 16 columns (the discovery migration has been applied), 119 jobs of which 117 have a discovery source, and 0 matches, which is what a real discovery run produces. Step 9.1 did not touch it: its modification time is unchanged by this step's test runs. |
| Real discovery save against `data/jobs.db` by the development work | none was run; the real database's discovery rows came from a run made outside it |
| Browser profile ignored by Git | `git check-ignore -v` matches `data/browser-profile/` and `data/browser-profile.lock` by their own explicit rules |
| Real browser, headless, temp profile and temp Chromium download (not part of the suite) | missing-Chromium error maps to the install message; profile folder created automatically; second session refused while the first is open; cookie with an expiry persisted across close and reopen, session-only cookie did not; clean shutdown with 0 leftover processes; profile reusable afterwards |

Python tests by area (as of Step 9.2): API 113 (jobs and config 31, discovery 44, open-application 38), CLI 58 (existing
10, `discover` 32, `open-browser` 16), browser session 75, browser manager 23, discovery filters 159,
Greenhouse client 125, discovery service 28, storage 27 (storage 12, migration and
discovered-job persistence 15), isolation 6, profile 5, matcher 4. All use
temporary databases and configuration, fakes for OpenAI, Greenhouse and Playwright,
and blocked real network access and real browser starts.

Manual, in a real browser against a **temporary** database and temporary config
(real files never referenced). These were performed while the Jobs/Job Detail pages
and the discovery UI were built; Step 8 re-ran only the automated checks above:

| Area | Verified |
|---|---|
| Add job | empty-state; client validation (3 required fields, bad URL) sends no request; successful create; duplicate URL returns 409 shown on the URL field |
| Edit job | prefill; only changed fields sent; no-change save sends nothing; blank required field blocked; clearing URL sends `{"url":null}`; persisted values confirmed through the API |
| Delete job | Cancel sends no request; confirm sends one `DELETE`; list, API (404), and overview totals updated; delete from the detail page produces no 404 refetches |
| Search/filter/sort | case-insensitive multi-word search; status and recommendation filters (incl. "Not scored"); combined empty state; sorting with unscored last; `aria-sort`; state survives reload |
| Status and match | status changes persist (`APPLIED` stamps the date); Run match with no key shows the server's 503 message; with a labelled fake matcher the full analysis and history render |
| Discover dialog | defaults (dry run on, info banner, "Run dry run"); missing-config 422 shown in the dialog; live dry run of one board previewed 12 jobs and saved none; loading state has no buttons or close icon and ignores Escape; request bodies carry an explicit `dry_run` |
| Real discovery run (temp database) | unticking dry run shows the warning and "Review and save…"; the confirmation step and Back send nothing; confirming sends `{"dry_run":false,...}`; 12 jobs saved and linked; a second real run on another board saved 42 and a result link opened its detail page and closed the dialog; the jobs list refreshed without a reload |
| Discovered badge and Needs review | badge on discovered rows only; "Needs review (n)" excludes manual and shortlisted jobs; `?review=1` survives reload and combines with search, sort and status; Clear filters resets it |
| Responsive | at 390 px: card list, no horizontal overflow (checked programmatically); at 1440 px: table layout checked visually |

**Not verified** (do not treat as tested): screenshots of the 390 px layout, the Job
Detail page and the Discover dialog at narrow widths; the 820 px tablet layout; Jobs
and Job Detail error states with the backend stopped; the 409 "run already in
progress" message in the dashboard; loading skeletons; keyboard-only operation and
screen-reader behaviour beyond the accessibility tree; discovery runs over all 18
starter boards at once (single boards were run live). For the browser: the
**headed (visible) window was never launched** during development, only the same
code path headless; manually logging in to a real site and reopening was not
tried; and Edge/Chrome profile refusal was tested with fake paths, not by
pointing at a real profile.

Known gaps: no frontend automated tests; no pagination (the full list is loaded and
filtered in the browser); the application date cannot be edited from the UI;
`npm audit` reports advisories in the `shadcn` CLI's build-time dependency chain
(`deepmerge`, `ts-morph`), not in shipped code. The project folder is not currently
a Git repository.
