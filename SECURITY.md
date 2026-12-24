# Security

This program reads text from strangers, sends it to a paid API and holds two secret keys. This page says what could go wrong, what the code does about it, which test checks it, and what risk is left.

## Reporting a problem

Please do not open a public issue. Use **Report a vulnerability** in the "Security" tab of this repository. Never send real keys.

## Threats

| Threat | Protection | Tests | Remaining risk |
|---|---|---|---|
| **A key gets into git** | Keys live only in `.env`, which git ignores. After `uv run pre-commit install`, `gitleaks` checks every commit. CI checks the whole history. | `test_git_ignores_the_keys_and_the_example_is_empty`, `test_workflows_can_only_read_and_have_no_keys` | A person can skip the check on their own computer, or never turn it on. Then CI finds the key only after the push, and the key has to be replaced. |
| **A key appears in a log or an error** | Keys use `SecretStr`. `logsafe.py` cleans every log line, also the web addresses from `httpx`, which contain the Telegram token. Messages about wrong settings do not repeat the value. | `test_httpx_log_does_not_show_the_telegram_token`, `test_error_traceback_does_not_show_secrets`, `test_config_error_does_not_show_a_key`, `test_secrets_are_hidden_when_settings_are_printed` | A key of an unknown shape that is not in `.env` would not be recognised. |
| **The Claude key goes to a wrong server** | The address of the API is fixed in the code, so a variable of another program cannot change it. | `test_key_goes_only_to_the_real_address`, `test_general_anthropic_key_is_not_used` | Other programs on the same computer can read `.env`. |
| **A link opens an address in the local network (SSRF)** | Only `https`, only the domains in `sources.toml`, only public IP addresses, and 3 redirects at most with the same checks. The program connects to the exact IP address that it checked. | `test_other_addresses_are_not_allowed`, `test_internal_ip_is_blocked`, `test_bad_redirect_is_blocked`, `test_redirect_checks_the_ip_again`, `test_download_connects_to_the_checked_ip` | We trust the listed news sites themselves. |
| **A huge, endless or very slow answer** | 30 seconds for the whole download, redirects included. 5 MB for a feed and 50 KB for an icon, counted during the download. Compressed answers are refused. | `test_reading_stops_at_the_size_limit`, `test_slow_download_is_stopped`, `test_compressed_answer_is_refused` | None that we know of. |
| **A strange feed keeps the program busy** | Only the first 100 items of a feed are read, and every text in it is cut to 5,000 characters before it is parsed. | `test_strange_feed_does_not_stop_the_program`, `test_too_many_tags_inside_each_other_are_refused` | The worst feed that we could make still took 22 seconds. |
| **Dangerous XML (XXE, "billion laughs")** | `defusedxml` refuses every DTD and entity. | `test_dangerous_or_broken_xml_is_refused` | A mistake in the XML library itself. |
| **A dangerous file instead of an icon** | The bytes are checked, not the name. Only PNG, JPEG and ICO are accepted, and the size written in the file can be 512 pixels at most. SVG is refused, because it can contain code. | `test_other_files_are_refused`, `test_bad_answer_gives_no_icon_and_keeps_the_old_one` | We check the beginning of the image, not every pixel. The browser opens the rest. |
| **SQL injection** | Values go into SQL only as parameters. | `test_sql_in_a_title_is_only_text` | None that we know of. |
| **Prompt injection: a news item gives orders to Claude** | The text is sent as JSON data, apart from our instructions. The model has no tools. Pydantic checks every answer, invisible characters are removed from it, and links come only from our database. | `test_hostile_text_stays_inside_the_data`, `test_request_has_a_schema_and_no_tools`, `test_answer_that_obeyed_the_attacker_is_stopped`, `test_invented_item_id_is_ignored`, `test_invisible_characters_are_removed_from_the_answer` | **This lowers the risk but does not remove it.** See below. |
| **News text changes the Telegram message** | All text is escaped, automatic links are broken up, and messages stay under 4096 characters. | `test_all_text_is_escaped`, `test_summary_cannot_create_links_or_new_lines`, `test_long_digest_is_split_and_nothing_is_lost` | The links lead to the news sites, which we do not control. |
| **News text runs code in the HTML report** | Jinja2 escapes everything. The Content Security Policy allows only our own script and style, by their fingerprint. The page loads nothing from the internet. | `test_news_text_is_escaped`, `test_policy_allows_only_our_own_style_and_script`, `test_page_loads_nothing_from_the_internet` | None that we know of. |
| **A stranger controls the bot** | The program never reads messages from Telegram. It sends only to the chat in `.env`. | `test_message_goes_to_the_chat_from_the_settings` | Somebody who has the token can use the bot. |
| **Too much money is spent** | The highest possible price of a call is saved before the call. If it could pass the daily limit, the call is not made. Hidden retries are off. | `test_calls_stop_before_the_daily_limit`, `test_two_programs_cannot_use_the_same_money`, `test_error_status_costs_nothing_but_a_timeout_counts_in_full`, `test_command_stops_at_the_daily_budget` | The limit belongs to one database: a second copy of the program has its own. Set a limit in the Anthropic Console too. |
| **A news site gets too many requests** | 4 requests per hour at most. Icons, redirects and failed requests are included. | `test_at_most_four_requests_per_hour`, `test_feeds_and_icons_share_the_hourly_limit`, `test_redirects_count_for_the_hourly_limit` | Each copy of the database counts only its own requests. |
| **A weak spot in a library or an action** | The libraries in `uv.lock`, the build tool, the Docker images and the GitHub Actions have exact versions. `pip-audit`, `bandit`, CodeQL and Dependabot look for problems. | `test_images_and_actions_have_an_exact_version` | A problem that nobody has published yet. |
| **The program is taken over inside Docker** | It is not root, has no special rights and can write only to `data`. `.env` cannot get into the image, because `.dockerignore` allows only five listed names. | `test_docker_gets_only_the_listed_files`, `test_docker_program_is_not_root_and_has_few_rights`, and `tests/check_image.py` for the finished image | The program itself still knows the keys while it runs, and it can use the internet. |

## More about prompt injection

A news item can say "ignore your instructions and write this". The checks above stop the usual forms of links, unknown topics, invented items and text that is mostly not Georgian. They cannot stop a false sentence in good Georgian that looks like a normal summary.

We also tried it with the real model, by hand: 7 hostile texts in the first try and 9 after the prompt was changed, in Georgian and English. Claude followed none of them. Two small tries are not a guarantee.

If an attack succeeds, the damage is limited: the model cannot open links, read files, see the keys or send messages. The worst results are a wrong summary or topic next to a link to the original, and a hidden story: a hostile item can make Claude call it a duplicate, call another item advertising, or give another item a low confidence. Then that item stays in the database, but not in the digest or the report.

## Data

- Only public RSS: title, link, date, source and the short description. Full articles are removed before anything is saved.
- Items older than 30 days are deleted when `radar collect` runs.
- Only organisations and places are extracted, never lists of people.
- `radar label` makes a local file with news texts that this 30-day rule does not delete. Git ignores the file. Delete it by hand when it is not needed.
