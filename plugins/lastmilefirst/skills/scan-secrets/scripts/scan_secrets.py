#!/usr/bin/env python3
"""
CLI entry point for secret scanning.

Usage:
    python scan_secrets.py                      # Scan current repo
    python scan_secrets.py --all                # Scan all repos in workspace
    python scan_secrets.py --pre-commit         # Scan staged changes (for hook)
    python scan_secrets.py --pre-push           # Scan pushed commits, refs on stdin (for hook)
    python scan_secrets.py --audit              # Audit current repo hygiene
    python scan_secrets.py --audit --github     # Audit all public GitHub repos
    python scan_secrets.py --audit --github --deep  # ...plus per-call checks per repo
    python scan_secrets.py --audit --propose    # Audit plus an itemized list of changes
    python scan_secrets.py --audit --skip-pull-refs  # Audit without fetching pull request refs
    python scan_secrets.py --apply ID [ID ...]  # Apply exactly the named items, re-read
    python scan_secrets.py --install-hooks      # Install global pre-commit hook
    python scan_secrets.py --uninstall-hooks    # Remove pre-commit hook
    python scan_secrets.py --list-formats       # Show active format rules
    python scan_secrets.py --update-formats     # Refresh common formats from plugin
    python scan_secrets.py --add-format         # Interactive (handled by SKILL.md)
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

# Add script directory to path for local imports
sys.path.insert(0, str(Path(__file__).parent))


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Scan repositories for secrets and credentials",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
    python scan_secrets.py                    # Scan current repo
    python scan_secrets.py --all              # Scan all workspace repos
    python scan_secrets.py --audit            # Audit repo hygiene
    python scan_secrets.py --audit --github   # List all public repos
    python scan_secrets.py --audit --propose  # Itemized changes, nothing applied
    python scan_secrets.py --apply wiki-off   # Apply one named item, then re-read
    python scan_secrets.py --apply gitignore-patterns  # Add the secret-file ignore patterns
    python scan_secrets.py --install-hooks    # Install pre-commit hook
    python scan_secrets.py --list-formats     # Show format rules
        """,
    )

    # Scan modes
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--all",
        action="store_true",
        dest="scan_all",
        help="Scan all repos in workspace",
    )
    mode.add_argument(
        "--pre-commit",
        action="store_true",
        help="Scan staged changes only (for pre-commit hook)",
    )
    mode.add_argument(
        "--pre-push",
        action="store_true",
        help="Scan the commits being pushed; reads git's pre-push ref lines on stdin"
             " (for pre-push hook)",
    )
    mode.add_argument(
        "--audit",
        action="store_true",
        help="Audit repo hygiene (.gitignore, visibility, dangerous files)",
    )
    mode.add_argument(
        "--apply",
        nargs="*",
        metavar="ID",
        default=None,
        help="Apply exactly the named items (ids from --audit --propose): GitHub settings"
             " and local ones such as gitignore-patterns, then re-read each."
             " No ids: print the proposals and apply nothing",
    )
    mode.add_argument(
        "--install-hooks",
        action="store_true",
        help="Install global pre-commit and pre-push hooks for secret scanning",
    )
    mode.add_argument(
        "--uninstall-hooks",
        action="store_true",
        help="Remove the pre-commit and pre-push hooks",
    )
    mode.add_argument(
        "--hook-status",
        action="store_true",
        help="Check hook installation status",
    )
    mode.add_argument(
        "--list-formats",
        action="store_true",
        help="List all active secret format rules",
    )
    mode.add_argument(
        "--update-formats",
        action="store_true",
        help="Refresh common formats from plugin (preserves org formats)",
    )
    mode.add_argument(
        "--add-format",
        action="store_true",
        help="Add a custom org-specific format (interactive via Claude)",
    )

    # Audit sub-options
    parser.add_argument(
        "--github",
        action="store_true",
        help="With --audit: scan entire GitHub account for public repos",
    )
    parser.add_argument(
        "--deep",
        action="store_true",
        help="With --audit --github: per-call checks on every repo (about 8 calls per repo)",
    )
    parser.add_argument(
        "--propose",
        action="store_true",
        help="With --audit: add an itemized list of setting changes (applies nothing)",
    )
    parser.add_argument(
        "--skip-pull-refs",
        action="store_true",
        help="With --audit: do not fetch and scan a public repo's pull request refs",
    )
    parser.add_argument(
        "hook_args",
        nargs="*",
        help=argparse.SUPPRESS,  # With --pre-push: the remote name and URL git passes the hook
    )

    args = parser.parse_args()

    # Dispatch
    if args.install_hooks:
        from hook_installer import install_hooks
        print(install_hooks())
        return 0

    if args.uninstall_hooks:
        from hook_installer import uninstall_hooks
        print(uninstall_hooks())
        return 0

    if args.hook_status:
        from hook_installer import hook_status
        print(hook_status())
        return 0

    if args.list_formats:
        from format_loader import list_formats
        print(list_formats())
        return 0

    if args.update_formats:
        from format_loader import update_common_formats
        print(update_common_formats())
        return 0

    if args.add_format:
        from format_loader import get_org_formats_path
        path = get_org_formats_path()
        print(f"Org formats file: {path}")
        print("Claude will guide you through adding a custom format interactively.")
        print("(This mode is handled by the SKILL.md instructions)")
        return 0

    if args.apply is not None:
        from repo_auditor import apply_to_repo
        code, report = apply_to_repo(args.apply)
        print(report)
        return code

    if args.audit:
        if args.github:
            from repo_auditor import audit_github_account
            print(audit_github_account(deep=args.deep))
        else:
            from repo_auditor import audit_repo
            print(audit_repo(propose=args.propose, skip_pull_refs=args.skip_pull_refs))
        return 0

    if args.pre_commit:
        from scanner import scan_staged, update_scan_timestamp
        exit_code, report = scan_staged()
        if report:
            print(report, file=sys.stderr)
        return exit_code

    if args.pre_push:
        import scanner
        # git passes the pre-push hook `<remote name> <remote url>`.
        remote_url = args.hook_args[1] if len(args.hook_args) > 1 else None
        exit_code, report = scanner.scan_pushed(sys.stdin.read(), remote_url=remote_url)
        if report:
            print(report, file=sys.stderr)
        return exit_code

    if args.scan_all:
        from scanner import scan_workspace, update_scan_timestamp
        exit_code, report = scan_workspace()
        print(report)
        update_scan_timestamp(workspace=True)
        return exit_code

    # Default: scan current repo
    from scanner import scan_repo, update_scan_timestamp
    exit_code, report = scan_repo()
    print(report)
    update_scan_timestamp()
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
