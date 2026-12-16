from __future__ import annotations

import argparse
import json
import random
import subprocess
import sys
from typing import Any


def run_cmd(args: list[str], dry_run: bool = False) -> dict[str, Any]:
    if dry_run:
        return {"ok": True, "dry_run": True, "cmd": args}
    proc = subprocess.run(args, capture_output=True, text=True, check=False)
    return {
        "ok": proc.returncode == 0,
        "returncode": proc.returncode,
        "cmd": args,
        "stdout": proc.stdout.strip(),
        "stderr": proc.stderr.strip(),
    }


def list_running_containers(dry_run: bool = False) -> list[str]:
    if dry_run:
        return []
    proc = subprocess.run(
        ["docker", "ps", "--format", "{{.Names}}"],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        return []
    return [line.strip() for line in proc.stdout.splitlines() if line.strip()]


def pick_target(container: str | None, dry_run: bool) -> str | None:
    if container:
        return container
    running = list_running_containers(dry_run=dry_run)
    if not running:
        return None
    return random.choice(running)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Cause an arbitrary/abrupt container shutdown for chaos testing."
    )
    parser.add_argument(
        "container",
        nargs="?",
        default=None,
        help="Target container name (if omitted, picks a running container at random)",
    )
    parser.add_argument(
        "--signal",
        default="SIGKILL",
        help="Kill signal to send via `docker kill` (default: SIGKILL for abrupt shutdown)",
    )
    parser.add_argument(
        "--start",
        action="store_true",
        help="Start the target container again instead of killing it",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print the command without executing it",
    )
    args = parser.parse_args()

    target = pick_target(args.container, dry_run=args.dry_run)
    if not target and not args.dry_run:
        print(
            json.dumps({"ok": False, "error": "No target container specified or running."}),
            file=sys.stderr,
        )
        return 1

    resolved_target = target or "<random_running_container>"
    cmd = (
        ["docker", "start", resolved_target]
        if args.start
        else ["docker", "kill", "--signal", args.signal, resolved_target]
    )
    result = run_cmd(cmd, dry_run=args.dry_run)
    print(json.dumps({"target": resolved_target, "result": result}, indent=2))
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())