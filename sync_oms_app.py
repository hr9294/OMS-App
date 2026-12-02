import argparse
import os
import re
import subprocess
import sys
from typing import Iterable, List, Optional, Tuple

CLONES = [
    r"D:\Antigravity\OMS-App",
    r"D:\Automation & Load Testing\Appium\Code\OMS-App",
    r"C:\Users\hrrah\git\OMS-App",
    r"C:\Users\hrrah\git\repository\OMS-App",
    r"D:\Appium\Code\OMS-App",
]

DEFAULT_COMMIT_MSG = "auto: sync changes across OMS-App locations"
FORBIDDEN_BOUNDARY_PATHS = (
    "qOffice data",
    ".qoffice_sync_state.json",
    ".qoffice_conflicts",
)
_FORBIDDEN_NAMES_LOWER = {name.lower() for name in FORBIDDEN_BOUNDARY_PATHS}
_CREDENTIAL_PATTERN = re.compile(r"(https?://)[^/@\s]+@([^\s/'\"]+)", re.IGNORECASE)
_RAW_TOKEN_PATTERN = re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9_]+|github_pat_[A-Za-z0-9_]+)")


def redact_secrets(text: str) -> str:
    """Redact embedded HTTP/HTTPS credentials and raw GitHub tokens from text."""
    if not text:
        return text
    redacted = _CREDENTIAL_PATTERN.sub(r"\1***@\2", text)
    return _RAW_TOKEN_PATTERN.sub("***", redacted)


def run_git(args: List[str], cwd: str) -> Tuple[int, str, str]:
    """Execute a git command safely without shell interpolation."""
    try:
        res = subprocess.run(
            ["git", *args],
            cwd=cwd,
            shell=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        out = redact_secrets((res.stdout or "").rstrip())
        err = redact_secrets((res.stderr or "").rstrip())
        return res.returncode, out, err
    except OSError as exc:
        return 1, "", redact_secrets(str(exc))


def _resolve_commit_message(commit_msg: Optional[str]) -> str:
    """Return the provided commit message when non-empty, or the default sync message."""
    if commit_msg and commit_msg.strip():
        return commit_msg
    return DEFAULT_COMMIT_MSG


def _is_forbidden_path(rel_path: str) -> bool:
    """Return True if a repository-relative path touches a forbidden qOffice boundary."""
    cleaned = rel_path.strip().strip('"').replace("\\", "/")
    parts = [part.lower() for part in cleaned.split("/") if part]
    return any(part in _FORBIDDEN_NAMES_LOWER for part in parts)


def _parse_porcelain_paths(status_out: str) -> List[str]:
    """Extract file paths (including both sides of renames) from git status --porcelain."""
    paths: List[str] = []
    for line in status_out.splitlines():
        if len(line) < 4:
            continue
        raw_path = line[3:]
        if " -> " in raw_path:
            old_path, new_path = raw_path.split(" -> ", 1)
            paths.extend([old_path, new_path])
        else:
            paths.append(raw_path)
    return paths


def _find_boundary_violations(
    clone_path: str,
    include_unpushed_commits: bool = False,
) -> Tuple[Optional[str], List[str]]:
    """Collect any working-tree, staged, or unpushed paths violating the qOffice boundary."""
    candidates: List[str] = []

    code, status_out, err = run_git(["status", "--porcelain", "--untracked-files=all"], clone_path)
    if code != 0:
        return err or status_out or "git status failed", []
    candidates.extend(_parse_porcelain_paths(status_out))

    code, cached_out, err = run_git(["diff", "--cached", "--name-only"], clone_path)
    if code != 0:
        return err or cached_out or "git diff --cached failed", []
    candidates.extend(line for line in cached_out.splitlines() if line.strip())

    if include_unpushed_commits:
        code, unpushed_out, err = run_git(["diff", "--name-only", "origin/main..HEAD"], clone_path)
        if code != 0:
            return err or unpushed_out or "git diff origin/main..HEAD failed", []
        candidates.extend(line for line in unpushed_out.splitlines() if line.strip())

    violations: List[str] = []
    seen = set()
    for path in candidates:
        normalized = path.strip().strip('"')
        if _is_forbidden_path(normalized) and normalized not in seen:
            seen.add(normalized)
            violations.append(normalized)
    return None, violations


def _check_data_boundary(clone_path: str, include_unpushed_commits: bool = False) -> bool:
    """Verify no qOffice boundary paths exist before staging, committing, or pushing."""
    err, violations = _find_boundary_violations(
        clone_path,
        include_unpushed_commits=include_unpushed_commits,
    )
    if err:
        print(f"[STATUS ERROR] {clone_path}: {err}")
        return False
    if violations:
        print(
            f"[DATA BOUNDARY ERROR] {clone_path}: forbidden qOffice path(s) detected: "
            f"{', '.join(violations)}"
        )
        return False
    return True


def _get_ahead_behind(clone_path: str) -> Tuple[Optional[Tuple[int, int]], Optional[str]]:
    """Return ((ahead, behind), None) relative to origin/main, or (None, error) on failure."""
    code, out, err = run_git(["rev-list", "--left-right", "--count", "HEAD...origin/main"], clone_path)
    if code != 0:
        return None, err or out or "git rev-list failed"
    parts = out.strip().split()
    if len(parts) != 2:
        return None, f"unexpected rev-list output: {out}"
    try:
        return (int(parts[0]), int(parts[1])), None
    except ValueError:
        return None, f"non-integer rev-list output: {out}"


def _rebase_and_push(clone_path: str) -> bool:
    """Rebase local commits onto origin/main (aborting on conflict) and push after boundary checks."""
    code, out, err = run_git(["pull", "--rebase", "origin", "main"], clone_path)
    if code != 0:
        abort_code, abort_out, abort_err = run_git(["rebase", "--abort"], clone_path)
        detail = err or out or "rebase conflict"
        print(f"[CONFLICT] Rebase failed in {clone_path}; aborted rebase to preserve local commit: {detail}")
        if abort_code != 0 and (abort_err or abort_out):
            print(f"[REBASE ABORT INFO] {clone_path}: {abort_err or abort_out}")
        return False

    if not _check_data_boundary(clone_path, include_unpushed_commits=True):
        return False

    code, out, err = run_git(["push", "origin", "main"], clone_path)
    if code != 0:
        print(f"[PUSH ERROR] in {clone_path}: {err or out}")
        return False
    print(f"[PUSHED SUCCESS] {clone_path} -> origin/main")
    return True


def sync_all(
    commit_msg: Optional[str] = None,
    dry_run: bool = False,
    strict: bool = False,
    clones: Optional[Iterable[str]] = None,
) -> int:
    """Run 3-phase git synchronization across all configured OMS-App clones."""
    clone_list = list(CLONES if clones is None else clones)
    has_error = False
    valid_clones: List[str] = []

    print("=" * 60)
    print("      OMS-APP DUAL-LOCATION & GIT REPOSITORY SYNC     ")
    if dry_run:
        print("                     (DRY-RUN MODE)                   ")
    print("=" * 60)

    # Phase 1: Validate .git, verify branch == main, and fetch origin/main
    for clone_path in clone_list:
        if not os.path.isdir(clone_path) or not os.path.exists(os.path.join(clone_path, ".git")):
            if strict:
                print(f"[MISSING ERROR] Clone not found or missing .git: {clone_path}")
                has_error = True
            else:
                print(f"[SKIP] Clone not found or missing .git: {clone_path}")
            continue

        code, branch, err = run_git(["rev-parse", "--abbrev-ref", "HEAD"], clone_path)
        branch_name = branch.strip()
        if code != 0 or branch_name != "main":
            detail = branch_name if code == 0 else (err or "unable to determine branch")
            print(f"[BRANCH ERROR] {clone_path} expected 'main', got '{detail}'")
            has_error = True
            continue

        code, out, err = run_git(["fetch", "origin", "main"], clone_path)
        if code != 0:
            detail = err or out or "git fetch failed"
            print(f"[FETCH ERROR] {clone_path}: {detail}")
            has_error = True
            continue

        valid_clones.append(clone_path)

    # Phase 2: Commit, pull --rebase, and push dirty clones or clean clones with ahead > 0
    failed_phase2 = set()
    dirty_in_dry_run = set()
    msg = _resolve_commit_message(commit_msg)

    for clone_path in valid_clones:
        code, status_out, err = run_git(["status", "--porcelain"], clone_path)
        if code != 0:
            print(f"[STATUS ERROR] {clone_path}: {err or status_out}")
            has_error = True
            failed_phase2.add(clone_path)
            continue

        counts, count_err = _get_ahead_behind(clone_path)
        if count_err or counts is None:
            print(f"[REV-LIST ERROR] {clone_path}: {count_err}")
            has_error = True
            failed_phase2.add(clone_path)
            continue

        ahead, behind = counts
        is_dirty = bool(status_out.strip())
        if not is_dirty and ahead == 0:
            continue

        if not _check_data_boundary(clone_path, include_unpushed_commits=(ahead > 0)):
            has_error = True
            failed_phase2.add(clone_path)
            continue

        if is_dirty:
            print(f"\n[DETECTED CHANGES] Found local changes in {clone_path}:")
            print(status_out)

            if dry_run:
                print(
                    f"[DRY-RUN] Would stage, commit ({msg!r}), pull --rebase, and push "
                    f"{clone_path} -> origin/main (ahead={ahead}, behind={behind})"
                )
                dirty_in_dry_run.add(clone_path)
                continue

            code, out, err = run_git(["add", "-A"], clone_path)
            if code != 0:
                print(f"[ADD ERROR] {clone_path}: {err or out}")
                has_error = True
                failed_phase2.add(clone_path)
                continue

            if not _check_data_boundary(clone_path, include_unpushed_commits=(ahead > 0)):
                has_error = True
                failed_phase2.add(clone_path)
                continue

            code, out, err = run_git(["commit", "-m", msg], clone_path)
            if code != 0:
                print(f"[COMMIT ERROR] {clone_path}: {err or out}")
                has_error = True
                failed_phase2.add(clone_path)
                continue
            print(f"[COMMITTED] in {clone_path}: {out}")
        else:
            if dry_run:
                print(
                    f"\n[DRY-RUN] Detected {ahead} unpushed commit(s) in {clone_path} "
                    f"(ahead={ahead}, behind={behind}); would pull --rebase and push -> origin/main"
                )
                continue
            print(f"\n[UNPUSHED COMMITS] Found {ahead} unpushed commit(s) in {clone_path} (behind={behind}).")

        if not _rebase_and_push(clone_path):
            has_error = True
            failed_phase2.add(clone_path)

    # Phase 3: Pull --ff-only (or report ahead/behind in dry-run) for clean valid clones
    print("\n[UPDATING ALL LOCATIONS]")
    for clone_path in valid_clones:
        if clone_path in failed_phase2:
            print(f"  * {clone_path} -> [SKIPPED] Phase 2 failed")
            continue

        if dry_run and clone_path in dirty_in_dry_run:
            print(f"  * {clone_path} -> [DRY-RUN SKIPPED] Dirty working tree")
            continue

        code, status_out, err = run_git(["status", "--porcelain"], clone_path)
        if code != 0 or status_out.strip():
            print(f"  * {clone_path} -> [SKIPPED] Working tree is not clean")
            has_error = True
            continue

        if dry_run:
            counts, count_err = _get_ahead_behind(clone_path)
            if count_err or counts is None:
                print(f"  * {clone_path} -> [DRY-RUN ERROR] {count_err}")
                has_error = True
            else:
                ahead, behind = counts
                print(f"  * {clone_path} -> [DRY-RUN] ahead={ahead}, behind={behind}")
            continue

        code, out, err = run_git(["pull", "--ff-only", "origin", "main"], clone_path)
        if code != 0:
            print(f"  * {clone_path} -> [PULL ERROR] {err or out}")
            has_error = True
        else:
            print(f"  * {clone_path} -> {out or 'Already up to date.'}")

    print("\n" + "=" * 60)
    if has_error:
        status_label = "DRY-RUN COMPLETE WITH ERRORS" if dry_run else "SYNC FAILED"
        print(f" [{status_label}] One or more OMS-App locations reported errors.")
        print("=" * 60)
        return 1

    status_label = "DRY-RUN COMPLETE" if dry_run else "SYNC COMPLETE"
    print(f" [{status_label}] All checked OMS-App locations are synchronized.")
    print("=" * 60)
    return 0


def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    """Parse CLI arguments for OMS-App synchronization."""
    parser = argparse.ArgumentParser(
        description="Synchronize OMS-App across local workspaces and GitHub origin/main."
    )
    parser.add_argument(
        "positional_message",
        nargs="?",
        default=None,
        help="Optional commit message (positional)",
    )
    parser.add_argument(
        "-m",
        "--message",
        dest="flag_message",
        default=None,
        help="Optional commit message",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Inspect branch, status, and ahead/behind counts without mutating repositories",
    )
    parser.add_argument(
        "--strict",
        action="store_true",
        help="Return exit code 1 if any configured clone directory is missing",
    )
    parser.add_argument(
        "--no-pause",
        action="store_true",
        help="Accepted for batch wrapper compatibility",
    )
    return parser.parse_args(argv)


def main(argv: Optional[List[str]] = None) -> int:
    """Entry point for CLI execution."""
    args = parse_args(argv)
    if args.flag_message is not None and args.positional_message is not None:
        print("[ARG ERROR] Provide commit message either positionally or with -m/--message, not both.")
        return 1
    msg = args.flag_message if args.flag_message is not None else args.positional_message
    return sync_all(commit_msg=msg, dry_run=args.dry_run, strict=args.strict)


if __name__ == "__main__":
    sys.exit(main())
