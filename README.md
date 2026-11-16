# Local AI Job Application Assistant

A local-first tool for finding software engineering jobs, tracking them through
your application pipeline, and comparing job descriptions with your candidate
profile. Everything runs on your own computer: a Python CLI, a local FastAPI
backend, a React dashboard, and one SQLite file. AI scoring uses the OpenAI API
only when you ask for it.

## What works today

- **Track jobs** from the CLI or the web dashboard: add, edit, delete, search,
  filter, sort, and move jobs through statuses (Discovered → Shortlisted →
  Applied → Interview → Offer, and so on).
- **AI match scoring** (needs an OpenAI API key): a structured assessment of a
  job against your profile, with required/preferred qualification analysis,
  matching skills, missing qualifications, and a match history.
- **Web dashboard**: overview, jobs table with filters, job detail with match
  analysis, and discovery controls.
- **Automated job discovery from Greenhouse boards**: finds entry- to mid-level
  software jobs in the US that fit your preferences, skips duplicates, and saves
  them for you to review. Available from the CLI, the API, and the dashboard.
- **A visible browser with its own saved login profile**: you log in to a job site
  by hand and the session is kept for next time. Start it with `open-browser`, or
  click **Open Application** on a job in the dashboard to open that job's posting
  in it. See "Browser sessions" below.

**Not implemented:** automating the browser beyond opening a page. Nothing detects
or fills in application forms, uploads resumes, answers questions, or submits
applications; the browser you open is entirely under your control. Also not built: resume
tailoring, cover letters, job sources other than Greenhouse, scheduled/background
discovery, and editors for your profile and preferences in the web UI.

## Architecture

```text
 CLI (Typer/Rich) ──┐
                    ├──► services ──► SQLite  data/jobs.db
 FastAPI  /api/* ───┘        │
        ▲                    └──► Greenhouse public job-board API (discovery only)
        │
 React app (Vite dev server proxies /api, or built into frontend/dist)
```

| Piece | Where | Role |
|---|---|---|
| Models and config | `src/models.py`, `src/profile.py` | Pydantic models for profile, preferences, jobs, discovery config; JSON config loaders |
| Storage | `src/storage.py` | SQLite schema, additive migrations, job and match-history persistence |
| Job workflows | `src/job_service.py` | Shared by the CLI and the API |
| AI scoring | `src/matcher.py` | OpenAI assessment; the final score is computed locally from your weights |
| CLI | `src/main.py` | Typer/Rich commands, including `discover` |
| HTTP API | `src/api/` | FastAPI app, routers, dependencies, schemas |
| Discovery | `src/discovery/` | `filters.py` (pure rules), `greenhouse.py` (API client), `service.py` (orchestration), `runner.py` (wiring shared by CLI and API), `models.py` |
| Browser | `src/browser/session.py` | Playwright persistent-profile browser: profile path safety, one-session lock, launch/shutdown. No page automation. |
| Frontend | `frontend/` | React + TypeScript, Vite 6, Tailwind CSS v4, shadcn/ui, TanStack Query, React Router |

SQLite keeps jobs and match history in separate tables (`jobs`,
`matching_results`). Application status is the current state; each scoring run
is retained. Jobs found by discovery additionally record `source`,
`external_id` and `posted_at` (all empty for jobs you add by hand).

## Setup

Requirements: **Python 3.12+**, and for the dashboard **Node.js 20.19+ or 22+**
with npm (developed on Node 22.9).

### Python environment

From the project folder in PowerShell:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -e ".[dev]"
```

The editable install includes the runtime dependencies (including FastAPI,
Uvicorn and HTTPX) and pytest. `python -m pip install -r requirements.txt`
installs only the runtime dependencies. In VS Code, run **Python: Select
Interpreter** and choose `.venv\Scripts\python.exe`.

### Frontend dependencies

```powershell
cd frontend
npm install
```

If `npm install` fails in Git Bash with `ERR_INVALID_ARG_TYPE ... "file"
argument ... undefined`, the `ComSpec` variable is empty: run
`export ComSpec='C:\Windows\System32\cmd.exe'` first, or use PowerShell.

### Browser (Playwright)

The Python package is installed with the project dependencies (above). The browser
it drives, Chromium, is a separate one-time download:

```powershell
python -m playwright install chromium
```

Run it with the virtual environment active. The download is large (about 740 MB on
disk: Chromium, its headless shell and helpers) and is stored in Playwright's own
cache (`%LOCALAPPDATA%\ms-playwright` on Windows), not in the project. It is only
needed to launch the browser; the test suite never needs it.

### Environment variables

Copy `.env.example` to `.env` for local settings. All are optional except the API
key if you want AI scoring. Real environment variables take precedence over
`.env`.

| Variable | Default | Purpose |
|---|---|---|
| `OPENAI_API_KEY` | none | Needed only for AI scoring (`score`, "Run match") |
| `OPENAI_MODEL` | `gpt-4o-mini` | Model used for scoring |
| `JOB_AGENT_DATABASE` | `data/jobs.db` | SQLite database |
| `JOB_AGENT_PROFILE` | `config/profile.json` | Candidate profile |
| `JOB_AGENT_PREFERENCES` | `config/preferences.json` | Job preferences and score weights |
| `JOB_AGENT_DISCOVERY` | `config/discovery.json` | Greenhouse boards for discovery |
| `JOB_AGENT_BROWSER_PROFILE` | `data/browser-profile` | Folder for the dedicated browser profile (`open-browser`) |
| `JOB_AGENT_ALLOWED_HOSTS` | `localhost,127.0.0.1` | API only; accepted `Host` headers (see the API security notes) |

Never commit `.env` or paste an API key into source files.

### Profile and preferences

The repository ships blank templates and assumes no facts about you. Create the
local files, which are ignored by Git, with:

```powershell
python -m src.main init-config
```

This creates `config/profile.json` and `config/preferences.json` from their
`*.example.json` templates and never overwrites existing files. (It does not
create the discovery config; see below.) Edit:

- `config/profile.json`: your verified facts and approved materials.
- `config/preferences.json`: job titles, locations, work arrangements, salary
  floor, technologies, company preferences, seniority, exclusions, and score
  weights.

```json
{
  "employment": [
    {
      "company": "Example Company",
      "title": "Software Engineer",
      "start_date": "2023-01",
      "current": true,
      "responsibilities": ["Built backend services"],
      "accomplishments": [],
      "technologies": ["Python"]
    }
  ],
  "technical_skills": ["Python"]
}
```

Only enter information that is accurate and approved for use. Check both files
with `python -m src.main validate-config`.

### Discovery configuration

Discovery reads the list of Greenhouse company boards from
`config/discovery.json`, which is private and ignored by Git. Create it from the
template and edit the list:

```powershell
copy config\discovery.example.json config\discovery.json
```

```json
{ "greenhouse": { "boards": ["figma", "stripe"] } }
```

A board token is the last part of a company's Greenhouse URL
(`boards.greenhouse.io/<token>`). `config/discovery.example.json` lists 18
starter boards (stripe, figma, gitlab, coinbase, robinhood, reddit, pinterest,
lyft, instacart, twilio, okta, mongodb, elastic, asana, duolingo, databricks,
vercel, brex). Each answered the Greenhouse API with HTTP 200 when they were
checked on 2026-11-12; companies can move or remove their boards, and any board
that fails is reported without stopping the run. You can also check one board
without any config file: `discover --board <token>`.

Discovery reuses these fields of `config/preferences.json`: `job_titles`,
`excluded_companies`, `minimum_salary` and `salary_currency`. The other
preference fields are not used by discovery.

## Running it

Backend API (listens on `127.0.0.1:8000`; interactive docs at `/docs`):

```powershell
python -m src.api
```

Frontend in development (a second terminal, from the project folder):

```powershell
cd frontend
npm run dev        # http://127.0.0.1:5173, proxies /api to the backend
```

Production-style, with one process: run `npm run build` in `frontend/`, then
`python -m src.api` also serves the built app at <http://127.0.0.1:8000>.

| Command (in `frontend/`) | Purpose |
|---|---|
| `npm run dev` | Dev server with hot reload |
| `npm run typecheck` | TypeScript check |
| `npm run lint` | ESLint |
| `npm run build` | Typecheck and production build into `frontend/dist` |
| `npm run gen:api` | Regenerate `src/api/schema.d.ts` from the running API's OpenAPI document |

`schema.d.ts` is generated from the backend schemas, not written by hand. After
changing an API model, start the API and run `npm run gen:api`.

## CLI commands

Run from the project folder with `python -m src.main <command>`.

```powershell
python -m src.main init-config        # create missing profile/preferences files
python -m src.main validate-config    # validate profile and preferences

# Add a job from pasted text, or from a UTF-8 text file
python -m src.main add-job --company "Example Co" --title "Software Engineer" `
  --url "https://example.com/jobs/123" --location "Remote" `
  --salary '$120k-$150k' --description "Build and maintain Python services."
python -m src.main add-job --company "Example Co" --title "Software Engineer" `
  --description-file ".\data\job-description.txt"

python -m src.main jobs                       # list saved jobs
python -m src.main jobs --status DISCOVERED   # only jobs awaiting review
python -m src.main show 1                     # details and latest match
python -m src.main update-job 1 --location "Remote" --salary '$120k+'
python -m src.main update-status 1 SHORTLISTED
python -m src.main update-status 1 APPLIED --application-date 2026-11-05
python -m src.main score 1                    # AI match (needs OPENAI_API_KEY)
python -m src.main delete-job 1               # asks first; --yes skips the prompt

python -m src.main discover --dry-run                 # preview, saves nothing
python -m src.main discover --dry-run --board figma   # preview one board
python -m src.main discover                           # run and SAVE matching jobs
python -m src.main discover --board figma             # one board, saving

python -m src.main open-browser                       # visible browser, saved login profile
python -m src.main open-browser https://www.linkedin.com/login   # open a page first
```

`open-browser [URL]` opens a visible Chromium window (see "Browser sessions" below).
The optional URL must be an `http://` or `https://` address (a bare `example.com` is
treated as `https://example.com`). Close the window, or press Ctrl+C in the
terminal, to finish.

`add-job` needs `--description` or `--description-file`, and duplicate URLs are
rejected. Moving a job to `APPLIED` records today's date unless you pass an
application date.

`discover` options:

- `--dry-run`: find and filter jobs, but save nothing.
- `--board <token>`: check only that Greenhouse board and ignore
  `config/discovery.json`.

Without `--board`, the boards come from `config/discovery.json`; if that file is
missing the command explains how to create it. The command prints the database it
is using, a summary (boards attempted/succeeded, jobs listed, pre-filtered,
duplicates skipped, details fetched/failed, filtered after details, filtered by
salary, jobs added), the jobs added, and any errors and warnings. It exits 0 when
the run completes, even if some boards failed (they are listed); it exits 1 for
configuration problems, unexpected failures, or when no board could be checked at
all. Live requests are paced about 0.3 seconds apart.

Scoring combines four model-assessed dimensions: required qualifications (40%),
skills (25%), experience (25%) and preferences (10%). Edit the weights (they must
sum to 1.0) and the recommendation thresholds in `config/preferences.json`.

## Job discovery

Discovery is manual: it runs only when you start it. For each board it:

1. Lists the board's jobs.
2. Drops obvious mismatches using only the listing: excluded companies, titles
   that are not in your `job_titles`, senior roles, and non-US locations.
3. Skips jobs you already have (same Greenhouse job ID or same URL) without any
   further request.
4. Fetches full details only for what is left, then drops jobs whose stated
   salary ceiling is below your minimum.
5. Saves the rest with status **Discovered**.

| Rule | Behaviour |
|---|---|
| Title | Must match one of your `job_titles` (by words, so "Software Engineer, Backend" matches); with no `job_titles` set, any title passes this rule. Senior, Staff, Principal, Lead, Manager, Director, Head, Architect, VP, level III and above, internships and co-ops are dropped either way. Level I and II are kept. |
| Location | Kept if any listed location is in the US (including US-remote). Dropped only if every listed location is clearly outside the US. Vague locations (for example just "Remote" or "Hybrid") are kept and flagged **location unconfirmed**. |
| Salary | Dropped only when the stated maximum is below your minimum in your salary currency. Unknown, partial, or other-currency salaries are kept. Ranges that overlap your minimum are kept. |
| Companies | `excluded_companies` entries are skipped (whole-name match, ignoring "Inc"/"LLC" suffixes). |

Each saved job keeps its original posting URL, the posting date (`posted_at`),
and notes recording where it came from, any "location unconfirmed" flag, and
that it has not been verified as currently open. Running discovery again is safe:
jobs you already have are skipped.

**Reviewing discovered jobs.** Open them in the dashboard or with
`jobs --status DISCOVERED`, then:

- **Keep** a job by moving it to `SHORTLISTED` (or any later status).
- **Dismiss** one by setting it to `WITHDRAWN`. For jobs found by discovery,
  `WITHDRAWN` is used to mean "dismissed"; there is no separate dismissed status.
  Dismissing (instead of deleting) stops the job from being discovered again.

## Browser sessions (manual login)

`open-browser` launches a **visible** Chromium window that uses a dedicated,
persistent profile owned by this project. You log in to a job site yourself; the
login is stored in that profile, so it is still there the next time you open the
browser. This is groundwork for a future milestone. **Nothing is automated yet:**
the command does not detect or fill in forms, upload files, answer questions, or
submit anything, and it does not try to get around CAPTCHAs or any other site
restriction. Submitting an application will always require your explicit approval
when that is built.

Install and launch (PowerShell, from the project folder):

```powershell
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"            # installs the Playwright package
python -m playwright install chromium        # one-time browser download
python -m src.main open-browser              # opens the browser
```

Then log in to whatever site you want, by hand, and close the window when you are
finished. Run the command again later and you will still be logged in.

- **Where the profile is stored:** `data/browser-profile/`, relative to the folder you
  run the command from (run it from the project folder), or the folder named by
  `JOB_AGENT_BROWSER_PROFILE`. The folder is created automatically. A small lock
  file, `data/browser-profile.lock`, sits beside it.
- **It never uses your everyday browser.** It launches Playwright's own Chromium,
  not your installed Chrome or Edge, and refuses a profile folder that is, is inside,
  or contains a Chrome, Edge, Chromium, Brave, Vivaldi or Opera data folder.
- **One session at a time.** A second `open-browser` on the same profile is refused
  until the first window is closed. The lock is released automatically if a session
  crashes.
- **What persists.** Cookies with an expiry date, which most "keep me signed in"
  logins use, were verified to survive closing and reopening. Session-only cookies
  were verified **not** to, so a site that relies on them will ask you to log in
  again. Some sites (for example Google sign-in) may refuse logins from an
  automation-controlled browser; the tool does not work around that.
- **Resetting.** To forget every saved login, close the browser and delete
  `data/browser-profile/`.
- The profile holds your cookies and login tokens. It is ignored by Git; never
  commit, share, or copy it.

### Open Application (from the dashboard)

On a job's detail page, **Open Application** opens that job's URL in this same
visible browser, so the logins you saved are already there. Run the API
(`python -m src.api`) and the dashboard as usual; the first click starts the
browser and later clicks open new tabs in it. It only **opens the page**: nothing
is filled in, uploaded, answered, or submitted, and the job's status and score are
not changed.

- **One browser per API process.** The API owns a single browser window. Every click
  reuses it (a new tab each time; a tab you are working in is never replaced). If
  you close the window, the next click starts a fresh one, and within about two
  seconds the profile is released again so `open-browser` works.
- **While the dashboard's browser is open, `open-browser` is refused** with a message
  saying the profile is in use (and vice versa: Open Application returns a 409 with
  the same explanation if `open-browser` has it). Close the window you do not need.
- **Stopping the API closes the browser** it opened, so no window or process is left
  behind and the profile lock is freed.
- **The window is always visible**, even if a headless setting is configured.
- **A job without a usable URL** has the button disabled with the reason shown
  (no URL, or not an `http(s)` address). A bare address such as `example.com/jobs/1`
  is opened as `https://...`. `javascript:`, `file:`, `ftp:`, other schemes and
  addresses containing a username or password are refused.
- **If the page cannot load** (site down, bad DNS) the browser still opens and the
  dashboard shows a warning with the reason. If Chromium is not installed the
  dashboard tells you to run `python -m playwright install chromium`.
- **Other websites cannot trigger it.** A request carrying an `Origin` header other
  than the local dashboard (`http://localhost:5173`, `http://127.0.0.1:5173`, or the
  API's own address) is rejected with 403, so a web page you visit cannot make your
  computer open windows. Scripts without an `Origin` header (curl) still work.

## HTTP API

The FastAPI app in `src/api/` serves the same storage and services as the CLI
and shares `data/jobs.db` with it.

| Endpoint | Purpose |
|---|---|
| `GET /api/health`, `GET /api/overview` | Status and dashboard numbers |
| `GET, POST /api/jobs` | List and create jobs (list entries include `source` for discovered jobs) |
| `GET, PATCH, DELETE /api/jobs/{id}` | Read, edit, delete |
| `PUT /api/jobs/{id}/status` | Change application status |
| `POST /api/jobs/{id}/match`, `GET /api/jobs/{id}/matches` | Run and list AI matches |
| `POST /api/jobs/{id}/open-application` | Open the job's URL in the visible browser (no body; changes nothing) |
| `GET, PUT /api/profile`, `GET, PUT /api/preferences` | Read and replace configuration |
| `POST /api/discovery/run` | Run job discovery |

Errors are JSON `{"detail": "..."}`: 404 not found, 409 conflict (duplicate URL,
a discovery run already in progress, or the browser profile in use), 422 invalid
input or configuration (including a job URL that cannot be opened), 403 a request
from another website to open the browser, 502 AI provider failure, 503 missing
`OPENAI_API_KEY` or Playwright/Chromium not installed, and 500 for anything
unexpected (details go to the server log, not the response; a browser launch
failure returns its short summary).

### Discovery endpoint

`POST /api/discovery/run` accepts an optional JSON body:

```json
{ "dry_run": true, "board": null }
```

- `dry_run` **defaults to `true`**: with an empty body, or just `{}`, nothing is
  saved. A saving run needs an explicit `"dry_run": false` in a JSON body.
- `board` (optional): check only this Greenhouse board; omit it to use the boards
  in `config/discovery.json`.

```powershell
# Preview one board (dry run is the default)
Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8000/api/discovery/run `
  -ContentType 'application/json' -Body '{"board":"figma"}'
```

The response (HTTP 200) mirrors the CLI summary: `dry_run`, `boards`,
`boards_attempted`, `boards_succeeded`, `jobs_listed`, `malformed_listings`,
`prefiltered_out`, `prefilter_reasons`, `duplicates_skipped`, `details_fetched`,
`detail_failures`, `filtered_after_details`, `salary_filtered`,
`skipped_no_description`, `jobs_added`, `added` (id, company, title, URL and
review flags for each job; the id is `null` in a dry run), `errors` and
`warnings`. Job descriptions are not returned. Failing boards or jobs appear in
`errors` and do not fail the request, even if every board fails. Missing or
invalid configuration returns 422 with an explanatory message. Only one run can be
in progress at a time (409). The request is **synchronous**: it returns when the
whole run has finished.

### Local-only security assumptions

The API has **no authentication** and serves your profile, including contact
details, so it is built to be reachable only from your own computer:

- It binds to `127.0.0.1` by default. `python -m src.api --host ...` warns about
  any non-loopback address; do not expose it to a network.
- It accepts only requests whose `Host` header is `localhost` or `127.0.0.1`
  (a defence against DNS rebinding). Change this with `JOB_AGENT_ALLOWED_HOSTS`
  only if you understand the risk.
- CORS allows only the local Vite dev server (`http://localhost:5173` and
  `http://127.0.0.1:5173`). `POST /api/jobs/{id}/open-application`, which opens a
  window on your desktop, additionally rejects any other `Origin` (CORS does not
  stop a simple cross-site POST from being sent, so this is checked explicitly).
- `PUT /api/profile` and `/api/preferences` replace the whole file and keep the
  previous version as `config/*.json.bak`. Those backups contain personal data
  and are ignored by Git.

## Web dashboard

Pages: **Overview** (headline numbers, pipeline, recommendations, top and recent
jobs), **Jobs** (table or cards, search, status/recommendation/needs-review
filters, sorting, add/edit/delete), and **Job detail** (`/jobs/:id`: status,
description, Run match, Open Application, AI analysis, match history). Profile and Settings show a
"not built yet" placeholder. Filters and sort are kept in the URL, for example
`?status=APPLIED&rec=MATCH&review=1&sort=score&dir=desc`. The Jobs page loads the
full list once and filters it in the browser.

### Discovery in the dashboard

On the Jobs page, **Discover Jobs** opens a dialog:

1. Optionally enter one board token; leave it empty to use every configured board.
2. **Dry run is on by default** and clearly labelled ("nothing will be saved").
   Click **Run dry run** to preview. A progress state is shown while it runs, and
   the dialog cannot be closed or resubmitted until it finishes.
3. The results show every counter, the pre-filter reasons, jobs that would be
   added with any **location unconfirmed** flags, and errors and warnings. No job
   links appear for a dry run because nothing was saved.
4. To save jobs, untick the dry-run box. **Review and save…** then opens a
   separate confirmation step ("This will save jobs to your database"); nothing is
   sent until you press **Save discovered jobs**.
5. After a real run the results link to each saved job, and the jobs list refreshes
   by itself.

Discovered jobs carry a **Discovered** badge. The **Needs review** toggle shows
discovered jobs that are still in the Discovered status; shortlisting or
dismissing a job takes it out of that view. The count on the button is for the
whole list.

## Safety and privacy

- **Back up `data/jobs.db` before your first real discovery run.** Real runs (and
  any API request that touches the database) add the `source`, `external_id` and
  `posted_at` columns and a unique index if they are missing. The change only adds
  to the schema and leaves existing rows alone, but undoing it needs a manual
  table rebuild, so copy the file first.
- **Dry runs do not write to your database.** They read a throwaway snapshot of
  it, so a dry run never creates, upgrades or modifies `data/jobs.db`, while
  still detecting jobs you already have.
- **Do not commit `.env`, `config/profile.json`, `config/preferences.json`,
  `config/discovery.json`, `config/*.bak`, the browser profile
  (`data/browser-profile/`), or anything in `data/`.** They are listed in
  `.gitignore`; the `*.example.json` templates are safe to share. Before your first
  commit, run `git status` to confirm none of them is staged. The browser profile
  contains login cookies and tokens, so treat it like a password.
- The browser uses its own profile and never your regular Chrome or Edge profile.
  You log in yourself; the application never types credentials or fills anything in.
- Scoring sends your profile, preferences and the job description to the OpenAI
  API. Discovery sends nothing about you anywhere: it only requests public job
  data from Greenhouse. Profile, job data and the database are stored locally in
  plaintext.
- Discovery uses Greenhouse's public job-board API with an identifying
  User-Agent and paced requests. It does not log in, scrape pages, or submit
  applications.

## Tests

```powershell
python -m pytest -q            # 623 tests
cd frontend; npm run typecheck; npm run lint; npm run build
```

Python tests use temporary databases and configuration, a fake matcher, a fake
Greenhouse served over `httpx.MockTransport`, and a fake Playwright. `tests/conftest.py` disables `.env`
loading, redirects every `JOB_AGENT_*` path to a temp directory, removes OpenAI
settings, blocks real network requests, refuses to start a real browser or use the
real `data/browser-profile`, and makes any attempt to open the real
`data/jobs.db` or your private config files fail the test. The tests never need
Chromium to be installed. There is no frontend
test framework yet; the frontend is checked with the type checker, ESLint and the
build.

## Limitations

- **Greenhouse boards only.** Companies that use other applicant-tracking systems
  are not covered, and you must supply the board tokens.
- **Listings are not verified as open.** A posting can stay up after the role is
  filled or paused. Check each job on the employer's site before applying. There
  is no recency cutoff; `posted_at` records the original posting date.
- **Salary and location may be missing or ambiguous.** Many postings state no
  salary, and published ranges often cover every level. Locations are free text,
  so vague ones are kept and flagged rather than dropped.
- **Filters can produce false positives (and some misses).** Title matching is
  word-based and seniority is judged from the title alone, so a role needing many
  years of experience, or an unrelated "Support Engineer, Infrastructure", can get
  through. Review everything.
- **Discovery API calls are synchronous.** A run over many boards can take minutes,
  and the dashboard waits for it.
- Jobs dropped by the salary filter or that failed to fetch are not remembered, so
  their details are requested again on the next run. A discovered job you delete
  (rather than dismiss) can be discovered again. A URL you typed in without
  Greenhouse's `?gh_jid=` parameter will not be recognised as the same posting.
- URL matching catches common duplicates but not the same posting under different
  URLs. Status stores the current state, not a history.
- The dashboard has no profile or preferences editor, no pagination, and no
  automated frontend tests. The application date cannot be edited in the UI.
- AI scores and evidence can be incomplete or wrong; verify them. The database and
  configuration are unencrypted local files.
- **The browser only opens pages.** It does not automate anything else. Saved logins
  depend on the site using persistent (expiring) cookies, and some sites block
  automation-controlled browsers. Open Application targets the one browser the API
  process owns; it cannot attach to a browser you started yourself. The headed
  (visible) window was not launched during development; the same code path,
  including the dashboard's worker-thread model, was verified headless against a
  real Chromium with a temporary profile.

## Roadmap

Browser milestones 9.1 (persistent browser session) and 9.2 (Open Application) are
done. Recommended next step:
**assisted application filling with Playwright**,
starting with Greenhouse application forms. The browser would open a shortlisted
job, pre-fill fields from your approved profile answers, and stop for you to
review and submit yourself; it would never submit on its own. Smaller follow-ups:
tighter title matching, shortlist/dismiss buttons in the jobs list, running
discovery per board or in the background, and profile/preferences editors.
