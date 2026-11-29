#!/usr/bin/env python3
"""Check that the anyway DB backups are actually being created.

For each dump bucket, finds the newest complete dump of each expected series and fails if it's
older than --max-age-days (default 32: backups run monthly, on the 1st, so a missed backup is
reported within ~3 days), or if there is none.

A dump is complete when all its files exist and are at least 1 KB (a gzipped empty file is a few
dozen bytes): a full dump is YYYY-MM-DD_anyway.pgdump.gz, a partial dump is
YYYY-MM-DD_anyway_partial.pgdump.gz together with YYYY-MM-DD_anyway_partial_schema.pgdump.gz.

Uses the AWS CLI, with credentials that can list the buckets (the db dumps reader users can).
Prints one line per bucket and exits with code 1 if any backup is missing or too old. With
--problems-file FILE, also appends each problem as a markdown list item to FILE.

Usage:
  bin/check_db_dumps.py
  bin/check_db_dumps.py --bucket dfc2-anyway-full-db-dumps:full
"""
import re
import sys
import json
import argparse
import datetime
import subprocess


# bucket name -> kind of dumps in it
BUCKETS = {
    'dfc-anyway-full-db-dumps': 'full',
    'dfc-anyway-partial-db-dumps': 'partial',
    'dfc2-anyway-full-db-dumps': 'full',
    'dfc2-anyway-partial-db-dumps': 'partial',
}
# kind -> files that make up one complete dump, after the YYYY-MM-DD_ date prefix
REQUIRED_FILES = {
    'full': ['anyway.pgdump.gz'],
    'partial': ['anyway_partial.pgdump.gz', 'anyway_partial_schema.pgdump.gz'],
}
DATED_KEY_RE = re.compile(r'^(\d{4}-\d{2}-\d{2})_(.+)$')
MIN_DUMP_SIZE = 1024


def list_objects(bucket):
    try:
        out = subprocess.run(
            ['aws', 's3api', 'list-objects-v2', '--bucket', bucket, '--output', 'json'],
            check=True, capture_output=True, text=True,
        ).stdout
    except subprocess.CalledProcessError as e:
        raise Exception(f'listing failed (exit code {e.returncode}): {(e.stderr or "").strip()}')
    return (json.loads(out).get('Contents') or []) if out.strip() else []


def newest_complete_dump(objects, required_files):
    files_by_date = {}
    for obj in objects:
        m = DATED_KEY_RE.match(obj['Key'])
        if not m or obj['Size'] < MIN_DUMP_SIZE:
            continue
        try:
            dump_date = datetime.date.fromisoformat(m[1])
        except ValueError:
            continue  # e.g. 2026-13-45_...: not a real date, ignore it
        files_by_date.setdefault(dump_date, set()).add(m[2])
    complete = [d for d, files in files_by_date.items() if set(required_files) <= files]
    return max(complete) if complete else None


def check_bucket(bucket, kind, today, max_age_days):
    """returns (ok, message)"""
    try:
        objects = list_objects(bucket)
    except Exception as e:
        return False, f'{bucket}: {e}'
    newest = newest_complete_dump(objects, REQUIRED_FILES[kind])
    if not newest:
        return False, f'{bucket}: no complete {kind} dump found'
    age = (today - newest).days
    if age > max_age_days:
        return False, f'{bucket}: newest complete {kind} dump is from {newest}, {age} days ago (max {max_age_days})'
    return True, f'{bucket}: newest complete {kind} dump is from {newest}, {age} days ago'


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--bucket', action='append', metavar='NAME:full|partial',
                        help='bucket to check and its kind (default: all dump buckets)')
    parser.add_argument('--max-age-days', type=int, default=32)
    parser.add_argument('--problems-file', help='file to append the problems to (one markdown list item each)')
    args = parser.parse_args()
    buckets = dict(b.split(':', 1) for b in args.bucket) if args.bucket else BUCKETS
    for kind in buckets.values():
        if kind not in REQUIRED_FILES:
            parser.error(f'unknown kind: {kind} (expected one of {", ".join(REQUIRED_FILES)})')
    today = datetime.date.today()
    problems = []
    for bucket, kind in buckets.items():
        ok, message = check_bucket(bucket, kind, today, args.max_age_days)
        print(f'{"OK     " if ok else "PROBLEM"} {message}')
        if not ok:
            problems.append(f'- {message}')
    if args.problems_file and problems:
        with open(args.problems_file, 'a') as f:
            f.write('\n'.join(problems) + '\n')
    return 1 if problems else 0


if __name__ == '__main__':
    sys.exit(main())
