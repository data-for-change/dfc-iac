# Monitoring: uptime + DB backups

Two GitHub Actions workflows replace the paid Route53 health checks. They're free, since this repo is public.

| Workflow | When | What | Alert |
|---|---|---|---|
| `monitor-uptime.yml` | every 5 minutes. GitHub's shortest schedule; runs can start a few minutes late. | every public hostname on both servers, the list is `URLS` in `bin/check_uptime.py`, checked in parallel, 4 tries 30 s apart | a GitHub issue labelled `monitor-uptime`, closed automatically on recovery |
| `monitor-db-backups.yml` | daily, 07:37 UTC | each of the 4 dump buckets: a complete dump at most 32 days old, and from the 3rd of the month a dump from the current month | a GitHub issue labelled `monitor-db-backups` |

**Who's notified:**
- the Slack alerts channel, subscribed with the GitHub app to issues with these 2 labels
- anyone watching the repo
- optionally, the users in the `MONITOR_ASSIGNEES` repository variable

**The issue is the alert.** The runs themselves don't fail, so there are no emails on every run.

**Keep `URLS` up to date** when a service moves, e.g. when dfc is shut down (`docs/DECOMMISSION_DFC.md`). Otherwise a permanent "Site down" issue opens.

**Planned maintenance:** pause **Monitor uptime** (Actions → Monitor uptime → ⋯ → Disable workflow), then enable it again afterwards.

**60 days without activity:** GitHub disables scheduled workflows after 60 days without repository activity. The image-update automations push to `main` about twice a week, which counts as activity. If GitHub emails about disabling them, re-enable them in Actions.

## After merging: first real run
1. Actions → **Monitor uptime** → Run workflow on `main`. It must pass. If it opens a "Site down" issue, check which URLs are listed: a URL that was never checked before may simply need fixing in `URLS`.
2. Actions → **Monitor DB backups** → Run workflow on `main`. It must pass. The log shows the newest dump date per bucket.
   - `could not read the dumps reader keys from Vault` means the Vault path needs fixing.
   - `listing failed (… InvalidAccessKeyId)` means the reader user's keys in Vault aren't the active ones. Rotate them with `vault/write_aws_access_keys.py`.

## Removing the old Route53 health checks (about a week later)
1. Check who was subscribed to the old alerts, and make sure they're in the Slack channel or watch this repo:
   ```bash
   aws sns list-subscriptions-by-topic --region eu-central-1 --topic-arn "$(aws sns list-topics --region eu-central-1 --query "Topics[?ends_with(TopicArn, ':anyway-healthchecks')].TopicArn" --output text)"
   ```
2. From an up-to-date `main`, with **Terraform 1.17.x** (the same version as CI, enforced by `required_version` in `main.tf`):
   ```bash
   git checkout main && git pull
   ```
   ```bash
   terraform version
   ```
   It must say `Terraform v1.17.x` (CI uses 1.17.2).
   ```bash
   terraform init -reconfigure "-backend-config=$(bin/get_backend_config.py)"
   ```
   ```bash
   eval "$(bin/get_secret_envvars.py)"
   ```
   ```bash
   terraform apply -target=module.anyway.aws_cloudwatch_metric_alarm.anyway_healthchecks -target=module.anyway.aws_route53_health_check.anyway -target=module.anyway.aws_sns_topic.anyway_healthchecks
   ```
   Type `yes` only if the plan says **`0 to add, 0 to change, 7 to destroy`**: 3 health checks, 3 alarms and 1 SNS topic.
   **Never run an untargeted `terraform apply`.** The full plan also contains 3 unrelated DKIM record changes.

## Measuring the servers (for #26, #28 and #29)
**1. Start the sampler on dfc2.** It runs in the background for 3 hours and writes to `~/mem-samples.txt` on the server. The `sleep 2` lets the background job detach before ssh closes.
```bash
bin/apps-dfc2.py ssh 'nohup bash -c "for i in \$(seq 1 360); do date -u +%FT%TZ; free -m | sed -n 2p; docker stats --no-stream --format \"{{.Name}} {{.MemUsage}} {{.CPUPerc}}\"; echo; sleep 30; done" > ~/mem-samples.txt 2>&1 & sleep 2'
```
Check that it's running:
```bash
bin/apps-dfc2.py ssh 'tail -3 ~/mem-samples.txt'
```

**2. While it runs, run the heaviest flows on dfc2, one at a time:**
- The DB backup:
  ```bash
  bin/apps-dfc2.py compose anyway run --rm db-backup-cronjob
  ```
- Then in https://airflow.dfc2.anyway.co.il, these DAGs, each after the previous one finishes:
  1. `import-email-to-s3-and-update-data`
  2. `cbs`
  3. `fill-infographics-cache`
  4. `load-safety-data-tables`

  Only trigger them if it's safe to re-run now; otherwise wait for their next scheduled run.

**3. Collect the results.** Keep the single quotes, so `~` means the server's home directory:
```bash
bin/apps-dfc2.py ssh 'cat ~/mem-samples.txt' > dfc2-mem-samples.txt
```
```bash
bin/apps-dfc2.py ssh "grep '^Mem:' ~/mem-samples.txt | awk '{print \$3}' | sort -n | tail -1"
```
The second command prints the peak "used" memory in MB. The downloaded file ends with an `OK` line and Windows-style line endings; that's harmless.

**4. One-off checks:**
- out-of-memory kills:
  ```bash
  bin/apps-dfc2.py ssh "sudo dmesg -T | grep -iE 'out of memory|killed process' | tail -20"
  ```
- disk:
  ```bash
  bin/apps-dfc2.py ssh "df -h /data; sudo du -sh /data/*"
  ```
- CPU history: in the AWS console, EC2 → `dfc2-main-docker` → Monitoring → CPU utilization, 2 weeks, Average and Maximum.

**5. The dfc server:**
```bash
bin/apps.py ssh docker stats --no-stream
```
```bash
bin/apps.py ssh "sudo du -sh /data/vault /data/redash-postgres /data/terraform-state-db"
```

**How to decide** (approximate on-demand prices, eu-central-1). `t3a` CPUs are slower than `m6a`'s, so multiply the measured CPU by about **1.4** first.

| Measurements show | Machine | $/month |
|---|---|---|
| Peak memory under ~3 GB, including dfc's Vault and Redash, and CPU mostly idle | `t3a.medium` (4 GB) | ~32 |
| Peak under ~6 GB, and average CPU × 1.4 under ~25% | `t3a.large` (8 GB, burstable) | ~63 |
| Average CPU × 1.4 often above ~30% | stay on `m6a.large` | ~76 |
| Peak above ~6.5 GB, or out-of-memory kills | `m6a.xlarge` (16 GB) | ~151 |

`t3a` instances bill extra if their CPU stays above the baseline for long (20% on `medium`, 30% on `large`), so watch `CPUSurplusCreditsCharged` after switching.
