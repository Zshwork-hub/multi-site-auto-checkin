"""Poll for a published version, then update the existing Compose deployment."""

import argparse
import fcntl
import json
import re
import subprocess
import tarfile
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from uuid import uuid4


def command(*args, timeout=60, capture=False):
    result = subprocess.run(
        args, check=True, text=True, stdout=subprocess.PIPE if capture else None,
        timeout=timeout,
    )
    return result.stdout.strip() if capture else None


def latest_release(repository):
    url = f"https://api.github.com/repos/{repository}/releases/latest"
    try:
        with urllib.request.urlopen(url, timeout=20) as response:
            release = json.load(response)
    except urllib.error.HTTPError as error:
        if error.code == 404:
            return None
        raise
    tag = release["tag_name"]
    if not re.fullmatch(r"checkin-v\d+\.\d+\.\d+", tag):
        return None
    if release.get("immutable") is not True:
        raise ValueError("Expected an immutable GitHub release")
    asset = next(item for item in release["assets"] if item["name"] == "checkin-image.json")
    asset_url = f"https://api.github.com/repos/{repository}/releases/assets/{int(asset['id'])}"
    request = urllib.request.Request(asset_url, headers={"Accept": "application/octet-stream"})
    with urllib.request.urlopen(request, timeout=30) as response:
        manifest = json.load(response)
    image = manifest["image"]
    if manifest["version"] != tag or not re.fullmatch(
        re.escape(f"ghcr.io/{repository.lower()}@sha256:") + r"[0-9a-f]{64}", image
    ):
        raise ValueError("Invalid release image manifest")
    if not re.fullmatch(r"[0-9a-f]{40}", manifest["revision"]):
        raise ValueError("Invalid release revision")
    return tag, image, manifest["revision"]


def build_release(args, tag, local_image, revision):
    with tempfile.TemporaryDirectory(prefix="checkin-release-") as work:
        archive = Path(work) / "source.tar.gz"
        source_url = f"https://codeload.github.com/{args.repository}/tar.gz/{revision}"
        command(
            "curl", "--fail", "--silent", "--show-error", "--location",
            "--connect-timeout", "10", "--max-time", "25", "--retry", "2", "--retry-max-time", "65",
            "--output", str(archive), source_url, timeout=95,
        )
        with tarfile.open(archive, "r:gz") as source:
            source.extractall(work, filter="data")
        checkout = Path(work) / f"{args.repository.split('/')[-1]}-{revision}"
        if not (checkout / "Dockerfile").is_file():
            raise ValueError(f"Source archive for {tag} did not contain the expected checkout")
        # The Docker build context is a fresh checkout with no deployment data.
        build = ["docker", "build", "--build-arg", f"CHECKIN_BUILD_VERSION={tag}",
                 "--label", f"org.opencontainers.image.revision={revision}",
                 "--tag", local_image]
        if args.pip_index_url:
            build.extend(("--build-arg", f"PIP_INDEX_URL={args.pip_index_url}"))
        command(*build, str(checkout), timeout=480)


def update(args):
    compose = ["docker", "compose", "--project-directory", str(args.project)]
    for file in args.compose_file:
        compose.extend(("-f", str(args.project / file)))
    rejected = args.state / "rejected-image"
    rollback_image = "checkin-platform-rollback:previous"
    pending = args.state / "pending-image"
    active = args.state / "compose.active.yaml"

    def save_active(selected_image):
        staged = active.with_suffix(".tmp")
        staged.write_text("services:\n  checkin:\n    image: " + json.dumps(selected_image)
                          + "\n    build: !reset null\n", encoding="utf-8")
        staged.replace(active)

    def start(selected_image):
        command(
            "env", f"CHECKIN_RELEASE_IMAGE={selected_image}",
            *compose, "-f", str(Path(__file__).with_name("compose.release.yaml")),
            "up", "-d", "--no-build", "--pull", "never", "--wait", "--wait-timeout", "120",
            timeout=230,
        )
        if args.health_url:
            for attempt in range(6):
                try:
                    with urllib.request.urlopen(args.health_url, timeout=3) as response:
                        if json.load(response).get("status") == "ok":
                            return
                except (ValueError, OSError):
                    pass
                if attempt < 5:
                    time.sleep(2)
            raise OSError("The service health URL did not become ready")

    def rollback():
        image = pending.read_text()
        start(rollback_image)
        save_active(rollback_image)
        rejected.write_text(image)
        pending.unlink()

    if pending.exists():
        print("Recovering an interrupted update.", flush=True)
        rollback()

    container = command(*compose, "ps", "-q", "checkin", capture=True)
    if not container:
        raise RuntimeError("The checkin container must be running before an update")
    previous_config, previous_id = command(
        "docker", "inspect", "--format", "{{.Config.Image}} {{.Image}}", container, capture=True,
    ).split()
    if not active.exists():
        save_active(previous_config)
    release = latest_release(args.repository)
    if release is None:
        return
    tag, image, revision = release
    local_image = f"checkin-platform-source:{image.split('@sha256:', 1)[1]}"
    if previous_config in (image, local_image) or (rejected.exists() and rejected.read_text().strip() == image):
        save_active(previous_config)
        return

    print(f"Pulling {tag}", flush=True)
    selected_image = image
    try:
        command("docker", "pull", image, timeout=90 if args.source_fallback else 480)
    except subprocess.SubprocessError:
        if not args.source_fallback:
            raise
        print(f"Registry pull failed. Building {tag} from its verified commit.", flush=True)
        build_release(args, tag, local_image, revision)
        selected_image = local_image
    actual_revision = command(
        "docker", "image", "inspect", "--format", '{{index .Config.Labels "org.opencontainers.image.revision"}}',
        selected_image, capture=True,
    )
    if actual_revision != revision:
        raise ValueError("Image revision does not match the published manifest")
    command("docker", "image", "tag", previous_id, rollback_image)
    snapshot = f"/tmp/checkin-before-release-{uuid4().hex}.db"
    backup = args.state / "before-release.db"
    staged_backup = backup.with_suffix(".tmp")
    command(*compose, "exec", "-T", "checkin", "python", "-m", "backend.backup", snapshot)
    try:
        command("docker", "cp", f"{container}:{snapshot}", str(staged_backup))
        staged_backup.chmod(0o600)
        staged_backup.replace(backup)
    finally:
        staged_backup.unlink(missing_ok=True)
        command(*compose, "exec", "-T", "checkin", "rm", "-f", snapshot)

    staged = pending.with_suffix(".tmp")
    staged.write_text(image + "\n")
    staged.replace(pending)
    try:
        start(selected_image)
    except (subprocess.SubprocessError, OSError):
        print(f"Health check failed for {tag}. Restoring the previous image.", flush=True)
        rollback()
        raise
    save_active(selected_image)
    rejected.unlink(missing_ok=True)
    pending.unlink()
    print(f"Deployed {tag} ({revision[:7]})", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repository", required=True)
    parser.add_argument("--project", required=True, type=Path)
    parser.add_argument("--compose-file", action="append", required=True)
    parser.add_argument("--state", required=True, type=Path)
    parser.add_argument("--health-url")
    parser.add_argument("--source-fallback", action="store_true")
    parser.add_argument("--pip-index-url")
    args = parser.parse_args()
    args.state.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (args.state / "update.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        update(args)


if __name__ == "__main__":
    main()
