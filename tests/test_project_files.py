"""Checks the files around the code: Docker, GitHub Actions and SECURITY.md."""

import re
import runpy
from pathlib import Path

from radar import cli
from radar.config import load_sources

PROJECT_FOLDER = Path(__file__).parent.parent


def read(name: str) -> str:
    return (PROJECT_FOLDER / name).read_text(encoding="utf-8")


def test_docker_gets_only_the_listed_files() -> None:
    rules = [line for line in read(".dockerignore").splitlines() if line and line[0] != "#"]
    assert rules[0] == "*"  # everything is forbidden, and then a few files are allowed
    allowed = {rule for rule in rules if rule.startswith("!")}
    assert allowed == {"!pyproject.toml", "!uv.lock", "!LICENSE", "!sources.toml", "!src"}
    assert rules[-1] == "**/.env*"  # the last rule wins, also inside "src"


def test_docker_program_is_not_root_and_has_few_rights() -> None:
    last_stage = read("Dockerfile").split("\nFROM ")[-1]
    assert "\nUSER 1000:1000\n" in last_stage
    compose = read("compose.yaml")
    for line in ("read_only: true", "cap_drop: [ALL]", "no-new-privileges:true"):
        assert line in compose


def test_images_and_actions_have_an_exact_version() -> None:
    images = re.findall(r"^FROM (\S+)", read("Dockerfile"), re.MULTILINE)
    assert len(images) == 3
    assert all(re.search(r"@sha256:[0-9a-f]{64}$", image) for image in images)
    # The tool that builds the package has the version of uv itself.
    tool = re.search(r"uv:([0-9.]+)@", images[0])
    assert tool and f'requires = ["uv_build=={tool[1]}"]' in read("pyproject.toml")
    for file in (PROJECT_FOLDER / ".github/workflows").glob("*.yml"):
        actions = re.findall(r"uses: (\S+)", file.read_text(encoding="utf-8"))
        assert actions
        assert all(re.search(r"@[0-9a-f]{40}$", action) for action in actions)


def test_workflows_can_only_read_and_have_no_keys() -> None:
    for name in ("ci.yml", "codeql.yml"):
        text = read(f".github/workflows/{name}")
        assert "\npermissions:\n  contents: read\n" in text
        assert "secrets." not in text and "pull_request_target" not in text
    assert ": write" not in read(".github/workflows/ci.yml")


def test_every_test_named_in_the_security_file_exists() -> None:
    names = set(re.findall(r"`(test_\w+)`", read("SECURITY.md")))
    tests = "".join(file.read_text(encoding="utf-8") for file in Path(__file__).parent.glob("*.py"))
    assert len(names) > 20
    assert [name for name in names if f"def {name}(" not in tests] == []


def test_sample_report_has_only_invented_news(tmp_path: Path) -> None:
    # conftest.py has moved us to an empty folder, so the page is saved there.
    runpy.run_path(str(PROJECT_FOLDER / "docs/sample_report.py"), run_name="__main__")
    page = (tmp_path / "reports/sample.html").read_text(encoding="utf-8")
    links = re.findall(r'href="([^"]+)"', page)
    assert links and all(link.startswith("https://news.example/") for link in links)
    for source in load_sources(PROJECT_FOLDER / "sources.toml"):
        assert source.name not in page


def test_readme_names_only_real_commands() -> None:
    names = set(re.findall(r"radar ([a-z]+)", read("README.md")))
    known = {command.name or command.callback.__name__ for command in cli.app.registered_commands}  # type: ignore[union-attr]
    assert known <= names and names <= known


def test_git_ignores_the_keys_and_the_example_is_empty() -> None:
    ignored = read(".gitignore").splitlines()
    # evals/sample.* and reports/ hold titles and descriptions from the news sites.
    for name in (".env", ".env.*", "data/", "reports/", "evals/sample.*", "evals/predictions.*"):
        assert name in ignored
    example = read(".env.example").splitlines()
    for name in (
        "RADAR_ANTHROPIC_API_KEY=",
        "RADAR_TELEGRAM_BOT_TOKEN=",
        "RADAR_TELEGRAM_CHAT_ID=",
    ):
        assert name in example
