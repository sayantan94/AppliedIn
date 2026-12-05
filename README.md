# AppliedIn

**An agentic workflow that finds matching roles, tailors your resume, and automates job applications—with you in control.**

[![Python 3.12](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![Google ADK](https://img.shields.io/badge/Agents-Google_ADK-4285F4)](https://google.github.io/adk-docs/)
[![Local first](https://img.shields.io/badge/Runtime-local--first-139C6D)](#privacy-and-data)
[![MIT License](https://img.shields.io/badge/License-MIT-black.svg)](LICENSE)

[Release notes](CHANGELOG.md)

AppliedIn turns a job search into a reviewable pipeline:

**discover → score → tailor resume → review → approve → apply**

This is not one large prompt or a form-filling script. It is a deep agentic graph
of specialized agents:

1. a **discovery agent** finds and normalizes job postings;
2. a **scorer agent** returns a structured match score;
3. a **tailor agent** edits the resume for that specific role;
4. a **critic agent** reviews the edit and loops it back when needed;
5. deterministic tools validate truthfulness and compile the resume PDF;
6. a **human gate** waits for approval or a missing answer;
7. a **browser agent** fills the employer form and verifies confirmation.

The graph combines multi-agent orchestration, review-and-critique loops, tool
use, durable state, and human-in-the-loop control. The default mode stops before
every submission.

![AppliedIn pipeline dashboard showing jobs moving from found to tailored and applied](docs/screenshots/readme-pipeline-light-v2.png)

![AppliedIn pipeline dashboard showing jobs moving from found to tailored and applied](docs/screenshots/readme-pipeline-light-v3.png)

> Start with one job URL. You can see a tailored resume before configuring
> discovery or browser automation.

> ⚠️ **Important:** the complete workflow needs an OpenAI API key for discovery,
> scoring, and resume tailoring, plus an active direct Claude
> subscription (Pro, Max, Team, or Enterprise) for the Chrome agent that fills
> and submits applications.

## Agentic workflow at a glance

![Agentic workflow for discovering jobs, scoring matches, tailoring resumes, human approval, and browser application](docs/screenshots/agentic-resume-workflow-light-v3.png)

## Why AppliedIn

Most application tools optimize for volume. AppliedIn optimizes for control and
traceability:

- **One resume per role.** It rewords and reorders existing experience toward
  the job description without inventing experience.
- **A visible agent workflow.** Scores, model actions, gates, failures, resume
  diffs, and submission confirmations appear in the dashboard.
- **Human approval by default.** A tailored application waits for you to press
  **Apply**.
- **Answers are reused.** Approved answers are stored locally and reused when a
  future form asks the same question.
- **Durable execution.** Redis-backed queues and tracked states let the workflow
  continue across long-running model and browser steps.
- **Browser handoff.** Login walls, CAPTCHAs, and uncertain submissions stop for
  a person instead of being guessed around.

## Start in about five minutes

The quickest path creates one tailored resume. Automatic form submission is
optional and can be enabled later.

### What you need

| For | Required |
| --- | --- |
| Dashboard, scoring, and resume tailoring | macOS or Linux, an OpenAI API key, Redis, and a self-contained LaTeX resume |
| Automatic application submission | Everything above, plus Chrome or Edge, Claude Code, the Claude browser extension, and an active direct Claude subscription: Pro, Max, Team, or Enterprise |
| Development | Python 3.12; `uv` is installed by the setup script |

macOS is the smoothest setup because `./appliedin setup` can install Redis and
Tectonic through Homebrew. On Linux, install those two system packages with your
package manager before continuing.

In short:

- **OpenAI API key:** required to discover, score, and tailor resumes.
- **Claude subscription:** required to fill and submit applications in Chrome.

### 1. Clone and install

```bash
git clone https://github.com/sayantan94/AppliedIn.git
cd AppliedIn

cp .env.example .env
./appliedin setup
```

Installs Python 3.12, the project dependencies, and the local tooling it can
detect. `./appliedin` is the only script you need: `start` runs setup for you
whenever the dependencies have moved.

### 2. Add your OpenAI API key

Open `.env` and replace the placeholder:

```dotenv
OPENAI_API_KEY=sk-your-key-here
APPLIEDIN_APPLY_MODE=gated
```

`gated` is the safe default: roles are scored and resumes are tailored, but
nothing is submitted until you approve it.

Only the OpenAI key is required for the tailoring-only first run. The full
application workflow also requires Claude Code and an active direct Claude
subscription.

### 3. Add your resume

AppliedIn currently uses LaTeX as the editable source of truth:

```bash
mkdir -p resume
cp "/path/to/your-resume.tex" resume/base.tex
tectonic resume/base.tex
```

`resume/base.tex` must compile and should be one self-contained file. Avoid
external `\input`, image, font, or style-file dependencies because tailored
copies are compiled in an isolated temporary directory.

Your real resume is git-ignored.

### 4. Start AppliedIn

```bash
./appliedin start --no-discover
```

That is the whole command. `start` installs anything missing, brings up Redis,
and checks your key and resume before launching, so it either starts properly or
tells you exactly what is missing. `--no-discover` leaves the scheduled crawler
off, which is what you want for a first run.

Startup also installs Career Ops for **Find jobs** when it is missing, including
Git and Node.js through Homebrew if needed. Existing installations are checked
without downloading again.

It runs in the background and logs to `.local/daemon.log`. `./appliedin status`,
`./appliedin logs` and `./appliedin stop` do what they say.

Open [http://127.0.0.1:8787](http://127.0.0.1:8787), click **Tailor a role**,
paste a public job URL, and click **Tailor resume**.

The role will move through scoring and tailoring, then land in the **Tailored**
lane. Open the card to inspect:

- its match score and reasoning;
- the generated resume PDF;
- exactly what changed from `resume/base.tex`;
- the approval gate before applying.

That is the smallest useful end-to-end test. No watchlist scan and no browser
submission are needed.

## Configure your job search

After the one-role flow works, configure discovery.

### Shipped defaults and your private copy

Two files decide what AppliedIn looks for, and each exists in two places:

| | Shipped default (tracked in Git, public) | Your private copy (ignored by Git) |
| --- | --- | --- |
| Preferences | [`config/preferences.yaml`](config/preferences.yaml) | `.local/config/preferences.yaml` |
| Companies | [`config/watchlist.yaml`](config/watchlist.yaml) | `.local/config/watchlist.yaml` |

The shipped files are the repository's defaults. Your private copy, once it
exists, is used **instead of** the shipped file. It replaces it whole rather than
merging with it, so a private watchlist is the complete list for that instance.

You rarely need to create the private copy yourself:

- **From the dashboard.** Saving **Job preferences** or adding a company writes
  the private copy, starting from the shipped file the first time. The tracked
  files are never modified.
- **By hand.** Copy the shipped file and edit the copy:

  ```bash
  mkdir -p .local/config
  cp config/preferences.yaml .local/config/preferences.yaml
  cp config/watchlist.yaml   .local/config/watchlist.yaml
  ```

Preferences are re-read for every job and the watchlist for every discovery run,
so an edit applies without a restart. To go back to the shipped defaults, delete the private copy.

Private copies are per user. A user called `alex` keeps theirs under
`.local-alex/config/`, so two people on one machine can search for different
roles at different companies.

### Run AppliedIn for more than one person

You start AppliedIn once, with `./appliedin start`, and open it at one address:
[http://127.0.0.1:8787](http://127.0.0.1:8787). Everything after that is grouped
by **user**, not by port. With no users added, that dashboard is your own default
board. When you want to run it for someone else as well, add them as a user from
there.

You never choose or remember a port. Each user's board is given its own local
address automatically when they are added, and the dashboard takes you to it
when you switch. Each user is a separate instance with their own directory and their own
Redis database, so they have their own board, queue, résumé, preferences,
companies, application identities, approved answers, saved logins and agent
instructions. One user's instance cannot see or dispatch another's applications,
and several can run at once.

**From the dashboard.** The top left shows whose board you are on, next to
**+ Add user**.

1. **+ Add user** opens a three-step window:
   - **Who**: a short name, and optionally their GitHub profile.
   - **Résumé**: drop a PDF or a LaTeX `.tex` file. A PDF is transcribed into the
     house layout by the model, and you are shown the rendered page before
     anything is kept. Check it against the original: every application is built
     from it. You can skip this and add it later.
   - **What they want**: job titles, locations, how picky the match should be,
     and anything to rule out. Saved as that user's own preferences.
2. **Create and open** creates them, starts their instance and opens it.
3. In their board, add the **companies** to watch. Everything saved there belongs
   to that user alone.

**Switching.** Click the name in the top left. Every board is listed, including
the unnamed default one, each with a **Switch** button that starts it if needed
and takes you there. **Replace résumé…** in the same panel works the same way as
the résumé step above, for the board you are on.

To turn the board you are looking at into a named user, tick **The board I am
looking at is already theirs** in the first step. Nothing is moved: the board
keeps its history, and takes its own copy of the résumé it has been using.

A user never borrows another person's material. Until they have a résumé of
their own, nothing is tailored for them, and the tailor reads a GitHub profile
only if it is theirs.

Everything about a user lives in `.local-<name>/`, and the list of users in
`users.local.yaml`. Both are ignored by Git:

| File | What it is |
| --- | --- |
| `.local-alex/resume/base.tex` | the résumé their applications are tailored from |
| `.local-alex/config/preferences.yaml` | their job preferences |
| `.local-alex/config/watchlist.yaml` | their companies |
| `.local-alex/.env` | their settings, layered over the shared `.env`: `APPLIEDIN_GITHUB`, apply mode, models, even a different API key |
| `.local-alex/facts.md` | their approved form answers (created on first run) |

**From the terminal**, the same things:

```bash
./appliedin user add alex --resume ~/alex-resume.tex --github https://github.com/alex
./appliedin start  --user alex
./appliedin status --user alex
./appliedin stop   --user alex
./appliedin users                # who exists, and whose instance is running
./appliedin user default alex    # who a command with no --user means
```

`./appliedin start --user alex --fresh` empties that user's instance first. It
refuses to empty the original unnamed board in `.local/`.

Older versions told instances apart by port (`--port 8788`). That still works for
a board made that way, and `./appliedin user add alex --adopt-port 8788` gives
such a board a name without moving anything.

What every instance still shares:

- **The code and the shipped defaults.**
- **One Chrome and one Claude subscription.** Every user's applications go
  through the same browser, so employer sign-ins and cookies are common to all of
  them, and they draw on the same usage limit. A crawl in one instance waits for
  an application in another, but two instances may apply to the same employer at
  the same moment; avoid that when they belong to different people.
- **Fifteen users at most**, because each takes one of Redis's fifteen spare
  databases.

Edit the tracked files only when you mean to change what the repository ships.
Setting up a search for yourself, or for someone else on your machine, belongs in
the private copy, where `git add -A` cannot publish it.

Your GitHub profile follows the same rule. The tailor reads your public
repositories as context, and the `github:` line in the shipped preferences is the
repository's default. Set your own privately in `.env`:

```dotenv
APPLIEDIN_GITHUB=https://github.com/your-handle
```

This one is read at startup, so restart the daemon after changing it.

### Set your preferences

Use **Job preferences** in the dashboard, or edit your private copy at
`.local/config/preferences.yaml`:

- target titles and seniority;
- skills or domains that raise the match;
- excluded keywords;
- preferred locations;
- hard rules such as “no security clearance”;
- minimum match score;
- maximum new roles to tailor per company run.

Preferences are used by both the early relevance filter and the deeper per-job
scorer.

### Give agents shared instructions

Open **Agent instructions** in the dashboard's top tabs. Write guidance directly,
or import a `.md` or `.txt` file, then click **Save instructions**. Importing alone
does not activate it. Clear the editor and save to remove shared guidance.

Search (Claude or Codex), discovery, scoring, tailoring, review and application
agents receive it on new model requests or browser sessions. Already-running
browser sessions keep their existing instructions. Structured job filters,
approved facts and application safety checks still apply.

Instructions are private to each user: `.local/steering.md` for the default
board and `.local-<name>/steering.md` for a user. Saving one never copies its
instructions to another.
The editor preserves unsaved drafts across tabs and rejects stale saves if another
window has changed the file.

### Choose companies

Add a company from the dashboard, or edit your private copy at
`.local/config/watchlist.yaml`. AppliedIn resolves common ATS providers such as Greenhouse, Lever,
Ashby, and Workday, then falls back to a browser crawl for custom career sites.

![Company discovery picker showing a selected watchlist and the live agent activity feed](docs/screenshots/readme-discovery-light-v2.png)

*Run discovery against one company, a selected group, or the full watchlist.*

For the first discovery run, select one to three companies instead of scanning
the full example watchlist. This gives you faster feedback and keeps model usage
predictable.

Then:

1. Press **Discover** to fetch and queue matching roles.
2. Press **Prepare résumés** to score and tailor the discovered backlog. This action
   stops before applying, including when automatic mode is enabled.
3. Tailored roles automatically enter the **Review queue**, below **Ready to apply**.
   Select checkboxes to **Reject** roles or **Skip** them for later. Skips are remembered
   on the server across browsers and excluded from Apply all. Use **Skipped for later**
   to restore them. Rejected roles can be returned to review with **Undo rejection**.
4. Press **Apply** for the selected roles, or **Apply all** for the remaining roles
   shown at that company. Only those job IDs run; older queued roles stay in their
   own queue. **Run company queue** is the separate action for already-approved work.
   The Review queue can be collapsed, and its company action bar stays visible while scrolling.

The daemon also schedules discovery every six hours by default. Change
`APPLIEDIN_DISCOVER_INTERVAL_SEC` in `.env` if needed.

You can edit shared or company-specific preferences with explicit Save and Cancel
controls. Discovery shows progress per company, with a separate Stop action. In
**Applications**, filter by application date or outcome, and open a job to keep
private notes and a follow-up date. Due reminders appear in the dashboard; they
do not send emails or notifications outside the app. **Settings → Check setup**
checks configuration and installed tools; live credentials and the Chrome
connection are verified when those tools are used.

## Find jobs across multiple job boards

Open **Find jobs** to choose how to search. Each option shows where its jobs come
from, every result is labelled with the board its posting lives on, and all of
them start from your job preferences.

| Option | What it searches | Sources | Use it to |
|---|---|---|---|
| **Fresh** | New postings from the companies you watch | Your watchlist on Greenhouse, Lever, Ashby, Workday and custom career sites | See what is new at companies you already track |
| **Career Ops search** | Company job boards across a large directory of employers | Greenhouse, Lever, Ashby, Workday, iCIMS | Find companies you don't track yet |
| **Cosign network** | Hundreds of thousands of open roles indexed across company job boards | Cosign network; postings on Ashby, Greenhouse, Workday and others | Search broadly by title, city and salary in seconds |

### Search in a Treg Jobs window

Open **Find jobs → Treg Jobs ↗** to search across companies. Add your Treg team
API key as `TREG_TOKEN` in AppliedIn’s private `.env`. If the window is already
open and asks for a key, select **Check again**. Each press of **Search** or
**Load more roles** fetches up to ten Hirebase results. Treg bills per result.
Select a role to **Score & tailor** or **Apply**.
[Treg setup](https://treg.to/app#start) · [Pricing](https://treg.to/jobs-api)

### Search the Cosign network

1. Open **Find jobs → Cosign network**. The first search uses your preferences:
   your broadest title across all of the US.
2. Refine with function, cities (up to five, **All of the US**, **Anywhere**, or
   **Your cities** from your preferences), minimum salary and **Remote only**.
3. Results fill to about a hundred roles. Titles that match your excluded keywords
   are hidden; use **Show excluded** to see them, and **Load more roles** for the
   next hundred.
4. Click a role to read it on the right.

### Search company job boards with Career Ops

1. Open **Find jobs → Career Ops search**.
2. Set interests, roles and locations, choose the search client (Claude or Codex)
   and which job boards to include, then press **Search jobs**.
3. Large scans run in batches and save results as they arrive. Press **Continue scan**
   to check the next set of companies.
4. Click a role in the list to read it on the right.

### Apply from a search

- Select roles, or use **Select all**.
- **Score & tailor** prepares a tailored résumé and stops for your review.
- **Apply** scores, tailors and submits in one press. Only roles that clear your
  minimum match score are submitted, one application per company at a time. You are
  asked only when a form needs an answer you haven't given; those appear in **Needs you**.
- Follow progress in the **Applications** tab on the right. Each role moves through
  Score → Tailor → Check → Apply → Submitted, with a timeline of what happened.
  Click an application to open it in the pipeline.

### Add job boards and companies

- **Track a company** (used by **Fresh** and scheduled discovery): add it from the
  dashboard or in your private `.local/config/watchlist.yaml`. Give the
  careers page and AppliedIn detects the job board:

  ```yaml
  companies:
    - name: Acme
      careers_url: https://jobs.ashbyhq.com/acme
      # discovery: browser   # only for pages that build their listings in the browser
  ```

  Greenhouse, Lever, Ashby and Workday boards are read directly from their feeds.
  Custom career sites are read with a plain fetch, or in Chrome when set to
  `discovery: browser`.
- **Choose job boards for Career Ops search:** tick them in the search form. Under
  **Tracked companies & automation**, pick company feeds to monitor and turn on the
  scheduled search every six hours.
- **Correct or add a company's board for Career Ops:** add it to
  [`config/career_ops_sources.yaml`](config/career_ops_sources.yaml) with its
  `careers_url`. These entries override the directory.
- **Cosign network:** nothing to configure. It needs a network connection and uses
  your job preferences.

## Add application facts

AppliedIn keeps approved form answers in `.local/facts.md`. The file is created
after the app starts and is git-ignored.

You can let the workflow ask for missing answers, or seed common facts yourself:

```markdown
## global
- **Full name**: Your Name
- **Email**: you@example.com
- **Phone**: +1 555 555 5555
- **Work authorization**: Authorized to work in the United States
- **Requires sponsorship**: No
```

Use the dashboard's **Profiles** menu for the email and phone that should appear
on an application. AppliedIn re-renders the tailored resume with the selected
profile so the form and PDF do not disagree.

Do not prefill voluntary demographic answers unless you intentionally want them
used. Unknown protected-characteristic fields are left unanswered.

## Claude subscription required for application submission

Tailoring works without Claude. Submitting through the default `chrome` engine
requires:

1. Google Chrome or Microsoft Edge.
2. [Claude Code](https://code.claude.com/docs/en/overview).
3. The
   [Claude browser integration](https://code.claude.com/docs/en/chrome).
4. An active direct Claude Pro, Max, Team, or Enterprise subscription.

Check the connection before asking AppliedIn to submit:

```bash
claude --version
claude --chrome
```

Inside Claude Code, run `/chrome` to inspect or reconnect the browser extension.
The Chrome integration uses the browser's current login state. It requires the
direct Claude subscription above.

Start in `gated` mode. Once you trust your preferences, resume output, saved
answers, and browser behavior, the dashboard can switch to `auto`.

| Apply mode | Behavior |
| --- | --- |
| `gated` | Tailors every qualifying resume and waits for your approval before submission. |
| `auto` | Automatically submits roles at or above `APPLIEDIN_AUTO_MIN_SCORE`. |
| `assisted` | Stops at tailored; the local [`extension/`](extension/) helps you finish in your browser. |

AppliedIn does not solve CAPTCHAs. It hands login, CAPTCHA, and ambiguous form
states back to you.

## The agentic workflow, step by step

AppliedIn uses Google ADK to coordinate specialized agents inside a durable,
stateful pipeline. The graph is defined in
[`src/agent/graph.py`](src/agent/graph.py).

![Filterable agent activity log showing discovery, tailoring, gates, and confirmed submissions](docs/screenshots/readme-agent-logs-v2.png)

*Every model step, tool call, human gate, failure, and confirmed submission is
visible and filterable.*

### What each stage does

1. **Discover.** Feed adapters and a browser-capable discovery path inspect the
   selected company boards, normalize postings, deduplicate them, and place
   matching jobs on a durable queue.
2. **Score.** The scorer agent compares one job with the base resume and job
   preferences. It returns a typed `0–10` result. Low matches stop with a reason.
3. **Tailor.** The tailor agent conservatively rewords and reorders existing
   resume content around the job description. It cannot add unsupported
   experience.
4. **Validate.** Deterministic tools check that bullets and anchored facts were
   not dropped, then compile a PDF. A failed validation goes back for repair.
5. **Critique.** The critic agent evaluates the tailored resume. It either exits
   the loop or sends one focused revision back to the tailor.
6. **Gate.** The completed resume appears in the **Review queue**. Gated mode
   requires a person to approve it; missing facts always become human questions.
7. **Apply.** After approval, the browser agent opens the posting in the user's
   browser, fills fields from approved facts, uploads the tailored resume, and
   submits.
8. **Verify.** The workflow records `applied` only when it sees a real
   confirmation. Login walls, CAPTCHAs, and uncertain outcomes stop in a visible
   state instead of being retried blindly.

![Human review queue showing approval and login gates alongside live workflow activity](docs/screenshots/readme-human-gates-v2.png)

*The graph pauses visibly when it needs approval, an answer, or a browser login.*

### Agentic patterns used in the graph

| Pattern | Where it appears |
| --- | --- |
| Sequential workflow | score → tailor → review → approval → apply |
| Review and critique loop | the critic sends weak resume edits back to the tailor |
| Structured output | the scorer returns a typed match result instead of free-form text parsing |
| Tool use | agents fetch job descriptions, validate facts, compile PDFs, and control the browser |
| Human in the loop | approval, missing answers, logins, and CAPTCHAs pause for the owner |
| Durable state and idempotency | Redis queues, tracked statuses, deduplication, and duplicate-submit guards |
| Bounded autonomy | score thresholds, gated mode, truthfulness checks, and confirmation-required completion |

Each role moves through explicit states:

```text
found → tailoring → tailored → submitting → applied
                     ↘ needs_human
                     ↘ failed / uncertain
```

## Guardrails

Important boundaries are enforced in code:

- The tailor cannot silently drop resume bullets.
- Key facts from the base resume are validated before a tailored copy is saved.
- Job titles and employers are not upgraded or invented.
- A tracked application marked as applied is refused before another submission.
- An application is not marked applied unless the destination page shows a
  confirmation.
- Unknown protected-characteristic answers are left blank.
- CAPTCHAs are never solved automatically.

Generated text can still be wrong. Review the resume, answers, and employer terms
before submitting an application under your name.

## Everyday commands

```bash
./appliedin start                 # dashboard, workers, scheduled discovery
./appliedin start --no-discover   # dashboard + workers, no scheduled crawling
./appliedin status                # daemon health and pipeline counts
./appliedin logs                  # follow .local/daemon.log
./appliedin stop                  # stop the daemon

./appliedin discover              # one discovery pass
./appliedin work                  # process the queued roles
./appliedin run                   # discover, then process
./appliedin resume <pk> "<answer>" # answer a human gate from the CLI
```

## Configuration

The most useful environment variables are:

| Variable | Default | Purpose |
| --- | --- | --- |
| `OPENAI_API_KEY` | required | scoring, tailoring, critique, and writing |
| `APPLIEDIN_APPLY_MODE` | `gated` | `gated`, `auto`, or `assisted` |
| `APPLIEDIN_AUTO_MIN_SCORE` | `8` | minimum score for automatic submission |
| `APPLIEDIN_GITHUB` | shipped `github:` line | your GitHub profile, read by the tailor |
| `APPLIEDIN_ORCHESTRATOR_MODEL` | `openai/gpt-5-mini` | fallback model for agent stages |
| `APPLIEDIN_TAILOR_MODEL` | orchestrator model | optional tailor override |
| `APPLIEDIN_CRITIC_MODEL` | orchestrator model | optional critic override |
| `APPLIEDIN_WRITER_MODEL` | orchestrator model | optional free-text writer override |
| `APPLIEDIN_REDIS_URL` | `redis://localhost:6379/0` | local tracking and queues |
| `APPLIEDIN_WEB_PORT` | `8787` | port of the default board; users' boards are assigned theirs |
| `APPLIEDIN_DISCOVER_INTERVAL_SEC` | `21600` | discovery interval in seconds |
| `APPLIEDIN_EVAL_LANES` | `2` | concurrent scoring and tailoring workers |

See [`.env.example`](.env.example) for the full list.

## Privacy and data

AppliedIn has no hosted application backend in local mode. Runtime state is kept
under `.local/`:

```text
.local/config/        your private preferences and watchlist
.local/facts.md       approved answers
.local/profiles.yaml  application identities
.local/secrets.json   saved portal credentials
.local/artifacts/     tailored resumes and screenshots
.local/daemon.log     local activity log
```

`.local/`, `.env`, `resume/base.tex`, and generated resume PDFs are ignored by
Git.

Local-first does not mean no data leaves your computer. Resume content, job
descriptions, and relevant context are sent to the model providers you configure.
When you approve an application, the browser sends the form and tailored resume
to the employer. Review the providers' data policies before using real personal
information.

## Troubleshooting

### The dashboard does not open

```bash
./appliedin status
./appliedin logs
```

If the log shows a Redis connection error:

```bash
redis-cli ping
brew services restart redis  # macOS
```

### The resume does not compile

```bash
tectonic resume/base.tex
```

Fix the first LaTeX error and make the file self-contained. AppliedIn can also
use `pdflatex` when it is installed.

### A role stays in `found`

The role has been discovered but not processed. Press **Prepare résumés**
or run:

```bash
./appliedin work
```

### Automatic apply says Claude or Chrome is unavailable

```bash
command -v claude
claude --version
claude --chrome
```

Confirm the browser extension is enabled, Chrome is running, and `/chrome`
reports a connected integration.

### Discovery returns no jobs

- Start with one known public job URL using **Tailor a role**.
- Select one company and inspect `./appliedin logs`.
- Check the company's `careers_url` in your watchlist (`.local/config/watchlist.yaml`
  if you have a private copy, otherwise `config/watchlist.yaml`).
- Make sure your title and location filters are not too narrow.

## Project layout

```text
src/agent/       Google ADK graph, prompts, skills, and human gates
src/discovery/   ATS adapters, resolver, crawler, and relevance filter
src/tools/       job fetch, resume validation/rendering, browser apply
src/core/        configuration, models, queues, storage, and runtime flags
src/daemon.py    dashboard server, discovery scheduler, and workers
src/server.py    local API and dashboard endpoints
web/             dashboard
extension/       assisted-application browser extension
config/          preferences and company watchlist
tests/           unit tests for core, discovery, and safety behavior
```

## Development

```bash
uv sync --group dev
uv run pytest
node --test tests/web/*.test.cjs  # offline UI event/state tests; Node 18+
uv run ruff check src tests
```

Contributions that improve ATS coverage, site-specific form handling,
truthfulness checks, setup portability, tests, or documentation are welcome.
Please keep the human handoff and duplicate-submission boundaries intact.

## Responsible use

This repository is published for learning and experimentation. It is not a
hosted service, and it is not legal, employment, or career advice.

Applications are submitted under your identity. Read what the system generated,
check each employer's terms, and use automation only where you are comfortable
accepting responsibility for the result.

If this project helps you build a better job-search workflow, consider starring
the repository so other agent builders can find it.

## Contributing

Using Claude Code, Codex or another coding agent? Point it at this repo and ask
it to **"set this repo up and start the server"**. [AGENTS.md](AGENTS.md) scripts
that end to end, so the agent installs what is missing, asks you for the three
things only you have (your OpenAI key, your resume, a company or two), starts the
daemon, and checks it is actually up.

[AGENTS.md](AGENTS.md) is also the guide for changing the code: where things live,
how to add a job preference or a per site playbook, how to debug the browser
agent, and which guarantees are enforced in code and must stay there.

## License

MIT — see [LICENSE](LICENSE).
