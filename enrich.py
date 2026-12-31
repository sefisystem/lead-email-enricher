#!/usr/bin/env python3
"""lead-email-enricher: name-based email discovery over SSH SMTP probes.

Examples
--------
    python enrich.py leads.csv --out results/
    python enrich.py leads.csv --dry-run
    python enrich.py --check
    python enrich.py leads.csv --transport local
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime
from pathlib import Path
from typing import Optional

from src.config import Config, ConfigError, parse_session_spec
from src.leads import LeadFileError
from src.pipeline import PipelineError, run_pipeline
from src.rerun import (
    RerunError,
    build_manifest_rerun,
    build_rerun_leads,
    write_rerun_report,
)
from src.transport import build_transport

VERSION = "1.0.0"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="enrich.py",
        description=(
            "Find and verify owner email addresses by generating name-based "
            "candidates and probing them over SMTP from a VPS."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "The tool never sends the SMTP DATA command, so no email is delivered.\n"
            "Use a throwaway probe domain for HELO/MAIL FROM, never an outreach domain."
        ),
    )
    parser.add_argument("input", nargs="?", help="Input leads CSV or JSONL file")
    parser.add_argument("--out", "-o", default=None, help="Output directory (default: results)")
    parser.add_argument("--env", default=None, help="Path to a .env file to load")
    parser.add_argument("--limit", type=int, default=None, help="Process only the first N leads")
    parser.add_argument("--domain", default=None, help="Only process leads resolving to this domain")

    transport = parser.add_argument_group("transport")
    transport.add_argument("--transport", choices=["ssh", "local"], default=None)
    transport.add_argument("--ssh-host", default=None, help="VPS hostname or IP")
    transport.add_argument("--ssh-port", type=int, default=None, help="SSH port (default 22)")
    transport.add_argument("--ssh-user", default=None, help="SSH username")
    transport.add_argument("--ssh-key", default=None, help="Path to SSH private key")
    transport.add_argument(
        "--ssh-password",
        default=None,
        help="SSH password (prefer VPS_SSH_PASSWORD in .env; visible in process list)",
    )
    transport.add_argument("--remote-python", default=None, help="Python binary on the VPS")
    transport.add_argument(
        "--strict-host-key",
        action="store_true",
        default=None,
        help="Reject unknown SSH host keys instead of auto-adding them",
    )

    smtp = parser.add_argument_group("SMTP")
    smtp.add_argument("--port", type=int, default=None, help="SMTP port (default 25)")
    smtp.add_argument("--timeout", type=float, default=None, help="SMTP socket timeout in seconds")
    smtp.add_argument("--helo", default=None, help="EHLO/HELO hostname, e.g. verifier.example.com")
    smtp.add_argument("--mail-from", default=None, help="MAIL FROM probe address")
    smtp.add_argument(
        "--probe-catchall",
        action="store_true",
        default=None,
        help="Still probe candidates on catch-all domains (they will all be accepted)",
    )
    smtp.add_argument(
        "--skip-port25-check",
        action="store_true",
        default=None,
        help="Continue even if the VPS cannot reach port 25",
    )
    smtp.add_argument(
        "--port25-check-host",
        default=None,
        help="Host used for the port 25 connectivity check",
    )
    smtp.add_argument(
        "--port25-check-port", type=int, default=None, help="Port for the connectivity check"
    )

    pacing = parser.add_argument_group("pacing")
    pacing.add_argument("--concurrency", type=int, default=None, help="Domains processed in parallel")
    pacing.add_argument(
        "--delay-seconds",
        "--delay",
        type=float,
        default=None,
        dest="delay_seconds",
        help="Base seconds between every SMTP handshake attempt (default 6; 0 = no delay)",
    )
    pacing.add_argument(
        "--delay-jitter-seconds",
        "--jitter",
        type=float,
        default=None,
        dest="delay_jitter_seconds",
        help="Random 0..N extra seconds added to each delay (default 2)",
    )
    pacing.add_argument(
        "--max-rcpt-per-session",
        type=int,
        default=None,
        help="Reconnect after this many RCPT commands",
    )
    pacing.add_argument(
        "--max-seconds-per-domain",
        type=int,
        default=None,
        help="Time budget per domain",
    )
    pacing.add_argument(
        "--greylist-retry-seconds",
        type=float,
        default=None,
        help="Wait this long and retry a greylisted (4xx) candidate once (0 = off)",
    )
    pacing.add_argument(
        "--session",
        default=None,
        metavar="K/N",
        help="Process only session K of N equal slices of the domain list (e.g. 2/5)",
    )
    pacing.add_argument("--mx-timeout", type=float, default=None, help="DNS MX timeout")
    pacing.add_argument("--max-mx-hosts", type=int, default=None, help="MX hosts to try per domain")

    behaviour = parser.add_argument_group("behaviour")
    behaviour.add_argument(
        "--dry-run",
        action="store_true",
        default=False,
        help="Resolve domains and generate candidates without SMTP",
    )
    behaviour.add_argument(
        "--check",
        action="store_true",
        default=False,
        help="Test SSH, remote Python, and port 25, then exit",
    )
    resume_group = behaviour.add_mutually_exclusive_group()
    resume_group.add_argument(
        "--resume",
        action="store_true",
        default=None,
        help="Require an existing state file and resume it",
    )
    resume_group.add_argument(
        "--no-resume",
        action="store_true",
        default=False,
        help="Ignore any existing state and start fresh",
    )
    behaviour.add_argument(
        "--retry-failed",
        action="store_true",
        default=False,
        help="On resume, retry blocked/temp_fail/timeout/error leads",
    )
    behaviour.add_argument("--verbose", "-v", action="store_true", default=False)
    behaviour.add_argument("--version", action="version", version="%(prog)s " + VERSION)
    behaviour.add_argument(
        "--rerun-from",
        default=None,
        metavar="STATE_JSON",
        help=(
            "Separate rerun mode: select leads whose status in this prior state "
            "equals --rerun-status and probe only candidates not already in any "
            "prior attempts. Use a fresh --out directory."
        ),
    )
    behaviour.add_argument(
        "--rerun-manifest",
        default=None,
        metavar="MANIFEST_JSON",
        help=(
            "Separate combined rerun mode: JSON manifest listing source inputs "
            "and their prior states. Selects leads with --rerun-status, filters "
            "candidates against attempts from every source, and probes each new "
            "domain/address at most once. Use a fresh --out directory."
        ),
    )
    behaviour.add_argument(
        "--rerun-status",
        default=None,
        help="Prior status selected by rerun mode (default: not_found or manifest status)",
    )
    return parser


def apply_args(config: Config, args: argparse.Namespace) -> None:
    direct = {
        "ssh_host": args.ssh_host,
        "ssh_port": args.ssh_port,
        "ssh_user": args.ssh_user,
        "ssh_key": args.ssh_key,
        "ssh_password": args.ssh_password,
        "remote_python": args.remote_python,
        "smtp_port": args.port,
        "smtp_timeout": args.timeout,
        "helo_hostname": args.helo,
        "mail_from": args.mail_from,
        "concurrency": args.concurrency,
        "delay_seconds": args.delay_seconds,
        "delay_jitter_seconds": args.delay_jitter_seconds,
        "max_rcpt_per_session": args.max_rcpt_per_session,
        "max_seconds_per_domain": args.max_seconds_per_domain,
        "greylist_retry_seconds": args.greylist_retry_seconds,
        "mx_timeout": args.mx_timeout,
        "max_mx_hosts": args.max_mx_hosts,
        "port25_check_host": args.port25_check_host,
        "port25_check_port": args.port25_check_port,
        "out_dir": args.out,
    }
    for attribute, value in direct.items():
        if value is not None:
            setattr(config, attribute, value)

    if args.session is not None:
        config.session_index, config.session_count = parse_session_spec(args.session)

    if args.transport is not None:
        config.transport = args.transport
    if args.strict_host_key is not None:
        config.ssh_strict_host_key = bool(args.strict_host_key)
    if args.probe_catchall is not None:
        config.probe_catchall = bool(args.probe_catchall)
    if args.skip_port25_check is not None:
        config.skip_port25_check = bool(args.skip_port25_check)
    if args.dry_run:
        config.dry_run = True
    if args.resume:
        config.resume = True
    if args.no_resume:
        config.resume = False
    config.retry_failed = bool(args.retry_failed)
    config.verbose = bool(args.verbose)


def load_env_file(path: str) -> None:
    env_path = Path(path)
    if not env_path.exists():
        raise ConfigError(".env file not found: %s" % path)
    try:
        from dotenv import load_dotenv
    except ImportError:
        # Minimal fallback parser: KEY=VALUE, ignores comments and quotes.
        for line in env_path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key = key.strip()
            value = value.strip().strip("\"'")
            if key and key not in os.environ:
                os.environ[key] = value
        return
    load_dotenv(env_path, override=False)


def find_default_env() -> Optional[str]:
    """Return a .env file from the current directory or the project folder."""
    candidates = [
        Path.cwd() / ".env",
        Path(__file__).resolve().parent / ".env",
    ]
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    return None


def main(argv=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        env_path = args.env or find_default_env()
        if env_path:
            load_env_file(env_path)
            if args.verbose:
                print("[env] %s" % env_path)

        config = Config.from_env()
        apply_args(config, args)
        config.derive_defaults()

        if args.check:
            config.validate(require_smtp=False)
            transport = build_transport(config)
            try:
                info = transport.check()
            finally:
                transport.close()
            print(json.dumps(info, indent=2, ensure_ascii=False))
            return 0 if info.get("ok") else 1

        if args.rerun_from and args.rerun_manifest:
            parser.error("use only one of --rerun-from and --rerun-manifest")
        if not args.input and not args.rerun_manifest:
            parser.error(
                "input file is required unless --check or --rerun-manifest is used"
            )

        config.validate()
        if args.rerun_manifest:
            if args.limit:
                raise RerunError("--limit is not supported with --rerun-manifest")
            manifest_rerun = build_manifest_rerun(
                args.rerun_manifest,
                prior_status=args.rerun_status,
                domain_filter=args.domain,
            )
            selected = manifest_rerun.selected
            report = manifest_rerun.report
            status_label = manifest_rerun.prior_status
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            out_dir = Path(config.out_dir)
            report_path = out_dir / (
                "%s_rerun_%s_%s.csv"
                % (Path(args.rerun_manifest).stem, status_label, stamp)
            )
            write_rerun_report(report_path, report)
            new_total = sum(len(lead.candidates) for lead in selected)
            per_source = {}
            for row in report:
                label = row["source_list"] or "-"
                bucket = per_source.setdefault(label, [0, 0, 0])
                bucket[0] += 1
                if row["selected"] == "yes":
                    bucket[1] += 1
                    bucket[2] += row["new_candidates"]
            print(
                "[rerun] manifest %s: %d prior %s lead(s), %d with untried candidates, "
                "%d untried candidate(s); report: %s"
                % (
                    args.rerun_manifest,
                    len(report),
                    status_label,
                    len(selected),
                    new_total,
                    report_path,
                )
            )
            for label, (total, chosen, candidates) in per_source.items():
                print(
                    "[rerun]   %-24s prior=%d selected=%d candidates=%d"
                    % (label, total, chosen, candidates)
                )
            if not selected:
                print("[rerun] nothing new to probe")
                return 0
            run_pipeline(
                config,
                str(manifest_rerun.combined_input_path),
                leads=selected,
                summary_extra={
                    "rerun_from": str(Path(args.rerun_manifest).resolve()),
                    "rerun_status": status_label,
                    "rerun_report": str(report_path),
                    "rerun_leads_in_prior_status": len(report),
                    "rerun_leads_selected": len(selected),
                    "rerun_untried_candidates": new_total,
                    "rerun_sources": manifest_rerun.sources,
                    "rerun_attempted_states": manifest_rerun.attempted_states,
                },
            )
            return 0
        if args.rerun_from:
            status_label = args.rerun_status or "not_found"
            selected, report = build_rerun_leads(
                args.input,
                args.rerun_from,
                prior_status=status_label,
                limit=args.limit,
                domain_filter=args.domain,
            )
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            out_dir = Path(config.out_dir)
            report_path = out_dir / (
                "%s_rerun_%s_%s.csv" % (Path(args.input).stem, status_label, stamp)
            )
            write_rerun_report(report_path, report)
            new_total = sum(row["new_candidates"] for row in report)
            print(
                "[rerun] prior %s: %d %s lead(s), %d with untried candidates, "
                "%d untried candidate(s); report: %s"
                % (
                    args.rerun_from,
                    len(report),
                    status_label,
                    len(selected),
                    new_total,
                    report_path,
                )
            )
            if not selected:
                print("[rerun] nothing new to probe")
                return 0
            run_pipeline(
                config,
                args.input,
                leads=selected,
                summary_extra={
                    "rerun_from": str(Path(args.rerun_from).resolve()),
                    "rerun_status": status_label,
                    "rerun_report": str(report_path),
                    "rerun_leads_in_prior_status": len(report),
                    "rerun_leads_selected": len(selected),
                    "rerun_untried_candidates": new_total,
                },
            )
            return 0
        run_pipeline(
            config,
            args.input,
            limit=args.limit,
            domain_filter=args.domain,
        )
        return 0

    except ConfigError as exc:
        print("config error: %s" % exc, file=sys.stderr)
        return 2
    except LeadFileError as exc:
        print("input error: %s" % exc, file=sys.stderr)
        return 2
    except RerunError as exc:
        print("rerun error: %s" % exc, file=sys.stderr)
        return 2
    except PipelineError as exc:
        print("pipeline error: %s" % exc, file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\ninterrupted", file=sys.stderr)
        return 130
    except Exception as exc:  # noqa: BLE001
        if args.verbose:
            raise
        print("error: %s" % exc, file=sys.stderr)
        print("(run with --verbose for a traceback)", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
