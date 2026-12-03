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
- **Automated job discovery from Greenhouse boards, Lever sites and Ashby boards**: finds entry- to mid-level
  software jobs in the US that fit your preferences, skips duplicates, and saves
  them for you to review. Available from the CLI, the API, and the dashboard.
- **A visible browser with its own saved login profile**: you log in to a job site
  by hand and the session is kept for next time. Start it with `open-browser`, or
  click **Open Application** on a job in the dashboard to open that job's posting
  in it. See "Browser sessions" below.
- **Read-only application inspection**: **Inspect Application** reads the form on
  the job's application page (Greenhouse first) and lists its fields and
  questions in the dashboard: labels, types, required or optional, dropdown and
  choice options. It changes nothing on the page.
- **Multi-step applications**: the **Application steps** card follows an application one step at a time:
  it tracks the current step and the steps before it, moves to the next step only after you confirm (one
  verified Next / Continue button of the form), re-inspects every new page, and **stops at the final review
  page**, saying clearly that nothing was submitted. See "Multi-step applications" below.

**Not implemented:** automating the browser beyond opening and reading a page, entering approved answers,
attaching your resume and moving a multi-step form to its next step.
Nothing submits applications. The dashboard can enter answers you approved, attach your resume
to a form and move to the next step, but only when you explicitly confirm each step, and you always review and submit the
form yourself; the browser you open is entirely under your control. Also not built: resume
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
| Discovery | `src/discovery/` | `filters.py` (pure rules), `greenhouse.py` / `lever.py` / `ashby.py` (API clients), `service.py` (orchestration), `runner.py` (wiring shared by CLI and API), `models.py` |
| Browser | `src/browser/` | `session.py`: Playwright persistent-profile browser (profile path safety, one-session lock, launch/shutdown); `manager.py`: the API process's browser, on one worker thread; `inspection.py`: read-only form reading; `autofill.py` / `upload.py`: the only code that types, selects, checks or attaches a file; `workflow.py` + `navigation.py`: the multi-step state (pure) and the one click on a verified Next button. Nothing submits. |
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
| `JOB_AGENT_DOCUMENT_DIRS` | `resume` | The approved folder(s) a resume may be uploaded from (several separated like `PATH`: `;` on Windows). `master_resume` must point inside one |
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

`master_resume` is the path of your resume *file* (for example `"resume/Alex Rivera Resume.pdf"`),
relative to the project folder or absolute, and it must be inside the approved resume folder
(`resume/`, see `JOB_AGENT_DOCUMENT_DIRS`). It is only ever used by the explicit
[Upload resume](#upload-resume-explicit-file-upload) step: it is never sent to the AI. (The profile
API still returns this setting, as before; the upload endpoints never return it.)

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

#### Lever (optional)

Lever sites are listed beside the Greenhouse boards. Nothing is checked unless you list it, and the example file only
has a placeholder:

```json
{ "greenhouse": { "boards": ["figma"] }, "lever": { "sites": ["your-company-site-name"] } }
```

A site name is the last part of a company's Lever URL (`jobs.lever.co/<site>`; letters, digits, `.`, `_`, `-`).
An unknown or malformed name is reported (a 404 becomes "Site '...' was not found"; a malformed name in the config is
rejected when the file is read). Lever sites hosted on its EU instance (`api.eu.lever.co`) are not supported.

#### Ashby (optional)

Ashby job boards are listed the same way. Nothing is checked unless you list it, and the example file only has a
placeholder:

```json
{ "greenhouse": { "boards": ["figma"] }, "ashby": { "boards": ["your-company-board-name"] } }
```

A board name is the last part of a company's Ashby URL (`jobs.ashbyhq.com/<board>`; letters, digits, `.`, `_`, `-`).
A malformed name in the config is rejected when the file is read; an unknown board is reported ("Board '...' was not
found"). A config without an `ashby` block keeps working.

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
| `npm test` | Frontend tests (vitest + Testing Library; no network, no backend) |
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
- `--source greenhouse|lever|all`: where to look (default `greenhouse`, so nothing changes for existing use).
  `all` runs every source listed in `config/discovery.json`, one after another, on one database.
- `--source greenhouse|lever|ashby|all`: also `ashby`; with `--source ashby`, `--board <name>` checks one Ashby board and
  ignores `config/discovery.json` (`--site` stays Lever-only).
- `--site <name>`: with `--source lever`, check only that Lever site and ignore `config/discovery.json`.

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
browser. **The command itself automates nothing:** it does not detect or fill in
forms, upload files, answer questions, or submit anything, and it does not try to get
around CAPTCHAs or any other site restriction. (The dashboard's opt-in
[Fill approved answers](#fill-approved-answers-assisted-autofill), for text fields, standard
dropdowns and radio-button groups, is the only thing that ever writes into a page.) Submitting an application will always require your explicit
approval when that is built.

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

### Inspect Application (read-only)

**Inspect Application**, next to Open Application on the job's detail page, reads
the application form of that job's page and shows what it asks for. It is strictly
read-only: it does not fill in, upload, click, select, scroll, or submit anything,
and it never reads what has been typed into a field, so personal data you entered
in the browser is not captured. Nothing is saved; the result is shown in the
dashboard only. An example result:

```
Application form · Read-only inspection
Greenhouse · 18 fields, 9 required
  First Name        Required   Text
  Resume/CV         Required   File upload    Accepts: .pdf,.doc,.docx
  Why do you want to work here?   Required   Long text   Custom question
  Are you legally authorized to work in the US?   Required   Dropdown   Custom question
  Gender            Optional   Dropdown   Voluntary self-identification
```

- **Which page it reads.** The tab that Open Application opened for this job. If
  there is none (or you closed it, or the API was restarted) the page is opened in a
  new tab first. Any other tab, including one you opened yourself on the same
  address, is never read, and no other website's page is ever looked at.
- **What it reports for each field:** the question text, the type (text, email,
  phone, URL, number, date, long text, dropdown, single choice, checkboxes, file
  upload), whether it is required, the page's own `id` and `name`, help text,
  accepted file types, and the choices for native dropdowns, radio groups and
  checkbox groups. Fields are marked **standard** (name, email, resume...),
  **custom** (the employer's own question) or **voluntary self-identification**
  (equal-opportunity questions, flagged so a later step never treats them like
  ordinary answers).
- **Greenhouse.** Hosted boards (`boards.greenhouse.io`, `job-boards.greenhouse.io`)
  and Greenhouse forms embedded in a company page are recognised. Other sites are
  read generically from their `<form>` and say so. Support for another applicant
  tracking system is one more adapter in `src/browser/inspection.py`.
- **Dropdown choices that are not on the page.** Newer Greenhouse forms build the
  list only when a dropdown is opened. Inspection never opens anything, so these are
  shown as dropdowns whose choices were not read. Native `<select>`s, radio buttons
  and checkboxes list their choices.
- **Empty results are normal.** If the page has no form (you need to sign in, it
  needs an "Apply" click first, the form is still loading, or the posting is closed)
  the dashboard shows "No application form found" with a hint. It waits a few
  seconds for forms that render late. A password field is reported as a likely
  sign-in page rather than listed.
- **Failures.** A page that did not load or a tab showing a browser page returns a
  502 with the reason; setup problems use the same messages and statuses as Open
  Application.

### Answers for review (suggest, edit, approve)

After an inspection, the **Answers for review** card on the job's detail page proposes an
answer for each field of the application form from your profile and lets you approve or
reject each one. **Nothing is filled in, uploaded, clicked or submitted**: this step only
records your decisions. Only answers you approve become *eligible for autofill*, which is a
separate, explicit step ([Fill approved answers](#fill-approved-answers-assisted-autofill)).

How to use it: run **Inspect Application**, then click **Prepare answers from my profile**.
The suggestions are saved with the job, so they are still there when you reload the page (no
browser needed). Re-inspect and click **Refresh from this inspection** after the form changes.

- **Three kinds of answer, clearly labelled.**
  - *Direct profile match*: copied (or simply formatted) from `config/profile.json`, with the
    place it came from shown (for example `personal.email`, `employment.company`, or
    `approved_answers[0]`). Matched: full/first/last name, email, phone, location, LinkedIn,
    website, school, degree, field of study, graduation date/year, current/previous employer
    and job title, employment and education history, skills and technologies, and any question
    you already answered in `approved_answers`.
  - *AI-generated draft* (optional, see below): marked, never approved for you.
  - *Unmatched*: the answer is left **blank** with the reason (for example "Your profile has
    no website" or "Nothing in your profile answers this question").
- **Nothing is invented.** A value is proposed only when the profile states it. A name with
  more than two parts is not split into first/last name; "current employer" needs a job marked
  `current`; a profile value that is not one of a dropdown's choices is not guessed.
- **Questions that are never answered automatically.**
  - Voluntary self-identification (gender, race/ethnicity, veteran, disability, pronouns, date
    of birth, religion...) starts as **Excluded**. Not even a matching `approved_answers` entry
    is used. You can click *Include it to answer it myself*, then type and approve your own
    answer.
  - Legal and work-authorization questions (work authorization, visa/sponsorship, citizenship,
    clearance, background checks...) are filled only from a `approved_answers` entry for that
    **exact** question; otherwise they stay blank. They are never sent to the AI.
  - File uploads (resume, cover letter) and consent checkboxes have no answer in this step.
- **Approval is always your explicit click.** Preparing, refreshing, editing, saving and AI
  suggestions never approve anything. *Approve* approves the text shown; *Revoke approval* and
  *Undo rejection* return an answer to "Not approved". **Editing an approved answer revokes the
  approval**, so what was approved is always exactly what was shown. Approval needs a non-blank
  answer and, when the form lists choices, one of them.
- **Optional AI suggestions.** *Suggest with AI* (free-text employer questions only; needs
  `OPENAI_API_KEY`) drafts an answer using only your profile's career facts (education,
  employment, projects, skills, accomplishments, stories, approved answers) plus the job's
  company/title/description. Your contact details and master resume text are **not** sent. The
  AI must list the profile facts it used and must decline when the profile does not support an
  answer; a draft with no cited facts is discarded. The draft is stored as "AI-generated draft",
  unapproved: it can still be wrong, so read every claim before approving.
- **Where it is stored.** In `data/jobs.db`, in a new `application_answers` table that is added
  automatically (existing data is not touched) and deleted with its job. `config/profile.json`
  is only **read**; it is never written or rewritten by this feature. *Clear all* deletes a
  job's answers and approvals. Answers are personal data (your name, email...): the database is
  ignored by Git, so do not commit or share it.
- **Re-inspecting keeps your work.** Approved, rejected, edited and AI-drafted answers are kept;
  only untouched suggestions are refreshed from the profile. Fields that are no longer on the
  form are kept but marked "Not on the last inspected form" and are not eligible.
- **Other websites cannot change answers.** The same `Origin` check as the browser endpoints
  rejects requests from other websites with 403.

### Fill approved answers (assisted autofill)

The **Fill approved answers** card on the job's detail page enters the answers you approved into the
application form that is open in the job-agent browser window, shows what it filled, and **stops**.
It never submits the application, never uploads a file, never unticks anything, and clicks nothing
but the radio buttons and checkboxes you approved: you review the form in the browser window and submit it
yourself.

The workflow: **Open Application** -> **Inspect Application** -> **Prepare answers from my profile** ->
review and **Approve** answers -> **Fill Approved Answers** -> confirm in the dialog -> read the
result -> check the form in the browser window yourself.

- **Only approved answers, from one place.** The answers are exactly those the answer system
  reports as approved (`SQLiteStorage.list_approved_answers`, the same rule as the *Approved*
  badge). Suggestions, AI drafts, rejected, revoked, or edited-after-approval answers are never
  typed. Autofill never reads `config/profile.json`, never asks the AI for anything, and never
  changes an answer or an approval.
- **Supported fields.** Text, email, telephone, URL and long-text (textarea) fields; standard HTML
  `<select>` dropdowns (single choice); radio-button groups; and checkboxes (see below). File uploads, dates, numbers, passwords, hidden or disabled or read-only controls, multi-select
  lists, and custom dropdown widgets other than the explicit ARIA ones below are skipped, even if you approved an answer for them. Self-identification (EEO)
  questions are always skipped, and so are dropdown and radio questions that ask for consent,
  certification or acknowledgment (for example "I acknowledge the privacy policy"). A legal /
  work-authorization question is filled only because you approved that exact answer, and is flagged
  in the result.
- **Custom dropdowns (Step 12.2).** Only controls explicitly marked `role="combobox"` (an `<input>`, a button or any other
  element) or `role="listbox"` that the inspection found with an `id` and that allow a single choice are recognised
  (`FormField.custom`; shown as *Custom dropdown* in the dashboard). Anything else (a clickable `div` with no ARIA
  role, a control with no `id`, a multi-select, a combobox wrapper) stays unsupported and is left for you. Autofill
  opens a combobox with one plain click, waits for its popup listbox (the one it controls through `aria-controls` /
  `aria-owns`) with a bounded poll (about two seconds, never unbounded), and requires every option to have a unique `id` and an
  `aria-selected` state: that is how an existing selection is detected and how the result is verified. The approved
  answer must equal exactly one enabled option's text or `data-value` (or differ from only one in letter case); the option is
  found by its id, checked to be inside that listbox, clicked once (never by position, never forced), and the selection is
  read back (a closed combobox is reopened once to look and closed again). A searchable combobox whose box is empty is
  typed into with the exact approved text if the option is not listed, and the text is taken back if nothing matches.
  **An existing selection is never replaced or cleared** (reported, no replacement is offered), and legal, consent,
  certification and self-identification dropdowns (by label or option) are never opened. Anything ambiguous, missing,
  disabled, hidden, not identifiable, not confirmed or changed since the inspection stops with a reason ("Do this
  yourself"). Limitations: a widget that does not expose option ids and `aria-selected` (some libraries) is not
  supported; a searchable list that does not show the chosen option again when reopened cannot be verified (reported as
  not confirmed even if it worked); behaviour on real sites needs checking by you, since each library differs.
  The only click calls in the project are the multi-step Next button and this one verified dropdown / option click.
- **Checkboxes (Step 12.1).** A checkbox *group* is ticked only for the options your approved answer names exactly,
  separated by `;` (for example `Python; Go`; each must equal one option's label or value, case aside; the answer is
  already checked against the form's choices when you approve it). A *single* checkbox is ticked only when the approved
  answer is `Checked`. Nothing is guessed: an answer that does not map exactly and unambiguously to the live options
  (or that names a disabled or hidden option) skips the whole field with the reason, and a field with no approved
  answer is never ticked. **Nothing is ever unticked**: boxes that are already ticked are kept; a group that already
  has other boxes ticked than the approved answer is reported and left alone (replacement is not offered), and a
  group whose approved boxes are all ticked is shown as "Already selected". Legal, consent, certification,
  acknowledgment, terms / privacy, background-check, electronic-signature, accuracy and similar checkboxes, and all
  self-identification (EEO) checkboxes, are **never ticked even if you approved them** (shown as "Do this yourself"); one
  excluded option in an answer excludes the whole answer. Each box is re-checked in the live page immediately before
  it is ticked (still the same form, group, label, value, visible and enabled), ticked with one plain, unforced
  Playwright `check()` (the only one in the project), and read back; a tick the page does not keep, or a change to
  another box, stops the group and reports how far it got. A box the page changes again a moment later cannot be
  detected. Limitations: only standard visible `<input type="checkbox">`; a checkbox with no readable label is skipped;
  the exclusion wording list is deliberately broad and may skip a harmless box (tick it yourself).
- **Dropdowns and radio buttons: exact choices only.** Before choosing anything, autofill reads the
  live choices from the page and picks one only when your approved answer *equals* exactly one usable
  choice's value or visible label (whitespace as the page shows it). Failing an exact match, a
  difference in letter case only is accepted when it names exactly one choice. Nothing else is ever
  matched: not similar wording (`USA` is not `United States`), not a prefix, not a position ("first",
  "2"), not a meaning. If two choices could match, or none does, the field is skipped with the
  reason. Disabled choices, hidden choices and placeholder entries (an empty value, a hidden option,
  or a first option that is disabled or reads "Select…") are never used. The choices on the page
  must also still be exactly the ones that were inspected (a choice added, removed, renamed or
  re-valued skips the field), and a dropdown or radio group must still be in the same form. A radio
  group is found by its `name` and a single choice by its own `id` (or its `value`) and only when
  exactly one element matches; a lone radio button (which acts like a checkbox) is never checked. A
  dropdown is changed with Playwright's `select_option(value=...)` and a radio with one `check()`:
  neither is chosen by position, label lookup or force. Afterwards the live page is read back and
  the field is only reported filled if that choice, and only that choice, is selected.
- **It refuses to start (nothing is typed) when anything is off.** It acts only on the tab this app
  opened *and* inspected for this job (never a tab you opened yourself, and it never starts a browser
  or opens a page). It first re-reads the page with the same read-only reader as inspection and
  stops if: the page's address is no longer the inspected one (including its query string), the
  form's fields are not exactly the ones the answers were prepared for (a field added, removed or
  renamed: inspect again and *Refresh from this inspection*), or no form is found (for example a
  sign-in page or a verification challenge; it never interacts with those). The server answers
  `409` with the reason; a closed window or tab is a `409` too.
- **Fields are found by their own `id` (or `name`), never by position.** If more than one element
  has that id, or the field has neither, it is skipped as ambiguous. Just before it is touched, the
  live element's tag and type are re-checked, so a field that changed kind since inspection is
  skipped.
- **Your own typing and choices are protected.** A field that already contains text, a dropdown with a
  choice selected (anything but its placeholder: note that a dropdown with no placeholder always has
  its first choice selected by the browser, which counts), or a radio group with a button checked is
  left alone and reported as skipped ("Existing selection kept"). Whether a text field is empty is
  decided inside the page, so what you typed never leaves it; which dropdown or radio choice is
  selected is read in the server's memory only to make that decision and is never reported or
  stored. Each such field offers **Replace with approved answer**, which asks for its own
  confirmation ("Replace the existing selection?" for a dropdown or radio group) and then replaces
  only that field. A dropdown or group already set to the approved answer is left alone and offers no
  replacement. Nothing is ever cleared.
- **Partial failures.** Each field is filled independently and read back afterwards (inside the page,
  without returning the text). A stale or detached element is recorded as skipped and the rest
  continue, unless the page has navigated, in which case the remaining fields are not touched. A page
  that reformats what was typed (for example a phone number) is reported "filled, check it"; one that
  discards it is reported skipped.
- **The result never contains your answers**: per field only the label, its kind (`field_type`, shown
  as a "Dropdown" or "Radio buttons" badge), filled or skipped, and the reason; plus the counts, `manual_review_required: true` and `submitted: false`.
- **The button** is disabled (with the reason shown) when no answer is approved, when you have not
  inspected the application in this visit, or when that inspection is more than 30 minutes old. The
  server checks everything against the live page regardless. A confirmation dialog explains that the
  approved answers will be entered into the open application before anything happens.
- **Other websites cannot trigger it.** The same `Origin` check as the other browser endpoints
  rejects requests from other websites with `403`, and the request must say `"confirm": true`.

Careful: this enters your real details into a real website (still nothing is submitted).

### Upload resume (explicit file upload)

The **Upload resume** card on the job's detail page attaches the resume named by `master_resume` in
your profile to a **standard file input** of the application open in the job-agent browser window,
then **stops**. Attaching a file is not submitting the application: nothing is submitted, clicked
(other than handing the file to that input), or navigated, and you review and submit the form
yourself.

The workflow: **Open Application** -> **Inspect Application** -> **Prepare answers from my profile**
(this saves the form's file fields) -> **Upload resume…** on one field -> read the confirmation (it
names the file, its size and the field) -> **Upload resume**. Each upload is a separate request for one
field; approving an answer, inspecting, or running **Fill Approved Answers** never uploads anything.

- **Which file.** Only the profile's `master_resume`; nothing the browser page names, nothing from a
  request. The path is validated by `src/documents.py` before anything is read: it must be a plain
  path (no `..` part, no control characters, no network share, no alternate data stream, no
  drive-relative form), lie inside the approved folder (checked as written and after following links),
  contain no symbolic link or junction below that folder, be a regular file (not a folder), and
  exist.
- **File rules.** Extension `.pdf`, `.docx`, `.doc`, `.rtf` or `.txt` (case-insensitive); size from 1
  byte up to **10 MB**; and the first bytes must match the extension (a PDF must start like a PDF, a
  `.docx` must be a Word zip, a `.doc` an OLE file, an `.rtf` must start `{\rtf`, a `.txt` must be
  UTF-8 text with no NUL), so a renamed program or damaged file is refused (the MIME type is derived
  from the extension and checked this way). Each problem has its own clear message (missing, bad type,
  too large, empty, a folder, outside the folder, a link...), and no message, log line or response
  contains the absolute path or any file content. The file is read once; the bytes that were checked
  are the bytes uploaded, so the file cannot be swapped in between.
- **What the page sees.** Playwright is given the file's *name and bytes* (`set_input_files` with a
  `{name, mimeType, buffer}` payload), never a path, so the page learns only the file name.
- **Eligible fields.** A real `<input type="file">` that asks for a **resume** (its label, `id` or
  `name` says resume/CV/curriculum vitae and does not also say cover letter), whose `accept` list
  allows the resume's type, that is not a folder picker, not disabled, and not hidden (a standard
  input hidden behind a visible styled label *is* supported, because nothing needs clicking). Single
  and multiple-file inputs are both supported (exactly one file is given). Required and optional
  fields are both listed.
- **Skipped, with the reason shown.** Cover-letter fields and other documents (a portfolio,
  transcript...): "Only your resume can be uploaded". A field that accepts only other types (for
  example only `.docx`). A field that left the form since the last inspection. Custom upload widgets
  (a drop zone or "Upload" button without a standard file input) are not fields at all: they are not
  detected, listed or clicked.
- **Before it uploads (nothing is uploaded when any check fails).** It acts only on the tab this app
  opened and inspected for this job (never a tab you opened yourself; it never starts a browser or
  opens a page), the page's address must still be the inspected one, the inspection must be less than
  30 minutes old (the server enforces this), the form's fields must be exactly the ones the answers
  were prepared for, and the request must carry `confirm: true` plus the name, size and SHA-256 of the
  file you reviewed (a changed file is refused with `409`). The field is then re-read in the page: it
  must still be that field (label, type), a standard file input, with the same `accept` list and
  `multiple` setting, in the same form, enabled, and found by its own `id` or `name` with exactly one
  match. The server answers `409` when the page, form, tab or browser is not as expected.
- **Existing attachments are protected.** If the input already holds a file (only the *number* of
  files is read), it is kept and reported ("Existing attachment kept"); **Replace attachment…** asks
  for its own, separate confirmation and sends `replace_existing: true` for that field only. (A site
  that shows an earlier attachment outside the input, or that clears the input after reading it,
  cannot be detected: the replace dialog and the card say to check the form.)
- **Honest results.** After the upload the input is read back inside the page (name and size compared;
  nothing is returned). *Uploaded* means the page's input holds exactly that file. If the page cleared
  the input after reading it (some forms do), the result is *Sent, not confirmed* with an explanation,
  not "uploaded"; so is a page that moved on after the upload. Every result says the application has
  **not** been submitted (`submitted: false`).
- **Other websites cannot trigger it.** The same `Origin` check as the other browser endpoints, and
  all browser work stays on the one worker thread.

Known limitations: only the one `master_resume` (no cover letters, no choosing among several files, no
per-job resume); only standard file inputs (drag-and-drop widgets, "Attach" buttons that open a file
dialog and sites that build the input only on click are not supported); a page that submits or
navigates by itself when a file is chosen cannot be stopped (the result then says the page moved on);
the type check looks at the first bytes only, not at whether a document is complete.

Known limitations: file uploads, dates, numbers, multi-selects and custom dropdown widgets
other than the explicit ARIA comboboxes and listboxes described above are not filled; dropdown and radio
answers must equal a choice exactly (case aside), so a profile answer worded differently from the
form's choices is skipped for you to pick by hand; a radio button hidden behind a custom-styled label
(the real `<input>` is `display: none`) is skipped rather than forced; a page that rebuilds a dropdown's
choices after another answer (dependent dropdowns such as country then state) may make later fields
report "changed", in which case inspect again and refresh the answers.

### Multi-step applications (step workflow)

The **Application steps** card on the job's detail page follows an application that has several steps
(pages or sections of one form) **one step at a time**. It adds exactly one new thing the app can do to a
page: after you confirm, it clicks **one verified Next / Continue button** and then reads the new page.
Everything else on each step is the existing, separately confirmed workflow: **Inspect** -> **Prepare
answers** -> approve -> **Fill Approved Answers** -> **Upload resume…**. It **never submits**: there is no
submit endpoint or button, the app never clicks Submit / Apply / Finish / Complete, never presses a key,
never calls `form.submit()` / `requestSubmit()`, and **stops at the final review page**.

- **Workflow state (in memory only).** The server keeps one `ApplicationWorkflow` (`src/browser/workflow.py`)
  per job application (its address, which is unique per job) for the **one tab this app opened**. It is
  held by the browser worker thread, lost when the server stops, and needs no database change. It records
  the current page address, the current step, the steps visited (with what was filled and uploaded on each),
  whether the current step has a fresh inspection, whether the page looks like a final review, and
  whether the workflow is blocked.
- **Step identity.** A step is the *form on the page*, identified by a fingerprint of its fields' keys
  (name/id + label) and types, whatever their order: **not** the page title or the address (a single-page
  app keeps its address between steps). The same form reached by another address keeps its identity.
  A step whose fields changed a little at the same address (a follow-up question appeared) is still that step;
  a form that was replaced, or a changed address, starts a new step record and nothing that was filled before
  is assumed to still be there. Going back to a visited step forgets what was filled on it (the site may
  have reset it).
- **Invalidation (nothing is trusted, nothing is filled, uploaded or clicked until you inspect again).** The
  tab was closed or replaced by another one (a different tab is a different workflow, started from scratch),
  the browser was closed, the page moved on without this app doing it, the inspection is more than 30 minutes
  old, or the app is in the middle of moving on. Inspecting again is the only way back.
- **Hazards stop everything** (nothing is read as an application, filled or clicked, and the card says why):
  a visible **CAPTCHA / bot challenge** (a challenge *page*, or a widget on the step, which only blocks
  moving on; an invisible badge is not one), a **sign-in page** (a password field), the tab ending up on **another
  website** (after a click or by itself; the other site is not read), a **pop-up tab** opened by the click (not followed or
  read), a page with no form, a step that **did not change after Next** (reported, and a second try is a
  loop), **arriving back at a step already visited**, and more than 25 steps. The app never solves, clicks or
  looks inside a CAPTCHA.
- **Moving on needs all of this.** The current page must have been inspected and still be showing; **you
  confirm** in a dialog naming the step; the step must have been dealt with: approved answers filled and the
  resume uploaded where there is a resume field, **or you explicitly choose to skip** what is left (a checkbox in the dialog; the step is then marked
  *skipped*, not *completed*). The server refuses (409, nothing clicked) when any of this is missing, when the
  confirmed step is not the step the tab is on, or when the page is a final review page, a CAPTCHA, a sign-in or
  another website.
- **The next-step control is verified, never guessed.** Before clicking, the app re-reads the page and finds
  buttons only in the application's own form (the same scope the inspection reads). A control counts only if it
  is a standard `<button>` or `<input type="button|submit">`, visible and enabled, in a form that holds the
  application's fields, with no `formaction` / `formtarget`, not opening a menu, whose **visible text and accessible
  name agree and are exactly one of** Next, Next step, Next page, Continue, Save and continue, Save and next,
  Continue to next step, Go to next step, Proceed (case and punctuation aside), and whose text, `id` and `name`
  contain nothing submit-like (submit, apply, finish, complete, confirm, send, done...). A submit-type button
  qualifies only on a page that shows it is a multi-step form (a progress bar, stepper or
  `aria-current="step"`). There must be **exactly one** such control and **no submit-style button** beside
  it; two Next buttons, Next beside Submit, a disabled Next, a link, or none at all stop the app and ask you to
  advance in the browser yourself. The control is read once more right before the click and the click is
  refused unless it is exactly that control (the one click in the project, `src/browser/navigation.py`).
- **After every move the new page is inspected** (the previous inspection is dropped first, so nothing can be
  filled between the click and the new reading), and the result is returned so you can prepare the new step's
  answers. Fill and upload also re-read the live form on every call and refuse a form that is not the inspected
  step.
- **Final review detection is conservative and uses several signals**: a heading that calls the page a review,
  summary or confirmation ("Review your application", "Review and submit", "Ready to submit"...), a review/summary
  container that lists label/value rows, three or more such rows, a final submit-style button in the form
  (never clicked, only counted), and a page with nothing left to fill. A submit button plus any review signal,
  or two review signals, is a *likely* final review; a single review signal is a *possible* one. Either way the
  workflow becomes **awaiting review**: navigation stops, the card shows **Ready for your review** with the
  current address, how many steps were completed, skipped or need attention, and **NOT submitted**. A normal
  single-page form with just a Submit button is *not* called a final review (it is a form to fill).
- **Across steps.** Each step is separate. An approval belongs to one field (the same name and label) and is
  used only when that field is on the inspected step, so a similar-looking question on the next step is a
  new pending question; legal / work-authorization answers still come only from an exact approved question;
  self-identification (EEO) questions stay excluded; consent, certification and acknowledgment questions and
  checkboxes are never answered or ticked. **The resume is never uploaded a second time in one application
  unless you explicitly confirm** (**Upload again…**, which sends `replace_existing`), and a field that
  already holds a file is still left alone.
- **What the card shows**: the headline state (*Not started*, *Step N in progress*, *Inspect again*, *Final review
  reached*, *Manual intervention required*), whether the current step is inspected, answers filled and resume
  status for the current step, every step so far as *Step completed*, *Step skipped* or *Current step*
  (with *Needs attention* and why), **Inspect / Reinspect current step**, **Go to next step…** (with its
  confirmation dialog), and always the line **Application submitted: No**. "Submitted" is not a state the card can show.

Known limitations: only standard `<button>` / `<input>` controls with the exact wording above are used
(links, `div` buttons, other languages, "Review" or "Save" buttons and sites that build their buttons late are
not), so many real forms will ask you to advance yourself; "Back" is never clicked; the CAPTCHA and sign-in
checks recognise common widgets only; a review page is recognised from wording and structure, so an unusual one may
not be (and an unrelated "Review" heading can make a normal step look possibly final: you then advance
yourself); the workflow lives in memory, so restarting the server forgets it (inspect again); only one tab per
application is followed, and a step that submits the form to the server when Next is pressed (a classic
multi-page form) is treated like any other step; the app cannot tell a "Next" that really sends the application.

### Readiness check (read-only validation)

**Run validation** (the *Readiness check* card on the Job Detail page, `POST /api/jobs/{id}/validate-application`)
reads the open application tab again and compares what the page holds now with your approved answers, the resume
and the step workflow. It never assumes an earlier fill or upload worked: a field is *verified* only when the live
page shows it. Use it after filling, and again after you fix something in the browser window.

It is strictly **read-only**: it never fills, edits, selects, ticks, uploads, removes, clicks, navigates, advances
or submits, does not call `form.submit()`, `requestSubmit()` or `reportValidity()`, dispatches no event, and does not
change an answer or its approval. Native validity is read from the passive `validity` flags (no validation bubble
appears). Values are compared inside the page and only a status word comes back, so the report holds field labels
and short explanations, never an answer, a file name, a path or file contents.

| Status | Meaning |
|---|---|
| `verified` | The page shows the approved answer, or your resume (name and size match) in the resume field |
| `missing` | A required field is empty, still on a dropdown's placeholder, or has no radio choice / file |
| `mismatch` | The value differs from the approved answer (also an optional field left empty that has an approved answer) |
| `skipped` | An optional field deliberately left empty (no approved answer, or you rejected it) |
| `unsupported` | Cannot be read: custom dropdowns, checkbox groups, hidden or disabled controls |
| `needs_review` | Populated, but correctness cannot be established (no approved answer, only formatting differs, a page that cleared the file input, a cover-letter file) |
| `invalid` | The browser reports it invalid (`validity`, `aria-invalid`), a disabled choice is selected, or two radio choices are |

Overall: `ready_for_review` ("Ready for your review", never "ready to submit") when nothing is missing, different
or invalid, the page shows no error messages inside its form and no *required* field is unsupported;
`needs_attention` otherwise; `cannot_validate` (with `reinspection_required`) when the tab is gone or not the
app's, the page moved, the form changed since it was inspected, the inspection is older than 30 minutes, or a
CAPTCHA / sign-in page is showing. There is no completion percentage.

Limitations: only the step on screen is checked (earlier steps are not re-checked); a resume is matched by file
name and size, not content; custom widgets (React-style dropdowns, checkbox groups) are `unsupported`, and a
*required* one keeps the result at `needs_attention` because the app cannot tell whether it is filled; a populated
field with no approved answer is `needs_review` (the app cannot know it is right); page error messages are counted
from alerts and common `error` wrappers inside forms, so an unusual page may show errors it does not count; the
last result is cleared whenever the page is inspected again. Always read the whole application yourself and submit
it yourself.

### Final review (before you submit)

The **Final review** card on the Job Detail page (`#final-review`) gathers everything this app knows about an
application in one place, so you can see at a glance where it stands before you personally look at the employer's
page. It adds **no backend, endpoint or database change**: it only combines the latest Readiness check (Step 10.1),
the step workflow and the resume's file name.

It shows the company, job title, application URL, current step, the time of the last validation and the overall
status; counts for verified / missing / mismatch / invalid / unsupported / skipped / needs-review fields (never a
percentage); a list of the fields only you can confirm (unreadable or unverifiable ones, required first); every
field grouped (personal, contact, education, employment, application questions, documents, other) with a status, a
short explanation and whether you need to act, problems first, with sections that need nothing collapsed; the
documents (whether the resume appears attached, your profile resume's file name, uncertain and unsupported uploads);
the steps completed, the current step, whether a final review page was detected and whether more steps may follow;
and a six-item manual checklist. **Open application for final review** reuses the existing Open Application action;
it opens nothing by itself and clicks nothing.

"Ready for your review" is shown only for a **current** check whose result is `ready_for_review` (and never when a
required field could not be read). The check is shown as *Not validated yet* until you run it, and as *out of date*
(with nothing shown as verified) when it is more than 30 minutes old, the page was inspected again after it, the
application moved to another step, the page needs inspecting, or the check could not run; inspecting the page also
clears it. Run it again after you fix things. Nothing is inferred from an earlier autofill or upload.

The checklist is **your own confirmation**: it starts empty every time, is never ticked by the app, is not verified
by it, is not saved anywhere (reloading the page clears it) and changes no status. A detected final review page is
not a submission, a document attached in the browser is not a submitted document, and the card always says
"Application submitted: No". There is no submit button or endpoint: you submit on the employer's website.

Limitations: the grouping is a best-effort guess from field types and labels; only the step on screen is checked;
the resume name shown is your profile's file (the check compares name and size, not content); and a required
dropdown or checkbox this app cannot read keeps the review at *Needs attention* until you have checked it yourself.

### Mark as Applied (your own confirmation)

After you submit an application yourself on the employer's website, the **Record your submission** card on the Job
Detail page (**Mark as Applied**) records it: the job's status becomes `APPLIED` and `application_date` becomes
today's date (the existing `YYYY-MM-DD` field, no new column or migration; the company, title and URL stay on the job
record). A dialog asks you to tick *"I confirm that I personally submitted this application on the employer's
website."* before the button works, and choosing "Applied" in the status picker asks the same question.

Nothing else counts as proof: a final review page, the readiness check, a filled form, an uploaded resume, leaving the
page or a success-looking page never mark a job as applied, and the request (`POST /api/jobs/{id}/mark-applied`, body
`{confirm: true}`) only writes the job record: it never uses the browser and there is no submit endpoint. A job that
is already `APPLIED`, `OA`, `INTERVIEW` or `OFFER`, or has an application date, is refused with `409` ("already marked as
applied on ...") and keeps its date; the check and the write are one SQL statement, so two requests cannot both record
it. The card then shows *Applied* and the date and the action is disabled. The Jobs page shows the status with its
existing badge and status filter. Correcting a date is still the existing `PUT /api/jobs/{id}/status` (or the CLI).
Limitations: the date is a calendar date, not a time; the app cannot see whether the employer received the application.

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
| `POST /api/jobs/{id}/inspect-application` | Read the application form's fields and questions (no body; read-only, saves nothing) |
| `GET /api/jobs/{id}/upload-plan` | The resume that would be uploaded (name, size, type, SHA-256: never a path or an error with one) and the inspected form's file fields with whether each is eligible and why not. Reads the resume file; opens nothing in the browser |
| `POST /api/jobs/{id}/upload-resume` | Body `{confirm: true, field_key, file_name, file_size, file_sha256, replace_existing?}`: attach the profile's resume to that ONE file field of the inspected application tab, then stop. `409` if the page, form, tab or inspection (30 min) is not as expected or the file changed; `413` too large; `422` for an invalid resume or an ineligible field. Never submits; the result has no path or content |
| `POST /api/jobs/{id}/autofill-application` | Body `{confirm: true, only_keys?, overwrite_keys?}`: enter the job's approved answers into the inspected application tab (text fields, standard dropdowns and radio groups), then stop. Never submits; the result has no answers |
| `GET /api/jobs/{id}/application-workflow` | Where the multi-step application is: the current step, earlier steps (completed / skipped / needing attention), whether it looks like the final review page, the verified next-step control, what is still waiting, and `submitted: false`. Reads server memory only: starts no browser, clicks nothing |
| `POST /api/jobs/{id}/application-workflow/advance` | Body `{confirm: true, step_fingerprint, skip_unprocessed?}`: click the ONE verified Next/Continue button of the inspected tab, then inspect the new page. `409` (nothing clicked) when the step is not the confirmed one, was not dealt with (or skipped), is a final review page, a CAPTCHA, a sign-in or another website, or the next step is missing or ambiguous. Never submits; there is no submit endpoint |
| `POST /api/jobs/{id}/validate-application` | No body: read the open application tab and report, per field, `verified` / `missing` / `mismatch` / `skipped` / `unsupported` / `needs_review` / `invalid`, plus an overall `ready_for_review` / `needs_attention` / `cannot_validate` (with `reinspection_required`). Strictly read-only: fills, selects, uploads, clicks, navigates and submits nothing. A stale, closed or changed page is a `cannot_validate` report (200), not an error. Labels and explanations only: no answers, file names or paths |
| `POST /api/jobs/{id}/mark-applied` | Body `{confirm: true}`: record that you personally submitted the application (status `APPLIED`, today's date). Writes the job record only; never uses the browser. `409` if the job is already applied (or further), keeping its date; `422` without `confirm: true` |
| `GET /api/jobs/{id}/application-answers` | Saved answers and approval state for the job (database only, no browser) |
| `POST /api/jobs/{id}/application-answers/prepare` | Body `{inspection}`: match the inspected fields to the profile and save the proposals (approves nothing) |
| `PATCH /api/jobs/{id}/application-answers/{answer_id}` | Body `{answer?, status?}`: edit, approve, reject, revoke, include/exclude. The only way an answer becomes approved |
| `POST /api/jobs/{id}/application-answers/{answer_id}/generate` | Optional AI draft for a free-text question (stored unapproved; needs `OPENAI_API_KEY`) |
| `DELETE /api/jobs/{id}/application-answers` | Clear the job's answers and approvals |
| `GET, PUT /api/profile`, `GET, PUT /api/preferences` | Read and replace configuration |
| `POST /api/discovery/run` | Run job discovery |

Errors are JSON `{"detail": "..."}`: 404 not found, 409 conflict (duplicate URL,
a discovery run already in progress, the browser profile in use, or a change that is
not allowed for an answer such as approving an excluded question), 422 invalid
input or configuration (including a job URL that cannot be opened), 403 a request
from another website to use the browser, 502 AI provider failure or an application
page that did not load, 503 missing
`OPENAI_API_KEY` or Playwright/Chromium not installed, and 500 for anything
unexpected (details go to the server log, not the response; a browser launch
failure returns its short summary).

### Lever discovery

Lever jobs come from Lever's public **Postings API** (`GET https://api.lever.co/v0/postings/<site>?mode=json`, read-only,
no login), paged with `limit` / `skip` (stops at a short page or one with nothing new; 50 pages at most). One request
returns every posting with its description, so there is no per-job request. Run it with
`python -m src.main discover --source lever --dry-run` (the dashboard dialog and `POST /api/discovery/run` take
`"source": "lever"` and an optional `"site"`; `--source all` / `"source": "all"` runs Greenhouse and Lever together).
A dry run is still the default for the API and the dashboard; the CLI saves unless you pass `--dry-run`.

Mapping (nothing is invented): title from `text`; the **company is the site name** (Lever does not give one); location from
`categories.location` plus `allLocations`; `workplaceType` (remote / hybrid / onsite) and `categories.commitment` are
recorded in the notes only and never decide the location (a bare "Remote" stays reviewable, not assumed US); salary only
from an explicit **annual** `salaryRange` (hourly or monthly ranges are ignored) or an explicit range in the text,
otherwise unknown; the job address is the posting's `hostedUrl`; the stable id is Lever's posting id; `createdAt` becomes
the posted date. The existing filters apply unchanged (a missing salary never drops a job). Jobs are saved with source
`lever`, and the dashboard shows the source on each discovered job and in the run result (with a per-source table when
several sources ran).

Deduplication: by `(source, posting id)` and by normalized address across all jobs, so repeat runs add nothing and a
posting that is also on Greenhouse (same address) or was added by hand is saved once; different companies are never
merged. Discovery only ever adds new jobs: an existing job (status, notes, date, edits) is never rewritten, so there is no
"updated" count. Limitations: no company name, no application-form (`applyUrl`) handling, no EU-hosted sites.

### Ashby discovery

Ashby jobs come from Ashby's public **job-posting API** (`GET https://api.ashbyhq.com/posting-api/job-board/<board>?includeCompensation=true`,
read-only, no login; [documentation](https://developers.ashbyhq.com/docs/public-job-posting-api)). The documented API has
no pagination and returns every posting with its description in one document, so a board costs one request and no per-job
request. Run it with `python -m src.main discover --source ashby --dry-run` (the dashboard dialog and `POST /api/discovery/run`
take `"source": "ashby"` and an optional `"board"`; `--source all` / `"source": "all"` runs every configured source). Dry run
stays the default for the API and dashboard; the CLI saves unless you pass `--dry-run`.

Where Ashby's documentation is silent nothing is guessed: it documents **no per-job `id`**, so the stable id is an `id` field
if a response carries one, else `<board>/<last segment of the posting's own jobUrl>` (a slug is only unique within its
board; a posting with neither is skipped as malformed). Postings with `isListed: false` (reachable only by direct link) are
not treated as published. The company is the board name (Ashby does not give one); location is `location` plus
`secondaryLocations` (a structured address only if `location` is missing); `workplaceType` and `employmentType` go in the
notes only, and `isRemote` is never used (a bare "Remote" stays reviewable, not assumed US); the salary is an explicit
**annual `Salary` component with a currency** in the posting's own `compensation` (equity, bonus, hourly and unstated
intervals are ignored; the documentation also shows `compensation` at the top level of the response, which is not
attributed to any posting), or, if there is no `compensation` block at all, an explicit range in the description text,
otherwise unknown. The job address is `jobUrl`; `publishedAt` becomes the posted date. The existing filters, cross-source
deduplication (by normalized address) and "never rewrite an existing job" rules apply unchanged.

### Discovery reliability and source health

**Failure isolation.** With `--source all` (or `"source": "all"`) each source is isolated: a source that fails, even in a way
nobody planned for, is reported as `failed` (a short sanitized message and the exception's type, never a trace, a local path
or a secret; the detail goes to the server log) and the other sources still run and are saved. Boards are isolated too: a
board that fails does not stop the next one. A single-source run that cannot run returns a clear error (CLI: exit 1; API: a
200 whose `status` is `failed`, or a generic 500 for a bug).

**Run reporting** (`POST /api/discovery/run`, all additions are compatible): `status` (`success`, `partial_success`, `failed`
or `skipped`), `started_at` / `finished_at` (UTC), `dry_run`, `per_source` (status, `configured`, `retrieved` = `valid` +
`malformed`, filtered out, duplicates, added, errors, error summary, times; a source with nothing configured is `skipped`)
and `per_board`. A board that answered with zero postings is a **success** with 0 retrieved, never a failure; a board that
could not be read is `failed`; a board where some jobs could not be read is `partial_success`; malformed entries are counted
and dropped without failing the run. Error and warning messages are sanitized before they are returned.

**Source health** (`GET /api/discovery/health`, shown in the discovery dialog; fetches nothing from the providers): for each
of Greenhouse, Lever and Ashby, whether it is configured, and (from the last **real** run) the last attempt, the last
*successful* run, its status, how many postings it retrieved and the most recent error, per source and per configured board.
It is stored in one small table, `discovery_source_health` (`CREATE TABLE IF NOT EXISTS`, added on start: nothing existing
is changed; it holds counts, statuses, times and a short sanitized message, never job text, credentials or configuration).
`last_success_at` only moves on a fully successful run and survives later failures. **A dry run records nothing** (it works on
a throwaway copy of the database, so the real file stays byte-identical); its result appears only in that response and in the
dialog.

**Stale and closed postings.** None of the three providers says when a posting closes: Greenhouse lists only published jobs
(with `first_published` / `updated_at`), Lever has only `createdAt`, and Ashby has `publishedAt` and `isListed` (unlisted is not
closed). A posting that is no longer listed may be closed, paused, unpublished or simply missing from a failed or partial
response, so **discovery never infers closure**: it never deletes, closes, withdraws or rewrites a saved job, whatever a run
returns (a test covers an absent posting, an empty answer, a failing board and a malformed answer), and manually added jobs are
untouched. Every discovered job keeps the note that it is not verified as currently open.

CLI: `discover` prints a **By source** table (status, found, bad, filtered, duplicates, added; sources with nothing configured
are shown as *not configured*) and any board that did not complete, still shows the successful sources' results, and **exits 1
when a requested source failed** (a partial success exits 0). Saving is still the default and `--dry-run` still changes nothing.

### Built In Boston (manual import)

Built In has no public job-postings API and restricts automated access, so it is **not** a discovery source: nothing fetches,
crawls, parses or opens its pages (no scraping, no internal endpoints, no browser automation). Instead, the discovery dialog
has an **Import a job from Built In Boston** section: open [Built In Boston](https://builtin.com/jobs/boston) in your own
browser, copy a job's address, paste it, **Check address**, enter the details you want (only company and title are
required; location, workplace type, employment type, salary range, description and notes may stay blank), review, and
**Import job**. The job is saved with the existing job model with source `builtin` (shown as *Imported · Built In*, not as a
discovery result), the original address preserved, status `Discovered`, and the save time as the date discovered. Workplace
and employment type go into the notes; a missing description is stored as a short "no description was entered" line, since
a saved job needs one.

The address must be `https://builtin.com/job/...` (or `www.builtin.com`): other schemes, hosts, ports, embedded credentials
and pages such as the `/jobs/boston` listing are rejected, and the address is never requested or followed. A job whose
normalized address is already saved (by any source) is shown, never overwritten: its status, notes and edits are untouched.
API: `POST /api/import/builtin/check` (validate and look for a duplicate; writes nothing) and `POST /api/import/builtin`
(save; 409 for a duplicate). Built In does not appear in source health, because no run exists. There is no CLI import.
Limitation: the `/job/` path rule reflects Built In's current posting addresses and may need adjusting if they change.

### Discovery endpoint

`POST /api/discovery/run` accepts an optional JSON body:

```json
{ "dry_run": true, "board": null }
```

- `dry_run` **defaults to `true`**: with an empty body, or just `{}`, nothing is
  saved. A saving run needs an explicit `"dry_run": false` in a JSON body.
- `board` (optional): check only this Greenhouse board; omit it to use the boards
  in `config/discovery.json`.
- `source` (optional): `"greenhouse"` (default), `"lever"`, `"ashby"` or `"all"`; `site` (optional, Lever only) checks one site; `board` also selects one Ashby board with `"ashby"`.
  The response adds `sources`, `per_source` counts and a `source` on each added job.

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
  `http://127.0.0.1:5173`). `POST /api/jobs/{id}/open-application` and
  `.../inspect-application`, which open a window on your desktop and read its page,
  additionally reject any other `Origin` (CORS does not stop a simple cross-site
  POST from being sent, so this is checked explicitly).
- `PUT /api/profile` and `/api/preferences` replace the whole file and keep the
  previous version as `config/*.json.bak`. Those backups contain personal data
  and are ignored by Git.

## Web dashboard

Pages: **Overview** (headline numbers, pipeline, recommendations, top and recent
jobs), **Jobs** (table or cards, search, status/recommendation/needs-review
filters, sorting, add/edit/delete), and **Job detail** (`/jobs/:id`: status,
description, Run match, Open Application, Inspect Application, AI analysis, match history). Profile and Settings show a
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
  You log in yourself; the application never types credentials. Fields are only filled, a
  resume only attached and a multi-step form only moved to its next step when you confirm it in the
  dashboard, and nothing is ever submitted. The app never solves or bypasses a CAPTCHA, never ticks a
  consent or certification box, and never leaves the application's website on its own.
- **Your resume** is read only from the approved `resume/` folder (`JOB_AGENT_DOCUMENT_DIRS`), which is
  ignored by Git, only when you ask to upload it, and is never sent to the AI. The browser page learns
  only its file name, and no endpoint or log shows its location. Keep `master_resume` pointing inside
  that folder.
- Scoring sends your profile, preferences and the job description to the OpenAI
  API. Discovery sends nothing about you anywhere: it only requests public job
  data from Greenhouse. Profile, job data and the database are stored locally in
  plaintext.
- Discovery uses Greenhouse's public job-board API with an identifying
  User-Agent and paced requests. It does not log in, scrape pages, or submit
  applications.

## Tests

```powershell
python -m pytest -q            # 1969 tests (the real-Chromium ones skip if Chromium is missing)
cd frontend; npm run typecheck; npm run lint; npm run build; npm test   # npm test: 153 tests (vitest)
```

Python tests use temporary databases and configuration, a fake matcher, a fake
Greenhouse served over `httpx.MockTransport`, and a fake Playwright. `tests/conftest.py` disables `.env`
loading, redirects every `JOB_AGENT_*` path to a temp directory, removes OpenAI
settings, blocks real network requests, refuses to start a real browser or use the
real `data/browser-profile`, and makes any attempt to open the real
`data/jobs.db`, your private config files or the real `resume/` folder fail the test. The main test
suite never needs Chromium to be installed. The autofill, upload and multi-step milestones also have
tests (`tests/test_autofill_real_browser.py`, `tests/test_upload_real_browser.py`,
`tests/test_workflow_real_browser.py`, `tests/test_validation_real_browser.py`) that drive a real
headless Chromium on local test pages, with a throwaway profile and temporary files, and are skipped
when Chromium is not available. The frontend is checked with the type checker, ESLint, the build and
vitest tests.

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
- **Inspection reads what is in the page's DOM, and nothing more.** Dropdowns that
  build their choices on opening (newer Greenhouse forms) show no choices; a
  company page that only links to the form ("Apply now") shows no fields until that
  page is opened; sites that serve bot-challenge pages show nothing. Forms inside
  frames from hosts other than Greenhouse are not read. Inspection itself reads only the step that
  is showing (the **Application steps** card moves between steps; see "Multi-step applications"), does not report conditional fields that are
  not displayed, and does not capture section headings. It checks only what is
  visible, so a field hidden until you pick another answer appears after you do and
  you inspect again. The checked Greenhouse markup came from fixtures modelled on
  the real pages and a one-time headless look at four public postings; employers'
  custom widgets may need adapter tweaks.
- **The browser only opens and reads pages, fills approved answers, attaches your resume and presses a
  verified Next button.** It does not automate anything else. Saved logins
  depend on the site using persistent (expiring) cookies, and some sites block
  automation-controlled browsers. Open Application targets the one browser the API
  process owns; it cannot attach to a browser you started yourself. The headed
  (visible) window was not launched during development; the same code path,
  including the dashboard's worker-thread model, was verified headless against a
  real Chromium with a temporary profile.

## Roadmap

Browser milestones 9.1 (persistent browser session), 9.2 (Open Application) and
9.3 (read-only inspection) are done. Recommended next step: **a review-and-approve
layer for application answers**: match inspected fields to your approved profile
answers, show a proposed answer for each field, and require your approval per field
before anything is entered. Assisted filling (which would stop for you to review and
submit yourself, and never submit on its own) comes only after that. Smaller follow-ups:
tighter title matching, shortlist/dismiss buttons in the jobs list, running
discovery per board or in the background, and profile/preferences editors.
