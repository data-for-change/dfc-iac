#!/usr/bin/env python3
"""One-time cleanup: keep only one DB dump per month in the anyway DB dump buckets.

DB dumps used to be created daily. Now that they are created monthly (and S3 lifecycle
rules expire dumps older than 1 year), this script removes the extra daily dumps.

Dump keys look like YYYY-MM-DD_<series>, e.g.:
  2026-11-01_anyway.pgdump.gz                  (full dump)
  2026-11-01_anyway_partial.pgdump.gz          (partial dump...)
  2026-11-01_anyway_partial_schema.pgdump.gz   (...and its matching schema dump)
  2026-11-01_testing_anyway_partial.pgdump.gz  (a different series, with a file prefix)

Each series is handled separately. A partial dump and its _partial_schema dump are one series,
and a date only counts as complete for that series if all its parts exist and are non-empty
(at least MIN_DUMP_SIZE bytes - a gzipped empty file is still a few dozen bytes).
For each bucket, series and month, the script keeps the earliest complete date and deletes the
other dates. If no date that month is complete, it keeps the date with the most non-empty parts
(preferring one with a non-empty main part, then the earliest); if every date that month is
empty, it keeps the whole month. Either way it prints a warning.

It never touches:
  - files whose names don't start with a YYYY-MM-DD_ date
  - dumps from the last --keep-recent-days days (default 30, minimum 1)

On a versioned bucket, deleting only adds delete markers; the space is freed once the
noncurrent-version lifecycle rule (modules/anyway/aws_s3_buckets.tf) removes the old versions.

Uses the AWS CLI, with credentials that can list and delete objects in the buckets.

Usage:
  bin/thin_db_dumps.py                 # dry run: print what would be kept / deleted
  bin/thin_db_dumps.py --verbose       # dry run, listing every file
  bin/thin_db_dumps.py --delete        # really delete
  bin/thin_db_dumps.py --bucket NAME   # only one bucket (can be repeated)
"""
import os
import re
import sys
import json
import argparse
import datetime
import tempfile
import subprocess


BUCKETS = [
    'dfc-anyway-full-db-dumps',
    'dfc-anyway-partial-db-dumps',
    'dfc2-anyway-full-db-dumps',
    'dfc2-anyway-partial-db-dumps',
]
DATED_KEY_RE = re.compile(r'^(\d{4})-(\d{2})-(\d{2})_(.+)$')
SCHEMA_PART = '_partial_schema.'
PARTIAL_PART = '_partial.'
DELETE_BATCH_SIZE = 1000
MIN_DUMP_SIZE = 1024


class AwsError(Exception):
    pass


def aws(*args):
    try:
        return subprocess.run(
            ['aws', *args, '--output', 'json'],
            check=True, capture_output=True, text=True,
        ).stdout
    except subprocess.CalledProcessError as e:
        raise AwsError(f'aws {" ".join(args[:2])} failed (exit code {e.returncode}): {(e.stderr or "").strip()}')


def list_objects(bucket):
    # the AWS CLI paginates list-objects-v2 automatically and returns one merged result
    out = aws('s3api', 'list-objects-v2', '--bucket', bucket)
    return (json.loads(out).get('Contents') or []) if out.strip() else []


def get_versioning_status(bucket):
    out = aws('s3api', 'get-bucket-versioning', '--bucket', bucket)
    return (json.loads(out).get('Status') or 'Disabled') if out.strip() else 'Disabled'


def parse_key(key):
    """returns (date, series, part) for a dated dump key, or None for any other key

    series groups a partial dump with its _partial_schema dump, part tells them apart"""
    m = DATED_KEY_RE.match(key)
    if not m:
        return None
    try:
        dump_date = datetime.date(int(m[1]), int(m[2]), int(m[3]))
    except ValueError:
        return None
    name = m[4]
    if SCHEMA_PART in name:
        return dump_date, name.replace(SCHEMA_PART, PARTIAL_PART, 1), 'schema'
    return dump_date, name, 'main'


def plan_bucket(bucket, cutoff_date):
    # series -> month -> date -> list of objects
    tree = {}
    series_parts = {}
    for obj in list_objects(bucket):
        parsed = parse_key(obj['Key'])
        if not parsed:
            continue
        dump_date, series, part = parsed
        obj['_part'] = part
        tree.setdefault(series, {}).setdefault((dump_date.year, dump_date.month), {}).setdefault(dump_date, []).append(obj)
        series_parts.setdefault(series, set()).add(part)
    keep, delete, warnings, summary = [], [], [], []
    for series, months in sorted(tree.items()):
        expected_parts = series_parts[series]
        incomplete_months, whole_months = [], []
        for month, dates in sorted(months.items()):
            month_str = f'{month[0]}-{month[1]:02d}'

            def good_parts(dump_date):
                return {o['_part'] for o in dates[dump_date] if o['Size'] >= MIN_DUMP_SIZE}

            complete_dates = [d for d in sorted(dates) if good_parts(d) == expected_parts]
            if complete_dates:
                keep_dates = {complete_dates[0]}
            else:
                # no complete dump this month: keep the best one, never an all-empty one
                best = max(sorted(dates), key=lambda d: (len(good_parts(d)), 'main' in good_parts(d), -d.toordinal()))
                if good_parts(best):
                    keep_dates = {best}
                    incomplete_months.append(f'{month_str} (kept {best})')
                else:
                    keep_dates = set(dates)
                    whole_months.append(month_str)
            for dump_date, objs in dates.items():
                if dump_date in keep_dates or dump_date >= cutoff_date:
                    keep.extend(objs)
                else:
                    delete.extend(objs)
        summary.append(f'{series}: {len(months)} months')
        if incomplete_months:
            warnings.append(f'{series}: no complete dump in {len(incomplete_months)} months, kept the most complete '
                            f'one: {", ".join(incomplete_months)}')
        if whole_months:
            warnings.append(f'{series}: only empty dumps in {len(whole_months)} months, kept all of them: '
                            f'{", ".join(whole_months)}')
    return keep, delete, warnings, summary


def delete_objects(bucket, objs):
    for i in range(0, len(objs), DELETE_BATCH_SIZE):
        batch_objs = objs[i:i + DELETE_BATCH_SIZE]
        batch = {'Objects': [{'Key': o['Key']} for o in batch_objs], 'Quiet': True}
        with tempfile.NamedTemporaryFile('w', suffix='.json', delete=False) as f:
            json.dump(batch, f)
            batch_file = f.name
        try:
            out = aws('s3api', 'delete-objects', '--bucket', bucket, '--delete', f'file://{batch_file}')
        except AwsError as e:
            raise AwsError(f'delete batch {i // DELETE_BATCH_SIZE + 1} '
                           f'({batch_objs[0]["Key"]} .. {batch_objs[-1]["Key"]}): {e}')
        finally:
            os.unlink(batch_file)
        errors = (json.loads(out).get('Errors') or []) if out.strip() else []
        for e in errors:
            print(f'  ERROR deleting {e.get("Key")}: {e.get("Code")} {e.get("Message")}')
        if errors:
            raise Exception(f'failed to delete {len(errors)} objects from {bucket} '
                            f'in batch {i // DELETE_BATCH_SIZE + 1}')
        print(f'  deleted batch {i // DELETE_BATCH_SIZE + 1}: {len(batch_objs)} files')


def human_size(num_bytes):
    return f'{num_bytes / 1024 ** 3:.1f} GB'


def positive_int(value):
    value = int(value)
    if value < 1:
        raise argparse.ArgumentTypeError('must be at least 1')
    return value


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--delete', action='store_true', help='really delete (default is a dry run)')
    parser.add_argument('--bucket', action='append', help='bucket to process (default: all dump buckets)')
    parser.add_argument('--keep-recent-days', type=positive_int, default=30,
                        help='never delete dumps from the last N days (default 30, minimum 1)')
    parser.add_argument('--verbose', action='store_true', help='list every kept / deleted file')
    args = parser.parse_args()
    cutoff_date = datetime.date.today() - datetime.timedelta(days=args.keep_recent_days)
    print(f'{"DELETING" if args.delete else "DRY RUN"}: keeping 1 complete dump per series per month, '
          f'and everything from {cutoff_date} onwards')
    total_deleted_bytes = 0
    for bucket in args.bucket or BUCKETS:
        versioning = get_versioning_status(bucket)
        keep, delete, warnings, summary = plan_bucket(bucket, cutoff_date)
        deleted_bytes = sum(o['Size'] for o in delete)
        total_deleted_bytes += deleted_bytes
        print(f'\n{bucket} (versioning: {versioning}): keep {len(keep)} files ({human_size(sum(o["Size"] for o in keep))}), '
              f'delete {len(delete)} files ({human_size(deleted_bytes)})')
        if versioning != 'Disabled':
            print('  NOTE: versioned bucket - deleted files stay as noncurrent versions (still billed) '
                  'until the noncurrent-version lifecycle rule removes them')
        for line in summary:
            print(f'  series {line}')
        for line in warnings:
            print(f'  WARNING: {line}')
        if args.verbose:
            for o in sorted(keep, key=lambda o: o['Key']):
                print(f'  keep   {o["Key"]}')
            for o in sorted(delete, key=lambda o: o['Key']):
                print(f'  delete {o["Key"]}')
        if args.delete and delete:
            delete_objects(bucket, delete)
            print(f'  deleted {len(delete)} files')
    print(f'\nTotal {"deleted" if args.delete else "to delete"}: {human_size(total_deleted_bytes)}')
    if not args.delete:
        print('Dry run only, run again with --delete to really delete')


if __name__ == '__main__':
    try:
        sys.exit(main())
    except AwsError as e:
        print(f'\nERROR: {e}')
        sys.exit(1)
