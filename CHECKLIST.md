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

### 9.3 — Read-only application inspection (implemented; reads pages only)

- [x] `POST /api/jobs/{id}/inspect-application` returns structured JSON (`ApplicationInspection`: fields, notes, `read_only: true`), never HTML. Same URL validation, `Origin` check and error statuses as 9.2; a page that did not load or cannot be read is a 502; an empty form is a normal 200 with an explanation. Nothing is saved (no schema change; the database file is byte-identical after a call).
- [x] `src/browser/inspection.py`: a thin read-only page script collects raw facts; plain Python decides types, grouping, required flags and categories (so it is tested without a browser). The script is checked in tests for anything that could change a page and never reads typed values.
- [x] Reuses the 9.2 browser: runs on the same worker thread via `BrowserManager.inspect_url`, under the same profile checks and lock; the closed-window retry is the same.
- [x] Only the intended page: the session records the tab it opened for each address; inspection reads that tab, or opens the page if there is none. Tabs the user opened (even on the same address) are never read; only Greenhouse frames embedded in the page are read, never other frames.
- [x] Detected: text, email, phone, URL, number, date, long text, native dropdowns (with options), radio groups and checkbox groups (with options), file uploads (with accepted types), dropdown widgets whose options only exist when opened (flagged, not opened), required (attribute, aria, `*` marker), help text, `id`/`name`, standard vs custom vs voluntary self-identification (EEO).
- [x] Greenhouse adapter first (hosted boards, `job-boards`, embedded frames); unknown sites are read generically and say so; another ATS is one more `AtsAdapter`.
- [x] Dashboard: "Inspect Application" button and a "Read-only inspection" results card with loading, success, empty-form and error states; options collapsible; notes shown. `schema.d.ts` regenerated with `npm run gen:api`.
- [x] Tests (106 new): `tests/test_application_inspection.py` (71), `tests/api/test_inspect_application_api.py` (35); the shared fake gained frames, titles and a guard that records and refuses `fill`/`click`/`set_input_files`/`press`/... so tests can prove none was attempted. Mutation-checked (24 deliberate breaks, all caught).
- [ ] Not done in 9.3 (by design): autofill, resume upload, answering questions (AI or otherwise), submission, CAPTCHA handling, opening dropdowns to list their choices, following multi-step forms, a saved history of inspections.

### 9.4 — Application answer mapping and approval (implemented; records decisions only)

- [x] `src/application_answers.py` (pure, no browser): maps each inspected field to the profile. Direct matches name their source (`personal.email`, `employment.company`, `approved_answers[0]`...); unmatched fields stay blank with a reason; nothing is invented (3+-part names are not split, "current employer" needs a job marked current, a profile value that is not one of a dropdown's choices is dropped). Labels are matched whole, so "Why do you want to join our company?" is not mistaken for "Company".
- [x] Self-identification questions (category `eeo` or recognised by wording) start **excluded** and are never answered, even from `approved_answers`; legal/work-authorization/sponsorship questions are filled only from an *exact* `approved_answers` question, never fuzzily and never by AI; file uploads and consent checkboxes have no answer.
- [x] Approval rules (`apply_update`): nothing is approved by preparing, re-preparing, editing or AI; approval needs non-blank text and, for choice fields, one of the choices; editing an approved answer revokes the approval; revoke/undo returns to "not approved"; an excluded question must be explicitly included first. `eligible_for_autofill` is true only for approved, non-blank answers on the current form.
- [x] Persistence: new additive `application_answers` table in `data/jobs.db` (cascade-deleted with the job, CHECK constraints on source/status). `config/profile.json` is read-only for this feature (verified byte-identical in tests). Re-inspecting keeps approved/rejected/edited/AI answers, refreshes only untouched suggestions, and marks vanished fields off-form instead of deleting them. `list_approved_answers(job_id)` is the only intended input for a future autofill step.
- [x] Optional AI suggestions (`src/answer_generation.py`, separate from matching): free-text employer questions only, from career facts in the profile (no contact details or master resume sent), must cite the facts used or the draft is discarded, stored as unapproved "AI-generated draft". Refused (without an AI call) for self-identification, legal, choice, upload and already-approved/answered fields. 503 without `OPENAI_API_KEY`, 502 on AI failure.
- [x] API: `GET /api/jobs/{id}/application-answers`, `POST .../prepare` (takes the inspection result; 422 if it is not of this job's page), `PATCH .../{answer_id}`, `POST .../{answer_id}/generate`, `DELETE .../application-answers`; the mutating ones carry the same `Origin` check as the browser endpoints. None of them uses the browser manager.
- [x] Dashboard: "Answers for review" card on the Job Detail page (source badge, status badge, editable answer, Approve / Reject / Revoke / Undo / Include / Exclude / Suggest with AI / Clear all). `schema.d.ts` regenerated with `npm run gen:api` against a temp-database backend, not hand-edited. Exercised once in headless Chromium against a temp database and synthetic profile (screenshots reviewed).
- [x] Tests (118 new): `tests/test_application_answers.py` (86: mapping, EEO/sensitive handling, approval rules, generated answers, storage, upgrade of an existing database) and `tests/api/test_application_answers_api.py` (32: endpoints, validation/errors, Origin check, profile and other tables unchanged, AI fake, and a real `BrowserManager` over the fake Playwright proving the answer endpoints add no browser event and attempt no fill/click/upload). Mutation-checked (26 deliberate breaks, all caught; 4 of them first exposed test gaps that were then closed).
- [ ] Not done in 9.4 (by design): filling or typing into any form, resume upload, submission, promoting an approved answer into `approved_answers` in the profile, editing the profile from the dashboard, matching stories to behavioural questions, salary/years-of-experience answers, a record of which inspection the answers came from.

### 9.5 — Assisted autofill of approved answers (implemented; types text, never submits)

- [x] `POST /api/jobs/{id}/autofill-application` (`src/api/routers/application.py`): body `{confirm: true, only_keys?, overwrite_keys?}`; same URL validation and `Origin` check as the other browser endpoints; answers come only from `list_approved_answers(job_id)` (no profile read, no AI call, no answer or approval changed). Returns counts plus per-field label/status/reason (never the answer), `manual_review_required: true`, `submitted: false`.
- [x] `src/browser/autofill.py`: the only code that writes to a page, and it only calls `locator.fill` (a test bans every other action in its source). Supported: text, email, phone (tel), URL, textarea. Skipped even if approved: file, select, radio, checkbox, date, number, password/hidden/disabled/read-only, combobox-style fields, self-identification (EEO) fields, blank answers.
- [x] Safety before typing (`AutofillRefusedError`, HTTP 409, nothing typed): job exists; the tab is the one `BrowserManager` opened *and* inspected for this job (new `BrowserSession.mark_inspected / inspected_page_url`; a reopened or closed tab is not trusted; a tab the user opened is never used; autofill never starts a browser or opens a page); page address (including query) still the inspected one; page re-read with the read-only collector and its field keys equal the prepared form's (an added/removed/renamed field stops everything); a form must be found.
- [x] Per field: found by its own `id` (else `name` + tag) only when exactly one element matches, never by position; label and type must equal the approved field's; live tag/type/visibility/disabled/readonly re-checked in the page; existing text kept unless that key is in `overwrite_keys` (emptiness decided inside the page, text never returned); `fill` then read-back in the page (`equal` / `different` / `empty`); stale or detached element -> skipped and continue, unless the page navigated -> remaining fields untouched.
- [x] Support changes: `build_inspection(..., located=)` and `collect_frame_pairs` (a field is found again in the right frame even when another frame failed to read); inspection behaviour unchanged (all 106 earlier inspection tests pass).
- [x] Dashboard: "Fill approved answers" card (disabled with the reason when nothing is approved, no inspection this visit, or inspection older than 30 minutes; confirmation dialog; results with filled/skipped fields, reasons, a "has NOT been submitted" notice, and a per-field *Replace with approved answer* that asks again). `schema.d.ts` regenerated with `npm run gen:api` against a temp-database backend.
- [x] Tests: 94 Python (`tests/test_autofill.py` 60, `tests/api/test_autofill_api.py` 34): every supported type, every unsupported type, unapproved/blank/EEO/revoked answers, existing values, changed address/query, added/removed/renamed fields, duplicate ids, detached elements, navigation mid-fill, closed window/tab/browser, tab ownership, Origin, confirm, approved-answer retrieval, partial failures, and no click/upload/navigation/submit (the fake locator logs and refuses everything but `fill`). 23 frontend tests (vitest): button states and result display. Mutation-checked (33 deliberate breaks: 31 caught, 2 equivalent).
- [x] Also verified once outside the suite against real headless Chromium on a local test page with a throwaway profile (fills the five supported types, keeps pre-typed text, skips read-only/disabled/date/select/file/duplicate-id fields, 0 clicks, 0 submits, no navigation) and through the dashboard with a fake browser.
- [x] New frontend dev dependencies for the tests: `vitest`, `jsdom` (26, for Node 22.9), `@testing-library/react`, `@testing-library/jest-dom`, `@testing-library/user-event`; `npm test`.
- [ ] Not done in 9.5 (by design): resume/file upload, dropdowns, radio buttons, checkboxes, dates, numbers, any click, submission, CAPTCHA/bot-challenge handling, multi-step forms, remembering a fill, undo.

### 9.6 — Dropdown and radio-button autofill (implemented; never submits)

- [x] `src/browser/autofill.py` now makes exactly three kinds of write (a test counts one call site for each and bans every other action): `locator.fill` (text), `locator.select_option(value=...)` (standard `<select>`) and one `locator.check()` (a radio button). Checkbox, upload, key press, click, navigation and submit remain absent from the source.
- [x] Matching (`pick_choice`, pure): the approved answer must *equal* exactly one usable choice's value or visible label (whitespace collapsed); failing that, differ from exactly one only in letter case. Several candidates -> `ambiguous_option` skip; none -> `no_matching_option` skip. No fuzzy matching, no equivalence (`USA` is not `United States`), no prefix, no position. Disabled, hidden and placeholder choices (empty value, hidden option, a first option that is disabled or reads "Select...") are never usable.
- [x] Dropdowns: re-read live in the page (`SELECT_STATE_JS`, read-only) immediately before choosing: tag must still be `select`, not multiple, visible, enabled, in the inspected form; its choices must equal both the re-inspected and the prepared choices (added/removed/renamed/re-valued -> `changed`); the chosen value must be unique among the options; read back afterwards (that option, not a placeholder, is selected) or the field is reported skipped/`failed`.
- [x] Radio groups: the group is every `input[type=radio]` with the inspected `name` (`RADIO_GROUP_JS`, read-only, `evaluate_all`); the choices the inspection would count must be exactly the inspected ones, in order, all in the inspected form; a single choice is located by its own `id` (else `name` + `value`) only when exactly one element matches and is re-read right before `check()`; a lone radio button, a nameless one, and a `display: none` styled input are skipped, never forced; after checking, exactly that choice must be the checked one.
- [x] Existing selections: a dropdown with a non-placeholder option selected, or a radio group with a button checked, is kept (`existing_selection`, "Existing selection kept") unless that field's key is in `overwrite_keys`; one already set to the approved answer is left alone and offers no replacement. Which option is selected is held in server memory only to decide this and is never reported. (A `<select>` with no placeholder always has its first option selected by the browser, so it counts as selected: replacement is one click.)
- [x] Unchanged 9.5 protections (all of its tests still pass): approved non-blank answers only from `list_approved_answers`, EEO questions skipped (now also for dropdowns/radios), the inspected tab / URL / form-keys checks, `Origin` check, browser worker thread, per-field read-back, abort on navigation, closed-browser handling. New: dropdown and radio questions that ask for consent, certification or acknowledgment are skipped (`consent`).
- [x] Result model: each field now carries `field_type`; new skip codes `no_matching_option`, `ambiguous_option`, `existing_selection`, `consent`. `schema.d.ts` regenerated with `openapi-typescript` from the app's OpenAPI document (diff: only these additions and the endpoint description).
- [x] Dashboard: filled and skipped dropdowns/radios show a "Dropdown" / "Radio buttons" badge and the reason; "Existing selection kept" badge; **Replace with approved answer** opens a field-specific "Replace the existing selection?" confirmation and sends `only_keys`/`overwrite_keys` for that one field; card and confirmation text describe the new support and limits.
- [x] Tests (+136 Python, +8 frontend): `tests/test_autofill_choices.py` (106, fake Playwright: matching rules, every dropdown and radio case in the milestone list, consent, EEO, blank, changed form, wrong tab/URL, closed browser, stale elements, navigation mid-fill, only fills/selects/checks and nothing else, manager tab ownership), `tests/test_autofill_real_browser.py` (22, **real headless Chromium**, throwaway profile, local `127.0.0.1` pages, skipped if Chromium is missing: real change events, optgroup-disabled options, preselected values, options/radios changed after inspection, hidden styled radios, consent/EEO groups, a form with a submit button, file input and terms checkbox proving 0 submits / 0 uploads / only the chosen radio clicked / no navigation, a tab that moved, a closed tab), `tests/api/test_autofill_api.py` (+10) and 2 updated 9.5 tests (select/radio are no longer "unsupported"; the fake-locator guard and the source guard now allow exactly the three writes). Mutation-checked: 31 deliberate breaks of `autofill.py` (fuzzy matching, case-insensitive ambiguity, disabled/hidden/placeholder choices usable, existing selections overwritten, changed options/choices/form not detected, consent/EEO/blank guards removed, post-read-back removed, duplicate values/ids allowed, tag/visibility checks removed, ...); 1 first survived (the re-read of a single radio button before `check()`), a test was added, and all 31 are now caught; the source was restored byte-identical each time.
- [x] Verification: `python -m pytest -q` **1077 passed** (941 before, +136); `npm test` **31 passed** (23 before, +8); `npm run typecheck`, `npm run lint` and `npm run build` pass. Real `config/*.json`, `.env`, `data/jobs.db` and `data/browser-profile` unchanged (SHA-256 / size / modification time compared before and after); no real job application was opened or submitted.
- [ ] Not done in 9.6 (by design): checkboxes, file/resume upload, dates, numbers, multi-selects, custom (non-`<select>`) dropdown widgets, searchable "type to filter" lists, submission, multi-page forms, new AI answer generation.

### 9.7 — Resume upload through standard file inputs (implemented; never submits)

- [x] `src/documents.py` (pure, no browser): `load_resume(master_resume, allowed_dirs)`. Path rules: plain path only (no control characters, `..` part, drive-relative form, alternate data stream, `~`, network share, over 500 characters); inside an approved folder (`JOB_AGENT_DOCUMENT_DIRS`, default `resume`) lexically *and* after `realpath`; no symlink or junction below that folder; must exist and be a regular file. File rules: `.pdf .docx .doc .rtf .txt`; 1 byte to **10 MB** (checked by size before reading, and again on the bytes read); the first bytes must match the extension (PDF header, Word zip with `[Content_Types].xml` and `word/`, OLE header, `{\rtf`, UTF-8 without NUL); MIME type derived from the extension. Errors are typed (`not_configured`, `invalid_path`, `path_traversal`, `outside_allowed_directory`, `symlink`, `not_found`, `not_a_file`, `bad_extension`, `empty`, `too_large`, `type_mismatch`, `unreadable`) with messages that never contain the path, the folder or file content. The file is read once and the same bytes are what is uploaded.
- [x] `src/browser/upload.py`: the only code that uploads. One call site, `locator.set_input_files(files={name, mimeType, buffer})` (a test bans every other action and bans passing a path, `open(` and the profile/storage/documents modules). Read-only page scripts: `FILE_STATE_JS` (tag, type, `accept`, `multiple`, folder picker, disabled, counted, form index, and only the *number* of files) and `FILE_VERIFY_JS` (compares name and size inside the page, returns one word).
- [x] Safety before uploading (`UploadRefusedError`, a kind of `AutofillRefusedError`, HTTP 409): the tab is the one `BrowserManager` opened *and* inspected for this job (a reopened, closed or user-opened tab is not used; no browser is started and no page opened); the inspection is at most 30 minutes old (new `BrowserSession.inspection_age`); the page address is still the inspected one; the form's field keys equal the prepared form's; a form must be found. Per field: it must still be a `file` field with the same label, a resume field (a cover letter or other document never receives the resume; one that mentions both is `other`), the same `accept` list (compared normalised) and `multiple`, `accept` must allow the resume's extension or MIME type, a real `input[type=file]` (not a folder picker), in the same form, enabled and counted by the inspection (a standard input behind a visible styled label is fine), found by `id` (else `name`) with exactly one match.
- [x] Existing attachments are kept (`existing_attachment`, `can_replace`) unless the request says `replace_existing`. After uploading the input is read back: `uploaded` only if it holds exactly that file; a page that cleared the input is `unconfirmed`, as is one that moved on after the upload (`navigated`).
- [x] API (`src/api/routers/uploads.py`): `GET /api/jobs/{id}/upload-plan` (resume name/size/type/SHA-256 or a typed problem, plus each saved file field with eligibility and reason; no browser) and `POST /api/jobs/{id}/upload-resume` (body `{confirm: true, field_key, file_name, file_size, file_sha256, replace_existing?}`, one field per request; unknown extra keys such as a `path` are rejected; the reviewed name/size/hash must match the file now; the field must be one of this job's saved file fields; same URL validation and `Origin` check as the other browser endpoints). Statuses: 409 state problems (missing profile/resume, page/form/tab/inspection, changed file), 413 too large, 422 invalid resume or ineligible field. Responses and logs never contain a path or file content (tests assert it). The profile's resume location is never sent to the AI; `tests/conftest.py` now points `JOB_AGENT_DOCUMENT_DIRS` at a temp folder and fails any read of the real `resume/`.
- [x] Dashboard: "Upload resume" card (shown once the inspected form has a file field): resume file name, size and type; each file field with required/optional, kind, accepted types and, for skipped fields, why; a per-field **Upload resume…** whose confirmation names the file, its size and the field; success / not-confirmed / skipped results that say the application has **not** been submitted; **Replace attachment…** with its own confirmation. No path is ever shown. `schema.d.ts` regenerated with `openapi-typescript` (additions only).
- [x] Tests (+215 Python, +20 frontend): `tests/test_documents.py` (65: valid, missing/blank config, missing file, directory, extensions, content/MIME mismatch, empty, oversized, growth while reading, traversal, outside, prefix-sibling folder, several folders, network/malformed/ADS paths, text-instead-of-path, symlinks and junctions, no path in any message); `tests/test_upload.py` (97, fake Playwright: classification, `accept` matching, single/multiple inputs, accepted/unsupported/changed types, existing attachment, cover letter/other fields, hidden/disabled/folder/other-form inputs, detached, cleared input, wrong URL/form/closed browser/navigation, manager tab ownership, stale inspection, worker thread, source and script guards); `tests/api/test_upload_api.py` (36: plan, every resume problem on plan and upload, confirmation, changed file, wrong job/field, eligibility, existing attachment, approval/autofill/inspection never upload, Origin, stale inspection, tabs, logging); `tests/test_upload_real_browser.py` (17, **real headless Chromium**, throwaway profile, temporary resume, local pages: the bytes arrive hash-identical, real `change` event, 0 submits / no clicks / checkbox and other inputs untouched, hidden styled input, multiple input, directory picker, existing attachment and replacement, a page that clears the input, changed `accept`, moved/closed tab, custom drop zone never touched). Mutation-checked: 35 deliberate breaks of `upload.py`, `documents.py`, the router and the manager; 31 caught directly, 4 survived because a second layer catches the same thing, and breaking both layers at once was caught in all three cases tried (accept list, file-type check, empty file); the fourth (`any field type accepted`) is the same pair as the file-type check.
- [x] Verification: `python -m pytest -q` **1292 passed** (1077 before, +215); `npm test` **51 passed** (31 before, +20); `npm run typecheck`, `npm run lint` and `npm run build` pass. Real `config/*.json`, `.env`, `data/jobs.db`, `resume/` and `data/browser-profile` unchanged (SHA-256 / size / modification time compared before and after); no real job application was opened or submitted.
- [ ] Not done in 9.7 (by design): cover letters or any file other than `master_resume`, choosing among several documents, drag-and-drop or button-driven upload widgets, folder uploads, checkboxes, submission, multi-page forms, new AI features.

### 9.8 — Multi-step application workflow (implemented; never submits)

- [x] `src/browser/workflow.py` (pure, no browser): an in-memory `ApplicationWorkflow` per job application (keyed by the job's unique application address) for the one app-owned tab. Tracks the current page address, the current step (identified by `form_fingerprint`, a hash of the fields' keys and types in any order, never the title or address alone), the steps visited, whether the current step was inspected / filled (answers filled, skipped, resume status), whether the page is a final review, and whether the workflow is blocked. No database change; lost on server restart.
- [x] Invalidation: another tab or a closed tab / browser, a page that moved without this app, an inspection older than 30 minutes, or a click in progress stop all filling, uploading and moving on until the next inspection; a different tab starts a new workflow from scratch. A form replaced or an address changed without this app starts a new step record (what was filled before is not assumed to be there); returning to a visited step forgets what was filled on it; a few fields added to the same step (a revealed follow-up) keeps it the same step.
- [x] Loop prevention: Next pressed on a step that does not change (noted, then a loop after the second try), arriving back at a visited step after Next (`repeated_step`), going back and forth by hand more than twice, and more than 25 steps all stop the workflow.
- [x] `src/browser/navigation.py`: two read-only page scripts (`STEP_FACTS_JS`: buttons with their form, headings, review sections, step markers, a visible CAPTCHA, a password field; `CONTROL_STATE_JS`: one button's facts) and the **only click in the project** (`click_verified`, one call site; a test lists every page-acting call in `src/` with its count). It clicks exactly one control that `verify_next` re-read and found identical to the verified one.
- [x] Verified next-step control (`assess_page`, pure): a standard `<button>` / `<input type=button|submit>` in the application's own form (same scope as the inspection), visible, enabled, no `formaction` / `formtarget`, not a menu, whose text and accessible name agree and are exactly one of nine Next / Continue phrases, with nothing submit-like in its text, `id` or `name`; a submit-type button only on a page with multi-step markers; exactly one candidate and no submit-style button beside it. Missing, ambiguous, disabled or unverifiable -> `manual_intervention`, nothing clicked, "advance in the browser yourself".
- [x] `POST /api/jobs/{id}/application-workflow/advance` (body `{confirm: true, step_fingerprint, skip_unprocessed?}`; `confirm` must be `true`, unknown keys rejected): refuses (409, nothing clicked) unless the tab is inspected and unchanged, the confirmed step is the current step, the step was filled / uploaded or explicitly skipped, and a fresh re-read of the page still shows a verified next control and is not a final review, CAPTCHA, sign-in or another website. After the click the old inspection is dropped, the page is given time to change, an external redirect (not read) or a pop-up tab (not followed) stops everything, and the new page is inspected and returned. `GET /api/jobs/{id}/application-workflow` reads memory only.
- [x] Final review detection (`assess_page`): heading, review/summary container with label/value rows, three or more rows, a final submit-style button (counted, never clicked) and "nothing left to fill"; a submit button plus a review signal, or two review signals = *likely*; one review signal = *possible*; both stop navigation and show "Ready for your review ... NOT submitted" with the address and a completed / skipped / needs-attention summary. A plain single-page form with a Submit button is not called a final review.
- [x] Cross-step rules: fill and upload read the live form on every call and now also refuse a form that is not the inspected step (`form_check`); approvals stay per field key and are used only for fields on the inspected step; exact-question legal answers, EEO exclusions, consent / certification / checkbox protections unchanged; the resume is never uploaded a second time in an application unless the request carries `replace_existing` (and the existing-attachment protection still applies).
- [x] Hazards: visible CAPTCHA / challenge page, sign-in page, another website, pop-up tab, no form. The app never solves, clicks or enters a CAPTCHA.
- [x] Dashboard: **Application steps** card (current step, completed / skipped / needs attention steps, inspection status, answers filled, resume status, **Inspect / Reinspect current step**, **Go to next step…** with a confirmation dialog that lists what is waiting and requires ticking "move on without filling" when something was not done, a final-review notice with the address, manual-intervention alerts) and the permanent line "Application submitted: No". The upload card offers **Upload again…** (an explicit confirmation) once the resume was attached. The inspection shown by the other cards now also follows a move to the next step. `schema.d.ts` regenerated with `openapi-typescript` (diff: additions only).
- [x] Tests (+221 Python, +30 frontend): `tests/test_workflow_state.py` (101: fingerprints, initial step, progression, repeated steps, loops, address changes, invalidation, hosts, pending items, upload-twice rule, button wording, final-review signals), `tests/test_workflow_navigation.py` (58, fake Playwright: valid / ambiguous / missing / disabled / look-alike controls, confirmation, step skipped, reinspection, redirect, pop-up, loop, CAPTCHA, sign-in, failed click, button changed before click, tab and browser ownership, stale inspection, nothing but a verified Next is ever clicked), `tests/api/test_workflow_api.py` (30: each step on its own, no approval reuse across questions, exact legal question, EEO, consent, resume only on resume fields and never twice, nothing assumed filled after navigation, final review, no submit endpoint, no answers in responses, Origin, confirm), `tests/test_workflow_security.py` (18: the whole list of page actions in `src/`, no key press / mouse, no `form.submit()` / `requestSubmit()`, read-only page scripts, every combination of up to three look-alike buttons only ever clicks a next control, no consent, no CAPTCHA handling, no navigation by itself), `tests/test_workflow_real_browser.py` (14, **real headless Chromium**, throwaway profile, local pages, request log checked: single-page and multi-page flows, final review, Next beside Submit, CAPTCHA, invisible badge, other website, stuck step, pop-up, closed tab, moved page, fill after moving on). Frontend: `src/lib/workflow.test.ts` (13), `WorkflowCard.test.tsx` (15), `UploadCard.test.tsx` (+2).
- [x] Verification: `python -m pytest -q` **1513 passed** (1292 before, +221); `npm test` **81 passed** (51 before, +30); `npm run typecheck`, `npm run lint` and `npm run build` pass. Real `config/*.json`, `.env`, `data/jobs.db` and `data/browser-profile` unchanged (SHA-256 / file listing compared before and after); no real job application was opened or submitted.
- [ ] Not done in 9.8 (by design): submission of any kind, automatic consent or certification, CAPTCHA handling, clicking anything but a verified Next / Continue button (no Back, Save, Review or link clicks), custom drag-and-drop uploads, new AI features, persistent (database) workflow state, other languages' button wording.

### 10.1 — Application readiness validation (implemented; read-only, never submits)

- [x] `src/browser/validation.py`: read-only comparison of the live application tab with the inspected fields, approved answers, resume and workflow state. Three read-only page scripts (`CONTROL_STATE_JS`, `RADIO_VALIDITY_JS`, `PAGE_ERRORS_JS`; native `validity` flags only: no `checkValidity()` / `reportValidity()`, no `validationMessage`, no events) plus the existing read-only dropdown / radio / file scripts. Values are compared inside the page and only status words come back.
- [x] Field statuses `verified`, `missing`, `mismatch`, `skipped`, `unsupported`, `needs_review`, `invalid` for text, dropdown (placeholder / disabled / exact-match), radio, checkbox (presence only) and file (resume name + size) fields; overall `ready_for_review` / `needs_attention` / `cannot_validate`, no percentage. What the app filled or uploaded earlier is used only to explain a problem, never to pass a field.
- [x] `BrowserManager.validate_url` reuses the workflow's tab / page / 30-minute rules and the inspected-form check; a stale, closed, moved or changed page is a `cannot_validate` report with `reinspection_required`. `POST /api/jobs/{id}/validate-application` (no body, no database change, no migration).
- [x] Dashboard: **Readiness check** card (Run validation / Run validation again, headline, counts by status, field labels with explanations, page errors, re-inspect prompt, "Ready for your review" wording, result cleared when the page is inspected again).
- [x] Tests (+49 Python, +7 frontend): `tests/test_validation.py` (39, fake Playwright: blank / matching / different values, dropdowns, radios, resume, skipped / unsupported, native validity, stale / moved / changed / closed, nothing mutated, no private data in report or logs, read-only scripts), `tests/api/test_validation_api.py` (7), `tests/test_validation_real_browser.py` (3, **real headless Chromium**: native validity, no page event or focus change, page errors), `ReadinessCard.test.tsx` (7); the security test now also scans the validation scripts and still lists every page-acting call.
- [x] Verification: `python -m pytest -q` **1562 passed** (1513 before); `npm test` **88 passed** (81 before); `npm run typecheck`, `npm run lint`, `npm run build` pass. `schema.d.ts` regenerated (additions only). Real `config/*.json`, `.env`, `data/jobs.db`, `resume/` and `data/browser-profile` untouched.
- [ ] Not done in 10.1 (by design): fixing anything found, submission, checking earlier steps, reading custom dropdowns or checkbox groups, content-hash comparison of the attached resume, percentages.

### 10.2 — Final application review dashboard (implemented; frontend only, never submits)

- [x] **Final review** card on the Job Detail page: application header (company, title, URL, current step, last validation, status), readiness counts (no percentage), "only you can confirm" list, fields grouped (personal / contact / education / employment / questions / documents / other) with status, explanation and action needed (problems first, quiet sections collapsible), document review (resume appears attached / uncertain / unsupported, file name only, never a path), workflow review (completed steps, current step, final review page detected vs "Application submitted: No", more steps may follow, reinspection needed) and a six-item manual checklist.
- [x] Reuses the Step 10.1 result (no second validator) and the existing workflow, upload-plan and Open Application actions. The latest check lives in the query cache and is shared with the Readiness card; it is missing until run and stale when older than 30 minutes, after a newer inspection, on another step, when the page needs inspecting or when the check could not run (nothing is shown as verified then). Inspecting clears it.
- [x] The checklist is the user's own confirmation: never auto-ticked, not verified, session-only (no storage, no migration). "Ready for your review" only for a current `ready_for_review` with no unreadable required field. No submit control, endpoint or wording.
- [x] No backend change; no database change.
- [x] Tests (+19 frontend): `FinalReviewCard.test.tsx` (19: header, missing / stale / cleared / rerun, ready vs needs attention, every status, unsupported required, grouping and collapsing, documents, workflow vs submitted, checklist, no submit wording, no paths).
- [x] Verification: `npm test` **107 passed** (88 before); `npm run typecheck`, `npm run lint` and `npm run build` pass; `python -m pytest -q` still **1562 passed** (no backend change). Real `config/*.json`, `.env`, `data/jobs.db`, `resume/` and `data/browser-profile` untouched.
- [ ] Not done in 10.2 (by design): submission, persistent checklist, content comparison of documents, reading custom dropdowns.

### 10.3 — Manual application recording (implemented; records the user's confirmation only)

- [x] `POST /api/jobs/{id}/mark-applied` (body `{confirm: true}`, unknown keys rejected; Origin checked): sets status `APPLIED` and today's `application_date` (existing `YYYY-MM-DD` convention) with one conditional `UPDATE`; no migration, no new table, no copied company / title / URL. Writes the job record only and never touches the browser.
- [x] Duplicate protection: a job that is `APPLIED` / `OA` / `INTERVIEW` / `OFFER` or already has an application date is refused with `409` naming the existing date, which stays unchanged. The generic `PUT /status` (and CLI) remain the separate, explicit way to correct a date.
- [x] **Record your submission** card (Job Detail): Mark as Applied, a confirmation dialog whose button needs the statement "I confirm that I personally submitted this application on the employer's website." ticked, then *Applied* + date and a disabled action; the status picker's "Applied" opens the same dialog. The Jobs page shows the existing Applied badge and filter. Nothing the app observes (final review page, readiness, fill, upload) marks a job as applied.
- [x] Tests (+14 Python, +9 frontend): `tests/api/test_mark_applied_api.py` (confirmation required, success and date, twice refused, date preserved, already-applied statuses, unknown job / foreign origin, browser never used, no submit endpoint), `MarkAppliedCard.test.tsx` (confirmation, cancel, success, server refusal, already applied, wording, Jobs table).
- [x] Verification: `python -m pytest -q` **1576 passed** (1562 before); `npm test` **116 passed** (107 before); `npm run typecheck`, `npm run lint`, `npm run build` pass. `schema.d.ts` regenerated (additions only). Real `config/*.json`, `.env`, `data/jobs.db`, `resume/` and `data/browser-profile` untouched.
- [ ] Not done in 10.3 (by design): un-marking, interview / rejection / offer tracking, notes, reminders, timelines, a time of day, a tracking dashboard.

### 11.1 — Lever job discovery (implemented; read-only public API)

- [x] `src/discovery/lever.py`: client for Lever's public Postings API (GET only, paged `limit` / `skip` with loop guards, timeouts, 404 / 429 (Retry-After) / other HTTP errors, invalid JSON, malformed postings skipped and counted, no retries, no live calls in tests). Postings carry their descriptions, so `get_job` makes no request.
- [x] Normalization without invention: stable posting id, `hostedUrl`, site name as company, location + `allLocations`, workplace and employment type (notes only), annual `salaryRange` only (else an explicit range in the text, else unknown), `createdAt` -> UTC.
- [x] Shared plumbing: `SourceError` / `SourceNotFoundError` / `BoardListing` in `discovery/models.py` (Greenhouse's errors subclass them); `DiscoveryService` takes any `JobSource` client; per-source breakdown, `merge_summaries`, `run_discovery_sources` (shared database and seen addresses, so a job on two sources is counted once even in a dry run).
- [x] Configuration: `lever.sites` in `config/discovery.json` (validated slugs; private file stays git-ignored; the example has one placeholder; old configs still load). Greenhouse configuration and behaviour unchanged (existing tests untouched apart from two response-shape assertions that gained `source` / `sources`).
- [x] CLI `discover --source greenhouse|lever|all [--site]`, API `POST /api/discovery/run` `source` / `site` (dry run still the default; Greenhouse still the default source), dashboard source selector, per-source table and a source on each discovered job.
- [x] Existing jobs are never modified by discovery (no "updated" count by design); filters and scoring untouched.
- [x] Tests: `tests/test_lever.py` (66), `tests/api/test_discovery_lever_api.py` (22), `DiscoverJobsDialog.test.tsx` (7).
- [x] Verification: `python -m pytest -q` **1664 passed** (1576 before); `npm test` **123 passed** (116 before); `npm run typecheck`, `npm run lint`, `npm run build` pass. `schema.d.ts` regenerated (additions only). Real `config/*.json`, `.env`, `data/jobs.db`, `resume/` and `data/browser-profile` untouched; no live Lever call was made.
- [ ] Not done in 11.1 (by design): Ashby or other sources, Lever's EU instance, application forms on Lever, updating existing jobs, live Lever calls in tests.

### 11.2 — Ashby job discovery (implemented; read-only public API)

- [x] `src/discovery/ashby.py`: client for Ashby's public job-posting API (`GET /posting-api/job-board/<board>?includeCompensation=true`, one request per board because the documented API has no pagination; timeouts, 404 / 429 (Retry-After) / other HTTP errors, invalid JSON, wrong structure, malformed postings skipped and counted, no retries, no per-job requests).
- [x] Normalization without invention: the documentation lists no per-job id, so the id is an `id` field if present else `<board>/<jobUrl slug>` (never colliding across companies); `isListed: false` is not published; board name as company; `location` + `secondaryLocations`; workplace / employment type in notes only; salary only from an explicit annual `Salary` component with a currency in the posting's own `compensation` (else an explicit range in the text when there is no compensation block, else unknown).
- [x] Configuration: `ashby.boards` in `config/discovery.json` (validated slugs; the private file stays git-ignored; the example has one placeholder; configs without it still load). Greenhouse and Lever configuration and behaviour unchanged.
- [x] CLI `discover --source ashby [--board]` (also in `--source all`), API `source: "ashby"` (+ `board`), dashboard source selector; dry run still the API / dashboard default and the CLI still saves unless `--dry-run`.
- [x] Tests: `tests/test_ashby.py` (83), `tests/api/test_discovery_ashby_api.py` (22), `DiscoverJobsDialog.test.tsx` (+1); one message in the Lever API test updated for the new source name.
- [x] Verification: `python -m pytest -q` **1769 passed** (1664 before); `npm test` **124 passed** (123 before); `npm run typecheck`, `npm run lint`, `npm run build` pass. `schema.d.ts` regenerated (additions only). Real `config/*.json`, `.env`, `data/jobs.db`, `resume/` and `data/browser-profile` untouched; no live Ashby call was made.
- [ ] Not done in 11.2 (by design): other sources, live Ashby calls in tests (**a live dry run against a real board is still advisable**: the documentation lists no per-job `id`, rate limits or error statuses, and its example places `compensation` inconsistently), updating existing jobs.

### 11.3 — Discovery reliability and source health (implemented)

- [x] Failure isolation across sources and boards; unexpected source errors are reported (sanitized, type only) and logged, never swallowed; single-source runs keep a clear error.
- [x] Run reporting: `status` / `started_at` / `finished_at`, per-source and per-board status and counts (retrieved = valid + malformed), skipped = not configured, zero postings = success; sanitized messages (`src/discovery/health.py`).
- [x] Source health: `GET /api/discovery/health` and one additive table `discovery_source_health` (counts, statuses, times, short sanitized error; no job data); written by real runs only, so a dry run leaves the database byte-identical; `last_success_at` survives later failures; old databases are unaffected.
- [x] Stale / closed postings investigated: no provider exposes closure (documented in `CAPABILITIES`, the health response and the README), so nothing is ever deleted, closed, withdrawn or rewritten from absence; tests cover absent, empty, failed and malformed responses and manual jobs.
- [x] CLI: By source table, board problems, `not configured`, exit 1 when a requested source fails (partial: 0); dashboard: source health panel in the discovery dialog, run status / dry-run flag / times / per-source table / failed boards in the result.
- [x] Tests: `tests/test_discovery_health.py` (38), `tests/api/test_discovery_health_api.py` (13), `DiscoverJobsDialog.test.tsx` (+4); existing Greenhouse, Lever and Ashby tests pass (three assertions updated for the new fields).
- [x] Verification: `python -m pytest -q` **1820 passed** (1769 before); `npm test` **128 passed** (124 before); `npm run typecheck`, `npm run lint`, `npm run build` pass. `schema.d.ts` regenerated (additions only). Real `config/*.json`, `.env`, `data/jobs.db`, `resume/` and `data/browser-profile` untouched; no live provider call was made.
- [ ] Not done in 11.3 (by design): closed-posting detection, expiry or deletion, scheduling / background runs, health for dry runs, a monitoring dashboard.

### 11.5 — Built In Boston assisted import (implemented; manual, no fetching)

- [x] No scraping, crawling, internal endpoints or browser automation of Built In (it publishes no API and restricts automated access): the user pastes a posting address and enters the details; the app never requests it.
- [x] `src/discovery/builtin.py` validates the address (https, `builtin.com` / `www.builtin.com`, `/job/...`; no credentials, odd ports, other hosts or listing pages); `POST /api/import/builtin/check` and `POST /api/import/builtin` (source `builtin`, existing `add_job`, normalized-URL duplicate detection across every source, 409 without overwriting, Origin check); `SQLiteStorage.find_job_by_url`.
- [x] Dashboard: import section in the discovery dialog (link to Built In Boston, address check, duplicate link, details form, review, confirmation); Built In jobs show as *Imported · Built In* and are not counted as automatic discoveries. Source health is unaffected.
- [x] Tests: `tests/api/test_builtin_import_api.py` (41; fails on any web request), `BuiltInImport.test.tsx` (20).
- [x] Verification: `python -m pytest -q` **1861 passed** (1820 before); `npm test` **148 passed** (128 before); `npm run typecheck`, `npm run lint`, `npm run build` pass. `schema.d.ts` regenerated (additions only). Real `config/*.json`, `.env`, `data/jobs.db` (SHA-256 unchanged), `resume/` and `data/browser-profile` untouched; no request to Built In was made.
- [ ] Not done in 11.5 (by design): fetching or parsing Built In, a CLI import, other job boards.

### 12.1 — Checkbox autofill (implemented; never submits, never unticks)

- [x] `src/browser/autofill.py`: standard `<input type="checkbox">` groups and single boxes. A group is ticked only for the options named exactly by the approved answer (`A; B`, existing `match_choices` approval rule, no new model or migration); a single box only for the approved answer `Checked`. Ambiguous, partial or non-matching answers skip the whole field with a reason; unanswered fields are never ticked.
- [x] Exclusions (checked on the field, every option and each live label, before any click): legal / consent / certification / acknowledgment / terms / privacy / background-check / signature / accuracy wording and all self-identification (EEO) items, whatever was approved (skip codes `consent` / `self_identification`).
- [x] Existing-selection protection: nothing is ever unticked; ticked boxes are kept, extra existing ticks are a reported conflict (no replacement offered), fully ticked answers are `already_selected` (new additive skip code).
- [x] Live safety: tab / inspection / form checks as before, then per box: same form, group, label, value, visible and enabled, not excluded; one unforced `check()` through the single call site `_check_once` (shared with radios, so the page-action list in the security test is unchanged); group read back after each tick; partial failures stop and report.
- [x] Dashboard: Checkboxes kind badge, Already selected / Existing selection kept badges, "Do this yourself" for excluded fields, updated card and confirmation wording. `schema.d.ts` regenerated.
- [x] Tests: `tests/test_autofill_checkboxes.py` (51, fake Playwright), 4 real headless Chromium tests in `tests/test_autofill_real_browser.py`, 2 API tests, frontend (+3). The fake Playwright gained checkbox state (`check` only; `uncheck` stays forbidden).
- [x] Verification: `python -m pytest -q` **1917 passed** (1861 before); `npm test` **150 passed** (148 before); `npm run typecheck`, `npm run lint`, `npm run build` pass. Real `config/*.json`, `.env`, `data/jobs.db` (SHA-256 unchanged), `resume/` and `data/browser-profile` untouched.
- [ ] Not done in 12.1 (by design): replacing or unticking existing selections, custom (non-`<input>`) checkboxes, any submission.

### 12.2 — Custom dropdown autofill (implemented; never submits, never replaces a selection)

- [x] Inspection: `role="combobox"` elements of any tag and visible `role="listbox"` lists that no combobox controls are collected (a combobox's own popup is not a field; a clickable element with no ARIA role never is); `FormField.custom` (`combobox` / `listbox`) is set only for an explicit role, an `id` and a single choice; everything else stays unsupported with a reason.
- [x] Autofill (`_fill_custom`): read-only `POPUP_JS` / `OPTION_JS`; open with one `_click_once`; bounded polling for async options; every option needs a unique id and `aria-selected`; exact text / `data-value` or unique case-insensitive match (`pick_choice`), never by index, never first-option; option verified inside the dropdown's own listbox; one click; result read back from `aria-selected` (a closed combobox is reopened once and closed again); a searchable empty combobox may be typed into with the exact approved text (`_fill_once`, restored if nothing matches).
- [x] Safety: existing selections never replaced or cleared (`existing_selection` / `already_selected`, no overwrite); legal / consent / certification / EEO dropdowns (label or option) never opened; label, form, role, visibility and enabled state revalidated; failures stop with a reason. The page-action allow-list in the security test gains exactly one entry: `autofill.py` `click` (single call site `_click_once`).
- [x] Dashboard: *Custom dropdown* kind badge, "Do this yourself" for custom dropdowns that could not be chosen safely, inspection card says which dropdowns are supported and why others are not. `schema.d.ts` regenerated.
- [x] Tests: `tests/test_autofill_custom_dropdowns.py` (46, fake Playwright with a small popup model), 6 real headless Chromium tests with a tiny widget script, frontend (+4).
- [x] Verification: `python -m pytest -q` **1969 passed** (1917 before); `npm test` **153 passed** (150 before); `npm run typecheck`, `npm run lint`, `npm run build` pass. Real `config/*.json`, `.env`, `data/jobs.db` (SHA-256 unchanged), `resume/` and `data/browser-profile` untouched.
- [ ] Not done in 12.2 (by design): replacing a selection, multi-select dropdowns, widgets without option ids / `aria-selected`, keyboard interaction, arbitrary clickable controls. **Check a real react-select-style form yourself once.**

### Not started (each needs its own milestone; submission always needs explicit human approval)

- [x] Application form detection (read-only, 9.3).
- [x] Application answer mapping and per-field approval (9.4; nothing is filled in).
- [x] Assisted filling of approved text answers, stopping for human review (9.5; text fields only).
- [x] Filling dropdowns and radio buttons from approved answers, stopping for human review (9.6; exact choices only).
- [x] Filling standard checkboxes from approved answers (12.1; legal / consent / EEO never). [x] Explicit ARIA custom dropdowns (12.2).
- [x] Resume upload to standard file inputs, only on explicit per-field confirmation (9.7; `master_resume` only).
- [x] Multi-step applications: per-step workflow, one verified Next click after explicit confirmation, stop at the final review page (9.8; never submits).
- [x] Read-only application readiness validation before the user's own review (10.1; never submits).
- [x] Final review dashboard: one place to review readiness, documents, steps and a manual checklist (10.2; never submits).
- [x] Manual "Mark as Applied" recording after the user submits themselves (10.3; user confirmation only).
- [x] Custom application-question answering: optional AI drafts, always unapproved (9.4).
- [ ] Application submission (human approval gate required).

## Remaining work (not implemented)

- [ ] **Application automation on top of the browser:** see Phase 4 "Not started". Next scope: checkboxes and custom dropdown/upload widgets, then cover letters; submission needs its own milestone and an explicit human-approval gate.
- [ ] Discovery sources other than Greenhouse, Lever and Ashby.
- [ ] Discovery quality: tighter title matching (false positives such as "Support Engineer, Infrastructure"), a recency cutoff, remembering jobs already rejected or dismissed so they are not re-fetched or rediscovered after deletion.
- [ ] Long discovery runs: run per board or in the background with progress instead of one synchronous request.
- [ ] Shortlist/dismiss buttons directly in the jobs list.
- [ ] Persist review flags (currently only in the job notes and the run results) so the UI can filter on "location unconfirmed".
- [ ] Profile and preferences editors in the web UI.
- [ ] Frontend automated tests (none exist; `src/lib/jobs.ts` and `src/components/jobs/jobFormModel.ts` hold pure, test-ready logic).
- [ ] Route-level code splitting (the JS bundle is about 588 kB, 185 kB gzipped; Vite warns above 500 kB).
- [ ] Resume tailoring and cover-letter drafts (not started; AI scoring is unchanged since Phase 1).

## Verification (Step 9.3: Python suite and frontend checks re-run)

Automated, run after the last code change:

| Check | Result |
|---|---|
| `python -m pytest -q` | **729 passed** (623 before Step 9.3, plus 106 new) |
| `npm run typecheck` / `npm run lint` / `npm run build` | all passed (exit 0; build prints Vite's existing >500 kB chunk warning) |
| API contract vs committed `schema.d.ts` | regenerated with `npm run gen:api` against a temporary-database server; the diff is purely additive (the new endpoint and its models) |
| Mutation checks (9.3) | 24 deliberate breaks (a tab chosen by address or position, no tab reuse, every frame read, `*` and attribute required detection removed, radios not grouped, empty choices kept, EEO category removed, no wait for late forms, error and browser pages inspected, combobox and password handling, no retry, load failure not reported, 502 mapped to 500, `Origin` and blank-URL checks skipped, the page script focusing an element or reading a typed value, the Python side clicking or reloading, a different script run) each failed at least one test; two first attempts were too weak and were fixed with new tests; sources restored byte-identical |
| Real Chromium, **headless**, temporary profile, local fixture pages (not part of the suite) | the full stack (manager, session, page script) read an old-style Greenhouse form (12 fields), a newer React-style form (6 fields, upload hidden behind a button, dropdown widget flagged) and a page with no form. Values typed beforehand were not captured; the page's HTML was byte-identical before and after, with 0 DOM mutations and the same URL |
| Real Chromium, headless, temporary profile, **four public postings** (one-time read-only look; not part of the suite) | Figma (`boards.greenhouse.io` redirect) and GitLab (`job-boards.greenhouse.io`) were read as Greenhouse forms (19 and 18 fields; Resume/CV required, EEO fields flagged, dropdown choices correctly reported as not read). This found and fixed three real-page problems that fixtures had missed: duplicate fields from a hidden helper input, upload buttons labelled "Attach", and display-none file inputs. Stripe (the form is on a separate "Apply now" page) and Coinbase (bot-challenge page) returned no form, which is the documented empty result. Nothing was filled or clicked |
| Dashboard in a real (headless) browser against a fake-browser backend on a temporary database | pending state, 11 fields / 8 required summary, badges (required, type, custom, voluntary), collapsible choices, "not read" note, empty-form state, 502 page-load error, 409 browser-in-use message, disabled button for a job with no URL; layout checked with a long title |
| Not verified | inspecting a page in the **headed** (visible) window from the dashboard was not run during development; employers' custom form widgets beyond the four postings above |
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

Python tests by area (as of Step 9.3): API 148 (jobs and config 31, discovery 44, open-application 38,
inspect-application 35), CLI 58 (existing
10, `discover` 32, `open-browser` 16), browser session 75, browser manager 23, application inspection 71, discovery filters 159,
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
