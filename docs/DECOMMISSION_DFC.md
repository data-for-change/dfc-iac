# Shutting down the dfc server (moving everything to dfc2)

**Goal:** run everything on `dfc2-main-docker` and delete `main-docker` (the "dfc" server). That saves about $140/month (estimate):
- ~$76 for the `m6a.large` instance
- ~$57 for its 600 GB of gp3 disks
- ~$4 for its Elastic IP
- its monthly snapshots

**Status:** nothing in this document has been done yet. Merging the code that comes with it changes **nothing** in DNS, AWS or the servers:
- all `moved_to_dfc2` flags in `modules.tf` are `false`
- the copied apps are never deployed automatically (`x-skip-deploy-all`)

The one exception: merging it redeploys `apps-dfc2/anyway`, adding the extra hostnames. That briefly restarts `airflow-nginx`, `airflow-webserver` and `reports` on dfc2.

## Rules for every step

- **Never run an untargeted `terraform apply` during this migration.** `terraform plan` currently also shows unrelated pending changes:
  - #24's lifecycle rules, which **delete old dumps**
  - #25's removal of the health checks
  - manual AWS changes that an apply would **undo**, e.g. Ziv's access to `dfc-anyway-cbs` on `dfc2-anyway-db-dumps-reader`, and 3 DKIM records

  Always apply with the exact `-target`s given below, and **read the plan before typing `yes`**. If it lists anything else, stop.
- **Copy files only with the plain `ssh` functions below,** never with `bin/apps*.py ssh`. Those scripts run `ssh -t`, which turns `\n` into `\r\n`, and they print `OK` at the end, so copied files get corrupted. Check every copied file with `sha256sum` on both ends.
- **One service per step.** Do the checks before moving on.
- **Instance type (#26) and data disk (#29) changes go before Phase 1, or after the whole move.** Once Vault and the state DB run on dfc2, any stop/start of dfc2 also takes down Terraform's own backend in the middle of an apply. That can fail to save the state (`errored.tfstate`). If #26 is needed later, change the instance type by hand (stop, change type, start), then confirm `terraform plan` shows no change.
- **Don't restart dfc2's traefik repeatedly before a DNS switch.** Each restart retries the certificate orders for names that still point at dfc, and Let's Encrypt allows only 5 failed validations per hostname per hour.

### Plain ssh helpers
Run `bin/apps.py ssh true` and `bin/apps-dfc2.py ssh true` once first. That caches the key and hostnames in `/etc/dfc/docker`. Then:
```bash
dfc()  { ssh -i /etc/dfc/docker/id_ed25519 -o IdentitiesOnly=yes "ubuntu@$(cat /etc/dfc/docker/hostname)" "$@"; }
dfc2() { ssh -i /etc/dfc/docker/id_ed25519 -o IdentitiesOnly=yes "ubuntu@$(cat /etc/dfc/docker/hostname-dfc2)" "$@"; }
```
- **Quote remote commands in single quotes**, so `~` and `$` are expanded on the server, not on your machine.
- **Run long steps on the server inside `tmux`**, so a dropped connection doesn't kill them.

## What still runs only on dfc today

| Service | Where | Used by |
|---|---|---|
| **Vault** (`vault.<root domain>`) | `apps/vault`, data in `/data/vault/vaultdata`, unseal keys in `/etc/dfc/vault-unseal-keys` | **every** CI workflow (through the `VAULT_ADDR` GitHub secret), `bin/apps*.py`, Terraform secrets |
| **Terraform state DB** | `apps/cluster-admin`, port `9001`, data in `/data/terraform-state-db` | every `terraform` run (backend config is in Vault: `kv/projects/iac/terraform` → `backend-config`) |
| **Redash** (`redash.<root domain>`) | `apps/redash`, data in `/data/redash-postgres` | Redash users. Its data source probably points at **dfc's** anyway DB (port 9002). |
| **airflow / airflow-data / reports** `.anyway.co.il` | DNS → dfc's anyway stack | team. dfc2 has its own copies at `*.dfc2.anyway.co.il`. |
| **oway.org.il**, **www.oway.org.il** | DNS → dfc; dfc's traefik redirects to www.anyway.co.il | old links |
| **ws.anyway.co.il** | DNS → dfc | **looks unused:** no traefik route on either server handles it. Confirm, then point it at dfc2 or delete it. |
| **other `*.<root domain>` names** | dfc's Cloudflare `*` wildcard (`module.dfc` `main_docker_target`) | e.g. `selenium*`. Phase 4 deletes this wildcard. |
| **anyway stack on dfc** | `apps/anyway`: app, DB, Airflow, backups | assumed redundant: www, the apex and safety-data are served from dfc2 since 2026-11-06 |

Already on dfc2: `www.anyway.co.il`, `anyway.co.il`, `safety-data.anyway.co.il`.

## Phase 0: checks before starting (no changes)

1. **Is the dfc anyway stack really unused?**
   - Compare the enabled DAGs in https://airflow.anyway.co.il (dfc) and https://airflow.dfc2.anyway.co.il.
   - Anything that only runs on dfc must be enabled on dfc2 first.
   - Anything that **posts** (news flash, infographics to Telegram/Twitter) must not end up running on both, or posts get duplicated.
2. **Who connects to dfc's databases?** Docker forwards published ports with iptables, so `ss` on the host doesn't show external clients. Ask Postgres instead (`docker ps` gives the exact container names):
   ```bash
   dfc 'docker exec anyway-db-1 psql -U postgres -c "select client_addr, usename, application_name, state from pg_stat_activity where client_addr is not null"'
   ```
   ```bash
   dfc 'docker exec cluster-admin-terraform-state-db-1 psql -U postgres -c "select client_addr, usename from pg_stat_activity where client_addr is not null"'
   ```
   Run them a few times over a few days.
3. **Room on dfc2.** Use the measurements from #25. Vault, the state DB and Redash add roughly:
   ```bash
   dfc 'docker stats --no-stream; sudo du -sh /data/vault /data/terraform-state-db /data/redash-postgres'
   ```
   Redash is the big one, about 1–1.5 GB of RAM with its workers.
4. **dfc2's security group** (`sg-00ae1cb00f5f12fe5`) must allow 9001 for the state DB. It's the **same** group as `module.dfc`'s (the CI plan shows the same ID), and it currently allows **9001 (Terraform state DB) and 9002 (anyway DB) from the whole internet (`0.0.0.0/0`)**. Consider restricting those two ports, e.g. to the people and CI that need them, before more services depend on dfc2; at least decide it consciously. Check it:
   ```bash
   aws ec2 describe-security-groups --region eu-central-1 --group-ids sg-00ae1cb00f5f12fe5 \
     --query 'SecurityGroups[].IpPermissions[].[FromPort,ToPort,IpRanges[].CidrIp]'
   ```
   See Phase 4: this group and the VPC must be moved out of `module.dfc` before dfc is deleted.
5. **GitHub secret `VAULT_ADDR`** (repo Settings → Secrets → Actions): it must be `https://vault.<root domain>`, not dfc's IP or a `docker-main` hostname. Otherwise all CI breaks when Vault moves. Fix it first if needed.
6. **`backend-config` in Vault** (`kv/projects/iac/terraform`): note its host, port and `sslmode`. If `sslmode=verify-full`, the state DB certificate (`state_db_server.crt`) must match the **new** host name too.
7. **Names served through dfc's `*` wildcard:** list everything in the root domain that resolves through it, for example `SELENIUM_URL` in Vault. Each one must move to dfc2 or get its own record before Phase 4.
8. **Docker on dfc2:** the Vault healthcheck uses `start_interval`, which needs Docker Engine 25 or later.
   ```bash
   dfc2 'docker version --format "{{.Server.Version}}"'
   ```
9. **Take fresh snapshots** of dfc's volumes (EC2 → Volumes → `main-docker` → Create snapshot).
10. **Pick a quiet time and tell the team:**
    - Terraform is **frozen** during step 1: nobody runs `terraform apply`.
    - Vault, and so all CI and deploys, will be down for ~15–30 minutes in step 4.

## Phase 1: move the services, one at a time

**Order matters:**
- Terraform needs **Vault** (secrets) and the **state DB** (backend), and both are on dfc. So move the state DB first, while Vault is still up.
- Move **Vault last**.

**After each DNS switch,** wait for the TTL (~5 minutes), then **restart dfc2's traefik** so it retries the Let's Encrypt certificate. Traefik v2 doesn't retry a failed certificate on its own until its configuration changes. Then check the certificate:
```bash
bin/apps-dfc2.py compose traefik restart
```
```bash
echo | openssl s_client -connect HOSTNAME:443 -servername HOSTNAME 2>/dev/null | openssl x509 -noout -subject -issuer -dates
```

### Step 1: Terraform state DB (Terraform frozen during this step)
1. **Stop writes, then dump on dfc.** Stop the old DB container after the dump, so no `terraform apply` can land in it:
   ```bash
   dfc 'docker exec cluster-admin-terraform-state-db-1 pg_dumpall -U postgres | gzip > ~/tfstate.sql.gz && sha256sum ~/tfstate.sql.gz'
   ```
   ```bash
   dfc 'cd ~/apps/cluster-admin && docker compose stop'
   ```
2. **Copy it to dfc2 and verify:**
   ```bash
   dfc 'cat ~/tfstate.sql.gz' | dfc2 'cat > ~/tfstate.sql.gz && sha256sum ~/tfstate.sql.gz'
   ```
   The two `sha256sum` outputs must be identical.
3. **Deploy on dfc2 and wait until the DB is ready.** `deploy_app` returns before Postgres has finished its first start.
   ```bash
   bin/apps-dfc2.py deploy_app cluster-admin
   ```
   ```bash
   dfc2 'until docker exec cluster-admin-terraform-state-db-1 pg_isready -U postgres; do sleep 2; done'
   ```
   ```bash
   dfc2 'gunzip -c ~/tfstate.sql.gz | docker exec -i cluster-admin-terraform-state-db-1 psql -U postgres'
   ```
   Errors like `role "postgres" already exists` are expected.
4. **Update Vault** `kv/projects/iac/terraform` → `backend-config`, so the host is dfc2's (`dfc2-docker-main.<root domain>` or dfc2's IP). **Save the old value first.**
5. **Re-initialise and check:**
   ```bash
   terraform init -reconfigure "-backend-config=$(bin/get_backend_config.py)"
   ```
   ```bash
   terraform plan
   ```
   The plan must show **the same pending changes as before**, not "create everything". "Create everything" means an empty state, so **stop**.
6. **Clean up:**
   ```bash
   dfc 'rm ~/tfstate.sql.gz'
   ```
   ```bash
   dfc2 'rm ~/tfstate.sql.gz'
   ```
   Keep the old DB's data on dfc until Phase 4. Then lift the Terraform freeze.

**Rollback:** put the old `backend-config` back in Vault, run `terraform init -reconfigure`, then `dfc 'cd ~/apps/cluster-admin && docker compose start'`.

### Step 2: Redash
1. **Stop the Redash app containers on dfc, but keep its Postgres running for the dump:**
   ```bash
   dfc 'cd ~/apps/redash && docker compose stop server scheduler scheduled-worker adhoc-worker nginx'
   ```
   ```bash
   dfc 'docker exec redash-postgres-1 pg_dumpall -U postgres | gzip > ~/redash.sql.gz && sha256sum ~/redash.sql.gz'
   ```
   ```bash
   dfc 'cd ~/apps/redash && docker compose stop'
   ```
2. **Copy it and verify:**
   ```bash
   dfc 'cat ~/redash.sql.gz' | dfc2 'cat > ~/redash.sql.gz && sha256sum ~/redash.sql.gz'
   ```
   The two `sha256sum` outputs must be identical.
3. **Deploy on dfc2, keep the app containers stopped, and restore:**
   ```bash
   bin/apps-dfc2.py deploy_app redash
   ```
   ```bash
   bin/apps-dfc2.py compose redash stop server scheduler scheduled-worker adhoc-worker nginx
   ```
   ```bash
   dfc2 'until docker exec redash-postgres-1 pg_isready -U postgres; do sleep 2; done; gunzip -c ~/redash.sql.gz | docker exec -i redash-postgres-1 psql -U postgres'
   ```
   ```bash
   bin/apps-dfc2.py compose redash start
   ```
4. **Point Redash's anyway data source at dfc2's DB over the internal docker network:** host `anyway-db`, port `5432`. Redash and anyway share the `dfc` docker network on dfc2. Don't use the public host on port 9002.
   - Redash → Settings → Data Sources.
   - Create the `redash` read-only user on dfc2's DB first if it's missing (`apps-dfc2/anyway/README.md`).
5. **DNS:** in `modules.tf`, set `redash = true`, open a PR, merge it, then:
   ```bash
   terraform apply -target='module.dfc2.cloudflare_record.extra_hostnames["redash"]'
   ```
   The plan must show **1 to add**. Then restart traefik and check the certificate (see the top of Phase 1).
6. **Check:** log in, and run a few saved queries and dashboards.
7. **Clean up:**
   ```bash
   dfc 'rm ~/redash.sql.gz'
   ```
   ```bash
   dfc2 'rm ~/redash.sql.gz'
   ```

**Rollback:** set the flag back to `false`, apply with the same target, then `dfc 'cd ~/apps/redash && docker compose start'`.

### Step 3: airflow, airflow-data, reports, oway, ws (anyway hostnames)
- dfc2 already answers these hostnames: `apps-dfc2/anyway` and `apps-dfc2/traefik` in this change.
1. First deploy the traefik change on dfc2:
   ```bash
   bin/apps-dfc2.py deploy_app traefik
   ```
2. In `modules.tf`, flip `airflow`, `reports` and `oway`, and `ws` if it's still needed. This is the one step where several flags go in the same PR, since they belong together. Then apply **only these records**:
   ```bash
   terraform apply \
     -target='module.anyway.aws_route53_record.anyway_co_il["airflow"]' \
     -target='module.anyway.aws_route53_record.anyway_co_il["airflow-data"]' \
     -target='module.anyway.aws_route53_record.anyway_co_il["reports"]' \
     -target='module.anyway.aws_route53_record.anyway_co_il["ws"]' \
     -target='module.anyway.aws_route53_record.oway_org_il["www"]' \
     -target='module.anyway.aws_route53_record.oway_org_il_root'
   ```
   The plan must show **only those records**. Leave out `["ws"]` if `ws` stays as it is.

   **Never use `-target=module.anyway`:** that would also apply #24's dump deletion, #25's health check removal, and undo Ziv's bucket access.
3. Set `AIRFLOW__WEBSERVER__BASE_URL` in `apps-dfc2/anyway/compose.yaml` to `https://airflow.anyway.co.il`, in a PR. The merge deploys it. Then restart traefik and check the certificates for airflow, airflow-data, reports and www.oway.org.il.
4. Check:
   - https://airflow.anyway.co.il/health
   - https://reports.anyway.co.il
   - https://www.oway.org.il redirects to anyway.co.il
   - the **Monitor uptime** workflow (#25)

**Rollback:** set the flags back to `false` and apply with the same targets.

### Step 4: Vault (last; all CI and deploys are down while it moves)
1. Make sure the plain ssh helpers work, and that `VAULT_ADDR` was checked (Phase 0.5). In your shell, export the Terraform secrets now, while Vault is still up:
   ```bash
   eval "$(bin/get_secret_envvars.py)"
   ```
2. Stop Vault on dfc, so the files stop changing:
   ```bash
   dfc 'cd ~/apps/vault && docker compose stop'
   ```
3. Copy the data and the unseal keys straight from server to server, then verify:
   ```bash
   dfc 'sudo tar --numeric-owner -C /data/vault -czf - vaultdata' | dfc2 'sudo mkdir -p /data/vault && sudo tar --numeric-owner -C /data/vault -xzf -'
   ```
   ```bash
   dfc 'sudo cat /etc/dfc/vault-unseal-keys' | dfc2 'sudo mkdir -p /etc/dfc && sudo tee /etc/dfc/vault-unseal-keys >/dev/null && sudo chmod 600 /etc/dfc/vault-unseal-keys'
   ```
   ```bash
   dfc 'sudo sha256sum /etc/dfc/vault-unseal-keys; sudo du -s --apparent-size /data/vault/vaultdata'
   ```
   ```bash
   dfc2 'sudo sha256sum /etc/dfc/vault-unseal-keys; sudo du -s --apparent-size /data/vault/vaultdata'
   ```
   The checksums and sizes must match.
4. Start on dfc2:
   ```bash
   bin/apps-dfc2.py deploy_app vault
   ```
   The healthcheck unseals it with the keys. Check it on the server:
   ```bash
   dfc2 'docker exec vault-vault-1 vault status --address=http://localhost:8200'
   ```
   It must show `Sealed: false`. If it's still sealed, unseal it by hand, entering the keys one at a time:
   ```bash
   dfc2 'docker exec -it vault-vault-1 vault operator unseal --address=http://localhost:8200'
   ```
5. DNS: set `vault = true` in `modules.tf`, then:
   ```bash
   terraform apply -target='module.dfc2.cloudflare_record.extra_hostnames["vault"]'
   ```
   This uses the secrets exported in step 4.1. The plan must show **1 to add**. Then **restart traefik and check the certificate**: CI and the Vault CLI fail if Traefik's default certificate is served.
6. Check:
   - `vault status` against `https://vault.<root domain>` from your machine.
   - A UI login works.
   - Re-run one CI workflow, e.g. **Monitor DB backups**.
   - **Re-run any deploy that failed while Vault was down.** The image-update automations may have pushed to `main` in the meantime, and their **anyway CI** / **dfc2 anyway CI** runs fail without Vault and are not retried. Check Actions for red runs since step 4.2 and re-run them. Otherwise the servers keep the old image tags. Also expect a **Monitor DB backups** issue from that window.

**Rollback:** set `vault = false`, apply with the same target, then `dfc 'cd ~/apps/vault && docker compose start'`. dfc's Vault data is untouched as long as nothing was written on dfc2.

## Phase 2: stop dfc's anyway stack (reversible)
After 1–2 weeks with everything working from dfc2:
- **Stop it, and remove its cron jobs.** Otherwise the backup cron keeps running against the stopped DB.
  ```bash
  dfc 'cd ~/apps/anyway && docker compose stop; ls /etc/cron.d/; sudo mkdir -p ~/cron-backup && sudo mv /etc/cron.d/anyway-* ~/cron-backup/'
  ```
- **Expect alerts:** **Monitor DB backups** (#25) will report the `dfc-*` buckets as stale from now on. Remove `prod:dfc` from it in Phase 3.
- **Watch for a week.** Is anything missing: DAGs, reports, people asking?

**Rollback:** `sudo mv ~/cron-backup/* /etc/cron.d/` and `docker compose start`.

## Phase 3: code clean-up, in a separate PR
- **Workflows:**
  - delete `.github/workflows/anyway.yml` (deploys to dfc)
  - remove the `dfc` option from `reboot-EC2.yml`
  - remove `prod:dfc` from `monitor-db-backups.yml` (#25)
- **Repo:** delete `apps/` and `bin/apps.py`, and update the README.
- **anyway repo:**
  - set `DBRESTORE_AWS_BUCKET=dfc2-anyway-partial-db-dumps` in `db_docker/Dockerfile`. The dev reader user already gets read access to that bucket in this change.
  - stop the `deploy.yml` steps that update `apps/anyway/.env`, and the same in anyway-etl, safety-data-client and anyway-reports.

## Phase 4: delete the dfc server (Terraform)
Removing `module "dfc"` destroys:
- its instance, its 500 GB + 100 GB volumes and its Elastic IP
- its subnet and its DLM policy
- its Cloudflare records, **including the `*` wildcard**

1. **Names on the wildcard:** every name from Phase 0.7 must already resolve elsewhere.
2. **Shared network resources: moving them is REQUIRED.** The CI plan confirms that dfc2 uses `module.dfc`'s own VPC and security group:
   - `module.dfc.aws_vpc.default[0]` is `vpc-028a1b06928595f30`, dfc2's `vpc_id`
   - `module.dfc.aws_security_group.default[0]` is `sg-00ae1cb00f5f12fe5`, dfc2's `security_group_id`

   Move **both together** out of the module before removing it. The security group's `vpc_id` refers to the VPC.
   - Add root-level `aws_vpc.shared` and `aws_security_group.shared` with the same arguments as in `modules/dfc/main_docker.tf`.
   - Add `moved { from = module.dfc.aws_vpc.default[0]  to = aws_vpc.shared }`, and the same for the security group.
   - Point `module "dfc2"`'s `vpc_id` / `security_group_id` at them instead of the hard-coded IDs.
   - `terraform plan` must show **moves, and no create or destroy**, for both.

   If you skip this, AWS would most likely refuse to delete the in-use VPC and default security group, so you'd get a failed, half-done apply. Don't rely on that.
3. **Inputs from `module.dfc`.** `module "anyway"` takes `dfc_main_docker_*`: point those at `module.dfc2`, and simplify `modules/anyway/dns.tf`.
4. **Final snapshot of dfc's volumes.** Keep it for a few months; a snapshot costs much less than a volume.
5. **Remove `module "dfc"`.** `terraform plan` must destroy **only** dfc's resources, plus anything already reviewed. Review it line by line, then apply.

## Afterwards
- Re-measure dfc2, then decide the instance type (#26) and the data-disk size (#29).
- Buy the Compute Savings Plan last, once the final setup is known.
