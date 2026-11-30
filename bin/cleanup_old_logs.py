import os
import sys
import shutil
import datetime


# task logs (logs/dag_id=...): 60 days is enough to debug past runs
TTL_DAYS = 60
# logs/scheduler holds the scheduler's DAG-file parsing logs: rewritten every ~30 seconds, almost pure
# noise, and on dfc2 the biggest part of the Airflow logs (6.4 GB of 13 GB in 2026-11)
SCHEDULER_TTL_DAYS = 7
# (logs/dag_processor_manager needs nothing: Airflow rotates it at 100 MB and keeps 5 old copies)
LOG_PATH_PREFIXES = [
    'airflow:logs'
]


def delete_old_files(root_path, cutoff_date, dry_run=True):
    for root, dirs, files in os.walk(root_path, topdown=False):
        for name in files:
            file_path = os.path.join(root, name)
            try:
                mod_date = datetime.datetime.fromtimestamp(os.path.getmtime(file_path))
            except FileNotFoundError:
                mod_date = None
            if mod_date is not None and mod_date < cutoff_date:
                if dry_run:
                    print(f'remove: {file_path}')
                else:
                    try:
                        os.remove(file_path)
                    except:
                        print(f'WARNING: could not remove file {file_path}')
        if not os.listdir(root) and root != root_path:
            if dry_run:
                print(f'rmtree: {root}')
            else:
                try:
                    shutil.rmtree(root)
                except:
                    print(f'WARNING: could not remove directory {root}')


def find_log_paths_airflow_logs(root):
    if os.path.basename(root) == 'logs':
        parent = os.path.dirname(root)
        if os.path.exists(f'{parent}/airflow.cfg'):
            return True
    return False


def find_log_paths(root_path, log_path_prefixes):
    for root, dirs, files in os.walk(root_path):
        for log_path_prefix in log_path_prefixes:
            if log_path_prefix == 'airflow:logs':
                if find_log_paths_airflow_logs(root):
                    yield root
            else:
                if root.endswith(log_path_prefix):
                    yield root


def main(path, *args):
    dry_run = '--dry-run' in args
    now = datetime.datetime.now()
    cutoff_date = now - datetime.timedelta(days=TTL_DAYS)
    scheduler_cutoff_date = now - datetime.timedelta(days=SCHEDULER_TTL_DAYS)
    print(f'Cleaning up logs older than {cutoff_date}, scheduler logs older than {scheduler_cutoff_date}')
    for logs_path in find_log_paths(path, LOG_PATH_PREFIXES):
        print(f'Cleaning up logs in {logs_path}')
        scheduler_path = os.path.join(logs_path, 'scheduler')
        if os.path.isdir(scheduler_path):
            delete_old_files(scheduler_path, scheduler_cutoff_date, dry_run=dry_run)
        delete_old_files(logs_path, cutoff_date, dry_run=dry_run)


if __name__ == '__main__':
    main(*sys.argv[1:])
