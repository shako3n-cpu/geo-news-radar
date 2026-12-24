# Geo News Radar

Collects news from the RSS feeds of Georgian websites, summarises and sorts each item with the Claude API, merges duplicate stories, and gives you a Telegram digest and a local HTML report.

*ქართულად: პროგრამა აგროვებს ქართული საიტების სიახლეებს, Claude-ის დახმარებით აჯამებს და თემებად ყოფს, დუბლიკატებს აერთიანებს და დაიჯესტს Telegram-ში გზავნის.*

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/report-dark.png">
  <img src="docs/report-light.png" alt="The HTML report: statistics at the top, topic and source filters on the left, and news cards grouped by topic">
</picture>

*The news and the site names in this picture are invented. `docs/sample_report.py` creates the page.*

## What it does

The same story is often on several sites, between advertising and topics you do not follow. This program reads the feeds for you and leaves one short Georgian summary per story, with a link to every source.

```mermaid
flowchart LR
    RSS[RSS feeds] -->|safe download| Collect[radar collect]
    Collect -->|plain text| DB[(SQLite)]
    DB --> Analyze[radar analyze]
    Analyze <-->|JSON, checked| Claude[Claude API]
    Analyze --> DB
    DB --> Merge[merge duplicates<br>leave out ads<br>topic filter]
    Merge -->|radar digest| Telegram
    Merge -->|radar report| HTML[local HTML page]
```

Simple rules decide the clear cases: the same title on two sites with similar summaries is one story, and texts with few common words are different stories. `radar digest` asks Claude only about the pairs in between.

| Command | What it does | Costs money |
|---|---|---|
| `radar run` | Runs the next four commands, one after another | yes |
| `radar collect` | Collects new items | no |
| `radar analyze` | Writes a summary, topic, organisations and places for each new item | yes |
| `radar digest` | Sends the new stories to Telegram | a little, for unclear duplicates |
| `radar report` | Creates the HTML report | no |
| `radar label` | Lets you choose the topic of 50 items by hand | no |
| `radar eval` | Compares Claude's topics with yours | yes |

Every command has `--dry-run`: it shows the plan and does not pay, send or save anything.

## How to run it

You need [uv](https://docs.astral.sh/uv/getting-started/installation/). It installs Python 3.12 if you do not have it.

**1. Without any keys**

```bash
git clone https://github.com/shako3n-cpu/geo-news-radar.git
cd geo-news-radar
uv sync
uv run radar collect --dry-run
uv run radar collect
uv run radar analyze --dry-run
uv run python docs/sample_report.py
```

The last command saves the page from the picture above as `reports/sample.html`. Open it in a browser.

`radar collect` asks each site at most once in 15 minutes. If you start it again sooner, it says "skipped".

**2. With your keys**

Copy `.env.example` to `.env` and fill in the first three lines:

- a Claude API key from the [Claude Console](https://platform.claude.com/), made only for this project. Set a spending limit there too.
- the token of a new Telegram bot from [@BotFather](https://t.me/BotFather).
- the ID of the chat that gets the digest: your own chat (send `/start` to your bot first, or it is not allowed to write to you), or a channel where the bot is an administrator.

```bash
uv run radar run --dry-run
uv run radar run
```

`radar run` collects the news, asks Claude, sends the digest and creates `reports/report.html`. If a key is missing, it stops before the first step. If one step fails, the others still run. You can also start each step alone:

```bash
uv run radar analyze
uv run radar digest --dry-run
uv run radar digest
uv run radar report
```

One run analyses at most 20 new items (`RADAR_MAX_ITEMS_PER_RUN`). It takes the newest item of each site in turn, so one site cannot take all the places. `radar analyze` says how many are still waiting.

`RADAR_TOPICS` in `.env` chooses the topics in the digest and the report, for example `RADAR_TOPICS=technology,sport,culture`. The filter works after the analysis, so it does not save money. The program says how many items it left out.

**With Docker instead of uv**

```bash
docker compose build
docker compose run --rm radar collect --dry-run
docker compose run --rm radar collect
docker compose run --rm radar report
docker compose run --rm radar run
```

The last command needs the keys in `.env`.

The database and `report.html` are in the `data` folder. On Linux, run `mkdir -p data` first: the program has user ID 1000 and needs a folder that this user can write to. `radar label` and `radar eval` are not set up for Docker.

## Automatic runs

`radar-scheduled` does the same as `radar run`, but writes to `data/radar.log` instead of the screen. Keys, the bot token and the chat ID are hidden in the log. The log and one older file, `radar.old.log`, can have 1 MB each.

- If there is no new story, nothing is sent.
- The daily limit of $0.50 is for all runs of the day together. The day starts at midnight UTC.
- Two runs never overlap: the second one stops at once. This includes a `radar run` that you start yourself, but not the single commands such as `radar analyze`.
- If a run fails, Telegram stays silent. The reason is in the log.
- If `.env` cannot be read, nothing starts, because the program would not know what to hide in the log.

**Windows**

This makes a task in Windows Task Scheduler for 09:00, 14:00 and 19:00 every day. The first command only shows the plan:

```powershell
powershell -ExecutionPolicy RemoteSigned -File scripts\install-schedule.ps1 -WhatIf
powershell -ExecutionPolicy RemoteSigned -File scripts\install-schedule.ps1
```

Windows does not run script files by default. `-ExecutionPolicy RemoteSigned` allows local ones, for this one command only. If you downloaded the project as a ZIP file, Windows still refuses. Then read the script and run `Unblock-File` on it. The task needs no administrator rights and stores no password, so it runs only while you are signed in. If the computer was off, Windows starts the missed run later, when the computer is on and has internet. Run the script again if you move the project folder. To remove the task:

```powershell
powershell -ExecutionPolicy RemoteSigned -File scripts\remove-schedule.ps1
```

**Linux**

Open your list of cron jobs with `crontab -e` and add one of these lines, with your own folder:

```cron
# With uv
0 9,14,19 * * * cd "$HOME/geo-news-radar" && "$HOME/.local/bin/uv" run radar-scheduled
# With Docker
0 9,14,19 * * * cd "$HOME/geo-news-radar" && docker compose run --rm -T --entrypoint radar-scheduled radar
```

cron uses the time zone of the computer. It does not repeat a run that was missed while the computer was off.

## Security

| Risk | Protection |
|---|---|
| Leaked keys | Only in `.env`, hidden in logs, searched for by `gitleaks` before a commit and in CI |
| Links into the local network (SSRF) | `https` only, listed domains only, public IP addresses only, every redirect checked |
| Dangerous XML and files | No DTDs or entities, size and time limits, short texts only, real file type of icons checked |
| Prompt injection | News is sent as data, the model has no tools, every answer is checked, links never come from the model |
| Code in news text | Everything is escaped, and the report has a strict Content Security Policy |
| High costs | A daily limit, checked before every call to Claude ($0.50 by default) |
| Docker | Not root, read-only, one writable folder, no `.env` in the image |

Prompt injection can be made harder, but not impossible. [SECURITY.md](SECURITY.md) has all threats, the test for each one, and the risk that is left.

## Accuracy

**Not measured yet.** I do not know how often Claude chooses the right topic, how often duplicates are merged correctly, or how good the summaries and the advertising filter are.

The tools for the topics are ready: `radar label` and `radar eval` compare Claude with 50 items labelled by hand. The labels do not exist yet. When they do, the result will be here. The sample itself stays out of this repository, because it contains titles and descriptions from the news sites.

## Real costs

Measured on 24 December 2026 with `claude-sonnet-5-6`, at $2 per million input tokens and $10 per million output tokens:

| What | Cost |
|---|---|
| Analysing 40 items, 8 calls | $0.1349, about $0.0034 per item |
| Checking 17 possible duplicates, 1 call | $0.0129 |
| One whole `radar run`: 20 items analysed, 1 possible duplicate checked, 5 calls | $0.0705 |
| All calls during the development so far | $0.3943 |

## Known limits

- On Windows, the automatic runs need you to be signed in. On Linux, a missed run is not repeated.
- Only five sources, and their range of views is narrow. I found no working RSS feed for pro-government media or the public broadcaster.
- Claude sees only the title and the short RSS description. Publika sends only titles, so its summaries are very short.
- Summaries can be wrong. The link to the original is always there.
- News that Claude is not sure about (confidence under 0.5) is not shown. An item is not tried again after two bad answers.
- The sites publish more than three runs of 20 items can analyse: 113 items on 24 December 2026, by 17:00. The oldest ones are never analysed. A higher `RADAR_MAX_ITEMS_PER_RUN` helps, but costs more.
- If Claude is not sure that an item is advertising, it is shown as news.
- The limit that decides which items are compared as duplicates is an estimate, not a measured value.
- If the connection breaks while a Telegram message is being sent, or Telegram has an internal error, it is not sent again. A message can be lost, but it never arrives twice.
- The buttons of the report were tested by hand, not by automatic tests.

## Checks

For changes in the code, first turn on the checks before every commit (secrets, `ruff`):

```bash
uv run pre-commit install
```

All checks:

```bash
uv run pytest
uv run ruff check .
uv run ruff format --check .
uv run mypy src tests docs
uv run bandit -r src
uv run pip-audit --skip-editable
```

The tests use no internet, no keys and no money. GitHub Actions runs the same checks, `gitleaks` and a check of the Docker image (`tests/check_image.py`).

## How it was built

This project was built with [Claude Code](https://claude.com/claude-code), which wrote the code and the tests. I set the goals and the rules, and I review the architecture and the results.

License: [MIT](LICENSE)
