#!/usr/bin/env python3
"""One-time cleanup: keep only one DB dump per month in the anyway DB dump buckets.

DB dumps used to be created daily. Now that they are created monthly (and S3 lifecycle
rules expire dumps older than 1 year), this script removes the extra daily dumps.

For each bucket and each month, it keeps every file from the earliest dump date of that
month (so a partial dump keeps its matching _partial_schema file) and deletes the other
dated dumps of that month. It never touches:
  - files whose names don't start with a YYYY-MM-DD_ date
  - dumps from the last --keep-recent-days days (default 30)

Uses the AWS CLI, with credentials that can list and delete objects in the buckets.

Usage:
  bin/thin_db_dumps.py                 # dry run: print what would be kept / deleted
  bin/thin_db_dumps.py --delete        # really delete
  bin/thin_db_dumps.py --bucket NAME   # only one bucket (can be repeated)
"""
import re
import sys
import json
import argparse
import datetime
import subprocess


BUCKETS = [
    'dfc-anyway-full-db-dumps',
    'dfc-anyway-partial-db-dumps',
    'dfc2-anyway-full-db-dumps',
    'dfc2-anyway-partial-db-dumps',
]
DATED_KEY_RE = re.compile(r'^(\d{4})-(\d{2})-(\d{2})_')


def aws(*args, input_data=None):
    return subprocess.run(
        ['aws', *args, '--output', 'json'],
        check=True, capture_output=True, text=True, input=input_data,
    ).stdout


def list_objects(bucket):
    # the AWS CLI paginates list-objects-v2 automatically
    out = aws('s3api', 'list-objects-v2', '--bucket', bucket)
    return json.loads(out).get('Contents', []) if out.strip() else []


def plan_bucket(bucket, cutoff_date):
    by_month = {}
    for obj in list_objects(bucket):
        m = DATED_KEY_RE.match(obj['Key'])
        if not m:
            continue
        try:
            dump_date = datetime.date(int(m[1]), int(m[2]), int(m[3]))
        except ValueError:
            continue
        by_month.setdefault((dump_date.year, dump_date.month), []).append((dump_date, obj))
    keep, delete = [], []
    for month, items in sorted(by_month.items()):
        keep_date = min(d for d, _ in items)
        for dump_date, obj in items:
            if dump_date == keep_date or dump_date >= cutoff_date:
                keep.append(obj)
            else:
                delete.append(obj)
    return keep, delete


def delete_objects(bucket, objs):
    for i in range(0, len(objs), 1000):
        batch = {'Objects': [{'Key': o['Key']} for o in objs[i:i + 1000]], 'Quiet': True}
        out = aws('s3api', 'delete-objects', '--bucket', bucket, '--delete', json.dumps(batch))
        errors = json.loads(out).get('Errors', []) if out.strip() else []
        for e in errors:
            print(f'  ERROR deleting {e.get("Key")}: {e.get("Code")} {e.get("Message")}')
        if errors:
            raise Exception(f'failed to delete {len(errors)} objects from {bucket}')


def human_size(num_bytes):
    return f'{num_bytes / 1024 ** 3:.1f} GB'


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--delete', action='store_true', help='really delete (default is a dry run)')
    parser.add_argument('--bucket', action='append', help='bucket to process (default: all dump buckets)')
    parser.add_argument('--keep-recent-days', type=int, default=30)
    parser.add_argument('--verbose', action='store_true', help='list every kept / deleted file')
    args = parser.parse_args()
    cutoff_date = datetime.date.today() - datetime.timedelta(days=args.keep_recent_days)
    print(f'{"DELETING" if args.delete else "DRY RUN"}: keeping 1 dump date per month, '
          f'and everything from {cutoff_date} onwards')
    total_deleted_bytes = 0
    for bucket in args.bucket or BUCKETS:
        keep, delete = plan_bucket(bucket, cutoff_date)
        deleted_bytes = sum(o['Size'] for o in delete)
        total_deleted_bytes += deleted_bytes
        print(f'\n{bucket}: keep {len(keep)} files ({human_size(sum(o["Size"] for o in keep))}), '
              f'delete {len(delete)} files ({human_size(deleted_bytes)})')
        if args.verbose:
            for o in keep:
                print(f'  keep   {o["Key"]}')
            for o in delete:
                print(f'  delete {o["Key"]}')
        if args.delete and delete:
            delete_objects(bucket, delete)
            print(f'  deleted {len(delete)} files')
    print(f'\nTotal {"deleted" if args.delete else "to delete"}: {human_size(total_deleted_bytes)}')
    if not args.delete:
        print('Dry run only, run again with --delete to really delete')


if __name__ == '__main__':
    sys.exit(main())
