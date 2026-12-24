"""Checks our promises about the Docker image. It is not a pytest test, because it needs Docker.

docker compose build
uv run python tests/check_image.py
"""

import io
import subprocess
import tarfile
import tempfile
from pathlib import Path

IMAGE = "geo-news-radar"
SECRET_NAMES = (
    "RADAR_ANTHROPIC_API_KEY=",
    "RADAR_TELEGRAM_BOT_TOKEN=",
    "RADAR_TELEGRAM_CHAT_ID=",
)


def run_inside(command: str) -> subprocess.CompletedProcess[str]:
    """Run a shell command in the container, with the same limits as the program."""
    start = ["docker", "compose", "run", "--rm", "-T", "--entrypoint", "sh", "radar", "-c"]
    return subprocess.run([*start, command], capture_output=True, text=True, encoding="utf-8")


def show(text: str, is_good: bool) -> None:
    print(f"{'ok ' if is_good else 'BAD'}  {text}")
    if not is_good:
        raise SystemExit(1)


def read_secrets() -> list[bytes]:
    """Return the values of the keys in .env. They are only compared, never shown."""
    lines = Path(".env").read_text(encoding="utf-8").splitlines() if Path(".env").exists() else []
    values = [line.split("=", 1)[1].strip() for line in lines if line.startswith(SECRET_NAMES)]
    return [value.encode() for value in values if value]


def check_layers(secrets: list[bytes]) -> int:
    """Open every layer of the image, look at every file and return how many there were."""
    count = 0
    with tempfile.TemporaryDirectory() as folder:
        file = Path(folder) / "image.tar"
        subprocess.run(["docker", "save", IMAGE, "-o", str(file)], check=True)
        with tarfile.open(file) as image:
            for part in image:
                # A part is a layer (an archive with files) or a description of the image.
                body = read_file(image, part)
                if any(secret in body for secret in secrets):
                    show(f"a key is in {part.name}", False)
                try:
                    layer = tarfile.open(fileobj=io.BytesIO(body))
                except tarfile.ReadError:
                    continue
                with layer:
                    for member in layer:
                        count += 1
                        if Path(member.name).name.startswith(".env"):
                            show(f"{member.name} is in the image", False)
                        # Read only once: going back in a compressed archive is very slow.
                        content = read_file(layer, member)
                        if any(secret in content for secret in secrets):
                            show(f"a key is in {member.name}", False)
    return count


def read_file(archive: tarfile.TarFile, member: tarfile.TarInfo) -> bytes:
    file = archive.extractfile(member) if member.isfile() else None
    return file.read() if file else b""


def main() -> None:
    result = run_inside("radar --version")
    show(f"the program starts: {result.stdout.strip()}", result.returncode == 0)

    user = run_inside("id -u").stdout.strip()
    show(f"the program does not run as root: user ID {user}", user == "1000")

    status = run_inside("cat /proc/self/status").stdout
    limits = dict(line.split(":\t", 1) for line in status.splitlines() if ":\t" in line)
    show("it has no special rights (capabilities)", int(limits["CapBnd"], 16) == 0)
    show("it cannot get new rights", limits["NoNewPrivs"] == "1")

    show("it can write to data", run_inside("touch data/test && rm data/test").returncode == 0)
    for place in ("/app/test", "/app/.venv/test", "/tmp/test", "/test"):  # noqa: S108
        result = run_inside(f"touch {place}")
        show(f"it cannot write to {place}", "Read-only file system" in result.stderr)

    secrets = read_secrets()
    count = check_layers(secrets)
    show(
        f"no .env and none of the {len(secrets)} keys in the {count} files of the image", count > 0
    )


if __name__ == "__main__":
    main()
