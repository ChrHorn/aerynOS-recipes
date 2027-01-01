#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 aerynOS Developers
# SPDX-License-Identifier: MPL-2.0

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WORKFLOW = "build-package.yaml"


class RecipeError(Exception):
    pass


def gh(*args: str, cwd: Path | None = None, check: bool = True):
    result = subprocess.run(
        ["gh", *args],
        cwd=cwd,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
    )
    if check and result.returncode != 0:
        sys.stderr.write(result.stderr or "")
        sys.exit(result.returncode)
    return result


def gh_json(*args: str, cwd: Path | None = None, check: bool = True):
    result = gh(*args, cwd=cwd, check=check)
    if result.returncode != 0:
        return None
    try:
        return json.loads(result.stdout)
    except json.JSONDecodeError:
        if check:
            sys.exit("error: invalid JSON output from gh")
        return None


def display_path(path: Path) -> str:
    prefix = f"{ROOT}{os.sep}"
    value = str(path)
    return value[len(prefix) :] if value.startswith(prefix) else value


def run_url(run_id: str) -> str:
    result = gh(
        "run", "view", run_id, "--json", "url", "--jq", ".url // empty",
        check=False,
    )
    return result.stdout.strip()


def run_info(run_id: str) -> dict | None:
    data = gh_json(
        "run", "view", run_id, "--json", "status,conclusion,url",
        cwd=ROOT, check=False,
    )
    return data if isinstance(data, dict) else None


def cleanup_branch(recipe_dir: Path) -> None:
    branch = f"gh-build/{recipe_dir.name}"

    result = subprocess.run(
        ["jj", "bookmark", "delete", branch],
        cwd=ROOT,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        message = (result.stderr or result.stdout).strip()
        if message:
            print(f"warning: could not delete bookmark {branch}: {message}", file=sys.stderr)
        return

    result = subprocess.run(
        ["jj", "git", "push", "--bookmark", branch],
        cwd=ROOT,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        message = (result.stderr or result.stdout).strip()
        if message:
            print(f"warning: could not delete remote branch {branch}: {message}", file=sys.stderr)


def read_saved_run_id(recipe_dir: Path) -> str | None:
    try:
        return "".join((recipe_dir / ".gh-run").read_text(encoding="utf-8").split())
    except (OSError, UnicodeDecodeError):
        return None


def clear_run_id(recipe_dir: Path, run_id: str) -> None:
    if read_saved_run_id(recipe_dir) == run_id:
        (recipe_dir / ".gh-run").unlink(missing_ok=True)


def read_run_id(recipe_dir: Path) -> str:
    saved = read_saved_run_id(recipe_dir)
    if saved is None:
        raise RecipeError(f"could not read run ID from {display_path(recipe_dir / '.gh-run')}")
    if not re.fullmatch(r"[0-9]+", saved):
        raise RecipeError(
            f"invalid run ID in {display_path(recipe_dir / '.gh-run')}: '{saved}'"
        )
    return saved


def parse_time(timestamp: str) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def format_duration(duration: timedelta) -> str:
    total = max(0, int(duration.total_seconds()))
    return str(timedelta(seconds=total))


def download_artifact(recipe_dir: Path, run_id: str) -> bool:
    pkg = recipe_dir.name

    def fail(message: str) -> bool:
        print(f"FAILED {pkg}: {message}", file=sys.stderr)
        return False

    with tempfile.TemporaryDirectory() as tmp_name:
        tmp = Path(tmp_name)
        extract_dir = tmp / "extract"
        extract_dir.mkdir()

        tarball = None
        for attempt in range(3):
            result = gh("run", "download", run_id, "-n", pkg, "-D", str(tmp), check=False)
            if result.returncode == 0:
                tarball = next(
                    (p for p in tmp.iterdir() if p.is_file() and p.name.endswith(".tar.gz")),
                    None,
                )
                if tarball is not None:
                    break
            if attempt < 2:
                time.sleep(2)

        if tarball is None:
            return fail(f"could not download artifact for run {run_id}")

        try:
            shutil.unpack_archive(tarball, extract_dir)
        except (shutil.ReadError, OSError, EOFError):
            return fail(f"could not extract artifact for run {run_id}")

        artifacts = sorted(
            p
            for pattern in ("*.stone", "manifest.*.bin", "manifest.*.jsonc")
            for p in (extract_dir / pkg).glob(pattern)
            if p.is_file()
        )
        if not any(p.suffix == ".stone" for p in artifacts):
            return fail(f"artifact for run {run_id} contains no .stone files")

        for artifact in artifacts:
            shutil.copy(artifact, recipe_dir / artifact.name)
            print(f"Downloaded {display_path(recipe_dir)}/{artifact.name}")
        return True


def find_dispatched_run(title: str, before_id: int) -> str:
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        runs = gh_json(
            "run", "list", "--workflow", WORKFLOW, "--event", "workflow_dispatch",
            "--limit", "30", "--json", "databaseId,displayTitle", cwd=ROOT,
        )
        matches = [
            int(run["databaseId"])
            for run in (runs if isinstance(runs, list) else [])
            if isinstance(run, dict)
            and int(run.get("databaseId") or 0) > before_id
            and run.get("displayTitle") == title
        ]
        if matches:
            return str(min(matches))
        time.sleep(1)
    return ""


def cmd_build(directory: str) -> None:
    recipe_dir = Path(directory).resolve()
    if recipe_dir.parent != ROOT / "recipes":
        sys.exit(f"error: recipe must be under recipes/: {directory}")
    if not (recipe_dir / "stone.yaml").is_file():
        sys.exit(f"error: recipe not found: {directory}")

    rel = display_path(recipe_dir)
    pkg = recipe_dir.name
    if shutil.which("jj") is None:
        sys.exit("error: jj CLI is not installed")

    existing = read_saved_run_id(recipe_dir)
    if existing is not None:
        info = run_info(existing) or {}
        url = info.get("url") or run_url(existing)
        status = info.get("status") or ""
        conclusion = info.get("conclusion") or ""
        completed = status == "completed"
        url_line = f"\n  {url}" if url else ""
        if completed:
            prompt = (
                f"{rel} already has a finished build:\n"
                f"  run {existing} ({conclusion or 'unknown'}){url_line}\n"
                "Discard it and start a new build? [y/N] "
            )
        else:
            prompt = (
                f"{rel} already has a tracked build:\n"
                f"  run {existing}{url_line}\n"
                "Cancel it and start a new build? [y/N] "
            )
        try:
            answer = input(prompt)
        except EOFError:
            answer = ""
        if answer.strip().lower() not in ("y", "yes"):
            print("Keeping existing build; run 'just gh-fetch' to collect it.", file=sys.stderr)
            sys.exit(1)

        if not completed:
            result = gh("run", "cancel", existing, cwd=ROOT, check=False)
            if result.returncode != 0:
                # The run may have finished between the status check and cancel.
                info = run_info(existing) or {}
                if info.get("status") == "completed":
                    completed = True
                    conclusion = info.get("conclusion") or conclusion
                else:
                    sys.stderr.write((result.stdout + result.stderr).rstrip("\n") + "\n")
                    print("If it already finished, run 'just gh-fetch' to collect it.", file=sys.stderr)
                    sys.exit(f"error: failed to cancel run {existing}")

        cleanup_branch(recipe_dir)
        clear_run_id(recipe_dir, existing)
        if completed:
            print(f"Discarded finished {rel}: run {existing} ({conclusion or 'unknown'})")
        else:
            print(f"Cancelled {rel}: run {existing}")

    branch = f"gh-build/{pkg}"
    print(f"Pushing working-copy snapshot for {rel} to {branch}...")

    jj_set = subprocess.run(
        ["jj", "bookmark", "set", branch, "-r", "@"],
        cwd=ROOT,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
    )
    if jj_set.returncode != 0:
        message = (jj_set.stderr or jj_set.stdout).strip()
        if message:
            sys.stderr.write(message + "\n")
        sys.exit("error: failed to create build bookmark")

    jj_push = subprocess.run(
        ["jj", "git", "push", "--bookmark", branch, "--allow-empty-description"],
        cwd=ROOT,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
    )
    if jj_push.returncode != 0:
        message = (jj_push.stderr or jj_push.stdout).strip()
        if message:
            sys.stderr.write(message + "\n")
        cleanup_branch(recipe_dir)
        sys.exit("error: failed to push build branch")

    runs = gh_json("run", "list", "--workflow", WORKFLOW, "--limit", "1", "--json", "databaseId")
    before_id = int(runs[0].get("databaseId") or 0) if isinstance(runs, list) and runs else 0

    title = f"Build {pkg}"
    dispatch = gh(
        "workflow", "run", WORKFLOW, "--ref", branch,
        "-f", f"package={pkg}",
        cwd=ROOT, check=False,
    )
    if dispatch.returncode != 0:
        sys.stderr.write((dispatch.stdout + dispatch.stderr).rstrip("\n") + "\n")
        cleanup_branch(recipe_dir)
        sys.exit("error: failed to dispatch workflow")

    # gh workflow run prints the created run URL, so extract the run ID directly.
    match = re.search(r"actions/runs/([0-9]+)", dispatch.stdout)
    run_id = match.group(1) if match else ""
    if not run_id:
        run_id = find_dispatched_run(title, before_id)
    if not run_id:
        sys.exit("error: workflow was dispatched but no matching run appeared within 30s")

    (recipe_dir / ".gh-run").write_text(f"{run_id}\n", encoding="utf-8")
    print(f"Run {run_id}: {run_url(run_id)}")
    print(f"Saved run ID to {rel}/.gh-run")
    print("Use 'just gh-fetch' to collect the result.")


def cmd_stop(directory: str) -> None:
    recipe_dir = Path(directory).resolve()
    if recipe_dir.parent != ROOT / "recipes":
        sys.exit(f"error: recipe must be under recipes/: {directory}")

    rel = display_path(recipe_dir)
    try:
        run_id = read_run_id(recipe_dir)
    except RecipeError as error:
        sys.exit(f"error: {error}")

    result = gh("run", "cancel", run_id, cwd=ROOT, check=False)
    if result.returncode != 0:
        sys.stderr.write((result.stdout + result.stderr).rstrip("\n") + "\n")
        sys.exit(f"error: failed to cancel run {run_id}")

    url = run_url(run_id)
    print(f"Stopped {rel}: run {run_id}{f' {url}' if url else ''}")
    cleanup_branch(recipe_dir)
    clear_run_id(recipe_dir, run_id)


def cmd_promote(directory: str) -> None:
    recipe_dir = Path(directory).resolve()
    if recipe_dir.parent != ROOT / "recipes":
        sys.exit(f"error: recipe must be under recipes/: {directory}")
    if not (recipe_dir / "stone.yaml").is_file():
        sys.exit(f"error: recipe not found: {directory}")

    global_repo = ROOT.parent / "recipes"
    if not global_repo.is_dir():
        sys.exit(f"error: global recipes repo not found: {global_repo}")

    pkg = recipe_dir.name
    dest = global_repo / pkg[0].lower() / pkg
    if dest.is_dir():
        shutil.rmtree(dest)
    elif dest.exists():
        dest.unlink()

    shutil.copytree(
        recipe_dir,
        dest,
        ignore=shutil.ignore_patterns(".gh-run", "*.stone"),
    )
    print(f"Promoted {display_path(recipe_dir)} -> {os.path.relpath(dest, ROOT)}")


def fetch_one(recipe_dir: Path) -> int:
    display = display_path(recipe_dir)

    def fail(message: str) -> int:
        print(f"FAILED {display}: {message}", file=sys.stderr)
        return 1

    try:
        run_id = read_run_id(recipe_dir)
    except RecipeError as error:
        return fail(str(error))

    data = gh_json(
        "run", "view", run_id, "--json",
        "status,conclusion,createdAt,startedAt,updatedAt",
        check=False,
    )
    if not isinstance(data, dict):
        return fail(f"could not query run {run_id}")

    status = data.get("status") or ""
    conclusion = data.get("conclusion") or ""
    start_time = parse_time(data.get("startedAt") or "") or parse_time(
        data.get("createdAt") or ""
    )

    duration_info = ""
    if status != "completed":
        if start_time is not None:
            duration_info = f", {format_duration(datetime.now(timezone.utc) - start_time)} elapsed"
        print(f"PENDING {display}: run {run_id} is {status.replace('_', ' ')}{duration_info}")
        return 2

    end_time = parse_time(data.get("updatedAt") or "")
    if end_time is not None and start_time is not None:
        duration_info = f", took {format_duration(end_time - start_time)}"

    if conclusion != "success":
        url = run_url(run_id)
        print(
            f"FAILED {display}: run {run_id} concluded with "
            f"{conclusion or 'unknown'}{duration_info}",
            file=sys.stderr,
        )
        if url:
            print(f"  {url}", file=sys.stderr)
        print(f"  Logs: gh run view {run_id} --log-failed", file=sys.stderr)
        cleanup_branch(recipe_dir)
        clear_run_id(recipe_dir, run_id)
        return 1

    print(f"COMPLETED {display}: run {run_id} succeeded{duration_info}")
    if not download_artifact(recipe_dir, run_id):
        return 1
    cleanup_branch(recipe_dir)
    clear_run_id(recipe_dir, run_id)
    return 0


def find_run_dirs() -> list[Path]:
    return sorted(
        path.parent for path in ROOT.rglob(".gh-run") if path.is_file()
    )


def fetch_available() -> list[tuple[Path, int]]:
    results = [(recipe_dir, fetch_one(recipe_dir)) for recipe_dir in find_run_dirs()]
    if results:
        codes = [code for _, code in results]
        successes = codes.count(0)
        pending = codes.count(2)
        failures = len(codes) - successes - pending
        print(f"Summary: {successes} downloaded, {pending} pending, {failures} failed")
    return results


def cmd_fetch() -> int:
    results = fetch_available()
    if not results:
        print("No pending builds.")
    return 0 if all(code in (0, 2) for _, code in results) else 1


def cmd_watch(interval: float) -> int:
    failed = False
    try:
        while True:
            results = fetch_available()
            if any(code not in (0, 2) for _, code in results):
                failed = True
            if not any(code == 2 for _, code in results):
                break
            time.sleep(interval)
    except KeyboardInterrupt:
        print("Interrupted; run 'just gh-watch' to resume.")
        return 130

    return 1 if failed or any(code not in (0, 2) for _, code in results) else 0


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Trigger and collect GitHub Actions recipe builds.")
    subparsers = parser.add_subparsers(dest="command", required=True)
    build_parser = subparsers.add_parser("build", help="trigger a recipe build on GitHub")
    build_parser.add_argument("directory", help="path to the package directory")
    stop_parser = subparsers.add_parser("stop", help="cancel a running recipe build")
    stop_parser.add_argument("directory", help="path to the package directory")
    promote_parser = subparsers.add_parser(
        "promote", help="copy a local recipe into the global recipes repo"
    )
    promote_parser.add_argument("directory", help="path to the package directory")
    subparsers.add_parser(
        "fetch", help="check saved builds in the current directory tree and download results"
    )
    watch_parser = subparsers.add_parser(
        "watch", help="periodically fetch until all saved builds are complete"
    )
    watch_parser.add_argument(
        "--interval", type=float, default=10, help="seconds between checks (default: 10)"
    )
    return parser.parse_args(argv)


def main(argv: list[str]) -> int:
    if shutil.which("gh") is None:
        sys.exit("error: gh CLI is not installed")

    args = parse_args(argv)
    if args.command == "build":
        cmd_build(args.directory)
        return 0
    if args.command == "stop":
        cmd_stop(args.directory)
        return 0
    if args.command == "promote":
        cmd_promote(args.directory)
        return 0
    if args.command == "watch":
        return cmd_watch(args.interval)
    return cmd_fetch()


if __name__ == "__main__":
    try:
        raise SystemExit(main(sys.argv[1:]))
    except KeyboardInterrupt:
        print()
        raise SystemExit(130)
