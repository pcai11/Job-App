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

## Remaining work (not implemented)

- [ ] **Browser automation (Playwright):** nothing exists. Recommended first scope: assisted filling of Greenhouse application forms that stops for human review and never submits on its own.
- [ ] Discovery sources other than Greenhouse (for example Lever or Ashby, which expose similar public APIs).
- [ ] Discovery quality: tighter title matching (false positives such as "Support Engineer, Infrastructure"), a recency cutoff, remembering jobs already rejected or dismissed so they are not re-fetched or rediscovered after deletion.
- [ ] Long discovery runs: run per board or in the background with progress instead of one synchronous request.
- [ ] Shortlist/dismiss buttons directly in the jobs list.
- [ ] Persist review flags (currently only in the job notes and the run results) so the UI can filter on "location unconfirmed".
- [ ] Profile and preferences editors in the web UI.
- [ ] Frontend automated tests (none exist; `src/lib/jobs.ts` and `src/components/jobs/jobFormModel.ts` hold pure, test-ready logic).
- [ ] Route-level code splitting (the JS bundle is about 588 kB, 185 kB gzipped; Vite warns above 500 kB).
- [ ] Resume tailoring and cover-letter drafts (not started; AI scoring is unchanged since Phase 1).

## Verification (last run: 2026-11-12)

Automated, run after the last code change:

| Check | Result |
|---|---|
| `python -m pytest -q` | **471 passed** |
| `npm run typecheck` | passed (exit 0) |
| `npm run lint` | passed (exit 0, no warnings) |
| `npm run build` | passed (2282 modules; JS 588 kB, 185 kB gzipped) |
| API contract vs committed `schema.d.ts` | identical, so `npm run gen:api` was not needed |
| Real `data/jobs.db`, `config/profile.json`, `config/preferences.json`, `.env` | byte-identical to the baseline taken before the web UI work; the real database still has its original 13 `jobs` columns (the discovery migration has not been applied to it) and 2 jobs, 0 matches |
| Real discovery save against `data/jobs.db` | none was run |

Python tests by area: API 75 (jobs and config 31, discovery 44), CLI 42 (existing
10, `discover` 32), discovery filters 159, Greenhouse client 125, discovery
service 28, storage 27 (storage 12, migration and discovered-job persistence 15),
isolation 6, profile 5, matcher 4. All use temporary databases and configuration,
fakes for OpenAI and Greenhouse, and blocked real network access.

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
starter boards at once (single boards were run live).

Known gaps: no frontend automated tests; no pagination (the full list is loaded and
filtered in the browser); the application date cannot be edited from the UI;
`npm audit` reports advisories in the `shadcn` CLI's build-time dependency chain
(`deepmerge`, `ts-morph`), not in shipped code. The project folder is not currently
a Git repository.
