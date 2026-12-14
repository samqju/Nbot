"""Command-line entry point for the V6 observation service."""
from __future__ import annotations

import argparse
import logging
import sys

from .evidence import archive_evidence_database, restore_evidence_archive, verify_evidence_archive
from .runtime import check_health, checkpoint_database, load_config, network_preflight, preflight, restore_database, run_service, verify_database


def main() -> int:
    parser = argparse.ArgumentParser(prog="nbot", description="Nbot V6 public-data observation service")
    parser.add_argument("--config", default="/etc/nbot/config.toml", help="TOML or JSON configuration path")
    parser.add_argument("--health-file", default="/var/lib/nbot/health.json")
    parser.add_argument("--once", action="store_true", help="run one observation cycle and exit")
    parser.add_argument("--check", action="store_true", help="check the latest service heartbeat")
    parser.add_argument("--verify-db", action="store_true", help="verify the configured SQLite database")
    parser.add_argument("--checkpoint-db", action="store_true", help="verify evidence then safely checkpoint the SQLite WAL without deleting records")
    parser.add_argument("--archive-evidence", help="append new evidence records to a verifiable archive directory")
    parser.add_argument("--verify-archive", help="verify all evidence archive segments in a directory")
    parser.add_argument("--restore-archive", help="restore a verified evidence archive to a new SQLite database")
    parser.add_argument("--restore-archive-to", help="new database path for --restore-archive; existing files are never overwritten")
    parser.add_argument("--preflight", action="store_true", help="validate config and evidence integrity without network access")
    parser.add_argument("--network-preflight", action="store_true", help="verify public Binance futures REST access without placing orders")
    parser.add_argument("--restore-db", help="verified backup SQLite file to restore to a new destination")
    parser.add_argument("--restore-to", help="new destination path for --restore-db; existing files are never overwritten")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    if args.check:
        ok, message = check_health(args.health_file)
        print(message)
        return 0 if ok else 1
    if args.preflight:
        ok, message = preflight(args.config)
        print(message)
        return 0 if ok else 1
    if args.network_preflight:
        ok, message = network_preflight(args.config)
        print(message)
        return 0 if ok else 1
    if args.verify_archive:
        ok, message = verify_evidence_archive(args.verify_archive)
        print(message)
        return 0 if ok else 1
    if args.restore_archive:
        if not args.restore_archive_to:
            parser.error("--restore-archive-to is required with --restore-archive")
        ok, message = restore_evidence_archive(args.restore_archive, args.restore_archive_to)
        print(message)
        return 0 if ok else 1
    if args.restore_archive_to:
        parser.error("--restore-archive-to requires --restore-archive")
    if args.archive_evidence:
        try:
            config = load_config(args.config)
        except Exception as exc:
            print(f"configuration error: {exc}", file=sys.stderr)
            return 2
        ok, message = archive_evidence_database(config.storage.sqlite_path, args.archive_evidence)
        print(message)
        return 0 if ok else 1
    if args.restore_db:
        if not args.restore_to:
            parser.error("--restore-to is required with --restore-db")
        ok, message = restore_database(args.restore_db, args.restore_to)
        print(message)
        return 0 if ok else 1
    if args.restore_to:
        parser.error("--restore-to requires --restore-db")
    if args.checkpoint_db:
        try:
            config = load_config(args.config)
        except Exception as exc:
            print(f"configuration error: {exc}", file=sys.stderr)
            return 2
        ok, message = checkpoint_database(config.storage.sqlite_path)
        print(message)
        return 0 if ok else 1
    if args.verify_db:
        try:
            config = load_config(args.config)
        except Exception as exc:
            print(f"configuration error: {exc}", file=sys.stderr)
            return 2
        ok, message = verify_database(config.storage.sqlite_path)
        print(message)
        return 0 if ok else 1
    try:
        return run_service(args.config, args.health_file, once=args.once)
    except Exception:
        logging.exception("Nbot startup failed")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
