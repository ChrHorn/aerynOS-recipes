import argparse
import subprocess
import sys
from typing import NoReturn


def die(msg: str) -> NoReturn:
    print(msg, file=sys.stderr)
    raise SystemExit(1)


def run_command(cmd: list[str]) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            cmd,
            text=True,
            check=True,
            capture_output=True,
        )
    except subprocess.CalledProcessError as e:
        die(f"Command failed: {' '.join(cmd)}\n{e.stderr}")


def get_current_version(path: str) -> str:
    result = run_command(["yq", ".version", path])
    return result.stdout.strip()


def get_remote_sha(repo: str, branch: str) -> str:
    result = run_command(["git", "ls-remote", repo, "-b", branch])
    refs = result.stdout.split()

    if not refs:
        die(f"Unable to find branch: {repo}/{branch}")

    return refs[0]


def update_package(path: str, sha: str) -> bool:
    current_version = get_current_version(path)
    version = f"git-{sha[:8]}"

    if current_version == version:
        return False

    run_command(
        [
            "boulder",
            "recipe",
            "update",
            path,
            "--ver",
            version,
            "--upstream",
            f"git|{sha}",
            "--yes",
        ]
    )

    return True


def main() -> None:
    parser = argparse.ArgumentParser()

    parser.add_argument(
        "path", nargs="?", default="./stone.yaml", help="Path to stone.yaml file"
    )
    parser.add_argument("-r", "--repo", required=True, help="Upstream git repo")
    parser.add_argument("-b", "--branch", required=True, help="Target branch")

    args = parser.parse_args()

    sha = get_remote_sha(args.repo, args.branch)
    was_updated = update_package(args.path, sha)

    if was_updated:
        print(f"Updated package SHA: {sha}")
    else:
        print("Recipe already up to date.")


if __name__ == "__main__":
    main()
