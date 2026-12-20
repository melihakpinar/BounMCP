"""`bounmcp-ingest` command line entry point."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from bounmcp import db
from bounmcp.ingest.http import Blocked, RegClient
from bounmcp.ingest.parse_hss import parse_hss_pdf
from bounmcp.ingest.run import run_catalog_ingest, run_exam_ingest, run_schedule_ingest


def _log(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="bounmcp-ingest", description="Fill the BounMCP SQLite database.")
    p.add_argument("--db", default="data/boun.sqlite", help="SQLite file (default data/boun.sqlite)")
    p.add_argument("--snapshots", default="data/snapshots", help="raw response directory")
    p.add_argument("--interval", type=float, default=1.0, help="seconds between requests (default 1.0)")
    sub = p.add_subparsers(dest="command", required=True)

    s = sub.add_parser("schedule", help="sections, meetings and optionally quotas/prerequisites for one term")
    s.add_argument("--term", required=True, help="e.g. 2026/2027-1")
    s.add_argument("--depts", help="comma-separated short_name filter, e.g. CMPE,EE")
    s.add_argument("--quotas", action="store_true", help="also fetch quotasearch.asp per section")
    s.add_argument("--prereqs", action="store_true", help="also fetch prerequisitecheck.asp per course")

    c = sub.add_parser("catalog", help="course catalog from /backend/api/dersler")
    c.add_argument("--bolum-kod", type=int, help="restrict to one backend bolumKod")

    sub.add_parser("exams", help="final and excuse exam schedules of the current term, with rooms; run it after `schedule`")

    h = sub.add_parser("hss", help="HSS elective list from the PDF published on ogrenciler.bogazici.edu.tr")
    h.add_argument("--pdf", required=True, help="path to 'HSS Courses - Full List' PDF")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    Path(args.db).parent.mkdir(parents=True, exist_ok=True)
    conn = db.connect(args.db)
    if args.command == "hss":
        try:
            hss = parse_hss_pdf(args.pdf)
            db.replace_hss_list(conn, hss)
        finally:
            conn.close()
        _log(f"done: {len(hss.courses)} HSS courses (list dated {hss.list_date})")
        return 0
    client = RegClient(Path(args.snapshots), min_interval=args.interval)
    try:
        if args.command == "schedule":
            depts = {d.strip().upper() for d in args.depts.split(",")} if args.depts else None
            stats = run_schedule_ingest(
                client, conn, args.term, depts, with_quotas=args.quotas, with_prereqs=args.prereqs, log=_log
            )
            _log(f"done: {stats}")
        elif args.command == "exams":
            counts = run_exam_ingest(client, conn, log=_log)
            _log(f"done: {counts}")
            if "final" not in counts:
                return 1
        else:
            n = run_catalog_ingest(client, conn, args.bolum_kod, log=_log)
            _log(f"done: {n} catalog courses")
    except Blocked as e:
        _log(f"BLOCKED by server, stopping: {e}")
        return 2
    finally:
        client.close()
        conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
