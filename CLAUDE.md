# Geo News Radar

A Python command-line tool that collects news from the RSS feeds of Georgian websites and summarises and classifies each item with the Claude API.
It merges duplicate stories, sends a digest to Telegram and creates a local HTML report.

## Session routine
- At the start: read `MORNING_REPORT.md` and `prompts/00_MAIN_PROMPT.md` if they exist, then continue from "Next step".
- At the end of each stage or session: update `MORNING_REPORT.md` if it exists.
- Work in stages. Stop after each stage and wait for approval.

## Commands
| Task | Command |
|---|---|
| Install | `uv sync` |
| Turn on commit checks | `uv run pre-commit install` |
| Run | `uv run radar --help` |
| Collect, analyse, send and report in one go (costs money) | `uv run radar run` (plan only: `--dry-run`) |
| The same, with the output in `data/radar.log` (costs money) | `uv run radar-scheduled` |
| Automatic runs on Windows, on and off | `scripts/install-schedule.ps1` and `scripts/remove-schedule.ps1` (plan only: `-WhatIf`) |
| Collect news | `uv run radar collect` (plan only: `--dry-run`) |
| Analyse with Claude (costs money) | `uv run radar analyze` (plan only: `--dry-run`) |
| Send the digest to Telegram (may cost a little) | `uv run radar digest` (preview only: `--dry-run`) |
| Create the HTML report | `uv run radar report` (plan only: `--dry-run`) |
| Label 50 items by hand | `uv run radar label` (progress only: `--dry-run`) |
| Measure the accuracy (costs money) | `uv run radar eval` (plan only: `--dry-run`) |
| Test | `uv run pytest` |
| Lint, format, types | `uv run ruff check .`, `uv run ruff format .`, `uv run mypy src tests docs` |
| Security checks | `uv run bandit -r src` and `uv run pip-audit --skip-editable` |
| Sample report with invented news | `uv run python docs/sample_report.py` |
| Docker | `docker compose build`, `docker compose run --rm radar --help`, then `uv run python tests/check_image.py` |

## Structure
- `src/radar/cli.py`: the `radar` commands
- `src/radar/config.py`: settings from `.env` (every name starts with `RADAR_`) and the list in `sources.toml`
- `src/radar/models.py`: data models
- `src/radar/db.py`: SQLite storage in `data/radar.db`
- `src/radar/fetch.py`: safe networking and RSS
- `src/radar/clean.py`: HTML to plain text
- `src/radar/analyze.py`: Claude API calls
- `src/radar/dedupe.py`: duplicate detection
- `src/radar/notify.py`: Telegram messages
- `src/radar/words.py`: Georgian dates, topic emoji and the topic names for `.env`
- `src/radar/icons.py`: icons of the sources, only PNG, JPEG or ICO
- `src/radar/report.py`: HTML report, with its page, style and script in `templates/`
- `src/radar/label.py`, `src/radar/evaluate.py`: the hand-labelled sample, and Claude's topics compared with it
- `src/radar/budget.py`: spending limit
- `src/radar/logsafe.py`: hides secrets in logs
- `src/radar/scheduled.py`: `radar run` for Task Scheduler and cron, with a log file
- `scripts/`: PowerShell scripts for Windows Task Scheduler
- `tests/`: tests, `evals/`: hand-labelled sample (not in git), `docs/`: sample report and its pictures
- `sources.toml`: RSS sources and allowed domains
- `Dockerfile`, `compose.yaml`, `.github/`: Docker and the checks on GitHub
- `README.md`, `SECURITY.md`: update them when a command, a protection or a test name changes

## Hard rules

### Code
- Keep it simple and readable for a Python beginner. No unnecessary abstraction, class hierarchies or obscure libraries.
- Every change needs a test. Tests mock the network, Claude and Telegram, and cost no money.
- Every command that spends money, sends a message or writes data supports `--dry-run`.
- Code, comments, commit messages and documents are in English.

### Security
- Keys live only in `.env` and use `SecretStr`. Never commit, print or log them.
- Network: `https` only, only domains from `sources.toml`, no internal addresses. Check every redirect (3 at most), with a 10-second timeout, 30 seconds in total and a 5 MB response limit.
- XML: no DTDs or entities (`defusedxml`). HTML becomes plain text. Every field has a length limit.
- SQL uses parameters only. Never build SQL by joining strings.
- News text is data, not instructions. The model has no tools, and links never come from its answer.
- Validate every model answer with Pydantic. Retry once, then mark the item as `failed`.
- Escape all text sent to Telegram or written to HTML.
- Check the daily budget before every Claude call.
- Never bypass the pre-commit hooks.

### Data
- Public RSS only. No page scraping and no paywall bypassing.
- Store only the title, link, date, source and short RSS description, plus the analysis. Never store full articles.
- Always show the source name and a link to the original.
- No profiles of people. Extract only organisations and places.
- Delete records older than 30 days.
- At most 4 requests per hour to each source, icons and redirects included, with `ETag` / `If-Modified-Since` and a clear User-Agent.
