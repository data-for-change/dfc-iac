#!/usr/bin/env python3
"""Check that the public sites respond. Replaces the Route53 health checks (and also covers safety-data).

Each URL is tried up to --attempts times, --retry-delay seconds apart, and only counts as down
if every attempt fails (a non 2xx/3xx response, a timeout or a connection error). The URLs are
checked in parallel (one thread each), so with the defaults the whole check takes at most about
4*15 + 3*30 = 150s even if every site hangs.

Prints one line per URL and exits with code 1 if any URL is down. With --github-output FILE,
also writes `down=<markdown list of down URLs>` for the GitHub Actions workflow.

Usage:
  bin/check_uptime.py
  bin/check_uptime.py --url https://example.com/ --attempts 1
"""
import sys
import time
import argparse
import concurrent.futures
import urllib.request
import urllib.error


# Every public hostname that's served today, grouped by the server that serves it.
# When a service moves or the dfc server is shut down (docs/DECOMMISSION_DFC.md), update this list.
URLS = [
    # dfc2: the live anyway site and safety-data, under their public and their dfc2 names
    'https://anyway.co.il/',
    'https://www.anyway.co.il/',
    'https://www.dfc2.anyway.co.il/',
    'https://safety-data.anyway.co.il/',
    'https://safety-data.dfc2.anyway.co.il/',
    'https://airflow.dfc2.anyway.co.il/health',
    'https://reports.dfc2.anyway.co.il/',
    # dfc
    'https://airflow.anyway.co.il/health',
    'https://reports.anyway.co.il/',
    'https://www.oway.org.il/',  # dfc's traefik redirects it to anyway.co.il (dfc2)
    'https://vault.dataforchange.org.il/v1/sys/health',  # 200 only when unsealed and active
    'https://redash.dataforchange.org.il/ping',
]


def check_once(url, timeout):
    req = urllib.request.Request(url, headers={'User-Agent': 'dfc-uptime-check'})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as res:
            # urlopen follows redirects, so a 3xx ends up as the final page's status
            return 200 <= res.status < 400, f'HTTP {res.status}'
    except urllib.error.HTTPError as e:
        return False, f'HTTP {e.code}'
    except Exception as e:
        return False, f'{type(e).__name__}: {e}'


def check(url, attempts, retry_delay, timeout):
    result = ''
    for attempt in range(1, attempts + 1):
        ok, result = check_once(url, timeout)
        if ok:
            return True, result
        if attempt < attempts:
            time.sleep(retry_delay)
    return False, f'{result} ({attempts} attempts)'


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--url', action='append', help='URL to check (default: the production sites)')
    parser.add_argument('--attempts', type=int, default=4)
    parser.add_argument('--retry-delay', type=int, default=30)
    parser.add_argument('--timeout', type=int, default=15)
    parser.add_argument('--github-output', help='file to write the GitHub Actions step output to')
    args = parser.parse_args()
    urls = args.url or URLS
    with concurrent.futures.ThreadPoolExecutor(max_workers=len(urls)) as pool:
        results = list(pool.map(lambda url: check(url, args.attempts, args.retry_delay, args.timeout), urls))
    down = []
    for url, (ok, result) in zip(urls, results):
        print(f'{"UP  " if ok else "DOWN"} {url}: {result}')
        if not ok:
            down.append(f'- {url}: {result}')
    if args.github_output:
        with open(args.github_output, 'a') as f:
            f.write('down<<EOF\n' + '\n'.join(down) + '\nEOF\n')
    return 1 if down else 0


if __name__ == '__main__':
    sys.exit(main())
