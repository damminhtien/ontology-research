#!/usr/bin/env python3
"""Print, install or remove the weekly macOS vehicle reference refresh job."""

from __future__ import annotations

import argparse
import os
import plistlib
import re
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlsplit

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DATABASE_URL = "postgresql:///ontology_research"
DEFAULT_LABEL = "com.semanticfoundry.vehicle-reference-refresh"


def _contains_password(database_url: str) -> bool:
    """Return whether a PostgreSQL URL or keyword DSN embeds a password."""
    if database_url.startswith(("postgres://", "postgresql://")):
        return urlsplit(database_url).password is not None
    return re.search(r"(?:^|\s)password\s*=", database_url, flags=re.IGNORECASE) is not None


def build_launch_agent(
    *,
    repo_root: Path,
    python: Path,
    reference_root: Path,
    database_url: str,
    label: str = DEFAULT_LABEL,
    weekday: int = 1,
    hour: int = 3,
    minute: int = 15,
    log_dir: Path | None = None,
) -> dict:
    """Create a launchd property list for a bounded weekly update."""
    resolved_repo = repo_root.expanduser().resolve()
    # Preserve the venv path even when its interpreter is a symlink to a base Python.
    resolved_python = python.expanduser().absolute()
    resolved_root = reference_root.expanduser().resolve()
    resolved_logs = (log_dir or Path.home() / "Library" / "Logs" / "SemanticFoundry").resolve()
    return {
        "Label": label,
        "ProgramArguments": [
            str(resolved_python),
            str(resolved_repo / "tools" / "run_vehicle_reference_update.py"),
            "--root",
            str(resolved_root),
            "--python",
            str(resolved_python),
            "--database-url",
            database_url,
        ],
        "WorkingDirectory": str(resolved_repo),
        "StartCalendarInterval": {"Weekday": weekday, "Hour": hour, "Minute": minute},
        "RunAtLoad": False,
        "StandardOutPath": str(resolved_logs / "vehicle-reference-refresh.out.log"),
        "StandardErrorPath": str(resolved_logs / "vehicle-reference-refresh.err.log"),
    }


def _launchctl_print(domain: str, label: str) -> bool:
    result = subprocess.run(
        ["launchctl", "print", f"{domain}/{label}"],
        check=False,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    return result.returncode == 0


def main() -> int:
    """Manage the per-user LaunchAgent; default action prints the plist."""
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument("--install", action="store_true", help="install and bootstrap the job")
    actions.add_argument("--uninstall", action="store_true", help="unload and remove the job")
    parser.add_argument("--repo-root", type=Path, default=REPO_ROOT)
    parser.add_argument("--python", type=Path, default=REPO_ROOT / ".venv" / "bin" / "python")
    parser.add_argument("--root", type=Path)
    parser.add_argument(
        "--database-url",
        default=DEFAULT_DATABASE_URL,
    )
    parser.add_argument("--weekday", type=int, default=1, help="launchd weekday: 0=Sunday")
    parser.add_argument("--hour", type=int, default=3)
    parser.add_argument("--minute", type=int, default=15)
    parser.add_argument("--agents-dir", type=Path, default=Path.home() / "Library" / "LaunchAgents")
    args = parser.parse_args()
    if not 0 <= args.weekday <= 7 or not 0 <= args.hour <= 23 or not 0 <= args.minute <= 59:
        parser.error("weekday must be 0..7, hour 0..23 and minute 0..59")
    if args.install and sys.platform != "darwin":
        parser.error("LaunchAgent installation requires macOS")
    if args.install and not args.python.expanduser().is_file():
        parser.error(f"project Python interpreter does not exist: {args.python}")
    if not args.uninstall and _contains_password(args.database_url):
        parser.error(
            "refusing to write a database password to LaunchAgent configuration; use a local "
            "socket or credential store"
        )

    repo_root = args.repo_root.expanduser().resolve()
    root = args.root.expanduser().resolve() if args.root else None
    if args.install and not (repo_root / "tools" / "run_vehicle_reference_update.py").is_file():
        parser.error(f"vehicle reference update script is missing under {repo_root}")
    agents_dir = args.agents_dir.expanduser().resolve()
    plist_path = agents_dir / f"{DEFAULT_LABEL}.plist"
    domain = f"gui/{os.getuid()}"

    if args.uninstall:
        if _launchctl_print(domain, DEFAULT_LABEL):
            result = subprocess.run(
                ["launchctl", "bootout", f"{domain}/{DEFAULT_LABEL}"], check=False
            )
            if result.returncode:
                return result.returncode
        plist_path.unlink(missing_ok=True)
        print(f"removed {plist_path}")
        return 0

    if root is None:
        sys.path.insert(0, repo_root.as_posix())
        from foundry.reference import default_reference_root

        root = default_reference_root()
    if args.install and not root.is_dir():
        parser.error(f"reference root does not exist: {root}")
    plist = build_launch_agent(
        repo_root=repo_root,
        python=args.python,
        reference_root=root,
        database_url=args.database_url,
        weekday=args.weekday,
        hour=args.hour,
        minute=args.minute,
    )
    encoded = plistlib.dumps(plist, fmt=plistlib.FMT_XML, sort_keys=True)
    if not args.install:
        sys.stdout.buffer.write(encoded)
        return 0

    agents_dir.mkdir(parents=True, exist_ok=True)
    Path(plist["StandardOutPath"]).parent.mkdir(parents=True, exist_ok=True)
    temporary_path = plist_path.with_suffix(".plist.tmp")
    temporary_path.write_bytes(encoded)
    temporary_path.replace(plist_path)
    if _launchctl_print(domain, DEFAULT_LABEL):
        subprocess.run(["launchctl", "bootout", f"{domain}/{DEFAULT_LABEL}"], check=True)
    result = subprocess.run(["launchctl", "bootstrap", domain, str(plist_path)], check=False)
    if result.returncode:
        print(f"LaunchAgent plist saved at {plist_path}, but bootstrap failed", file=sys.stderr)
        return result.returncode
    print(f"installed weekly vehicle reference refresh: {plist_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
