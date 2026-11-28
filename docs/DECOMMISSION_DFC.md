# Shutting down the dfc server (moving everything to dfc2)

**Goal:** run everything on `dfc2-main-docker` and delete `main-docker` (the "dfc" server). That saves about $140/month (estimate):
- ~$76 for the `m6a.large` instance
- ~$57 for its 600 GB of gp3 disks
- ~$4 for its Elastic IP
- its monthly snapshots

**Status:** nothing in this document has been done yet. Merging the code that comes with it changes **nothing** in DNS, AWS or the servers:
- all `moved_to_dfc2` flags in `modules.tf` are `false`
- the copied apps are never deployed automatically (`x-skip-deploy-all`)

The one exception: merging it redeploys `apps-dfc2/anyway` (the extra hostnames), which is harmless.

## What still runs only on dfc today

| Service | Where | Used by |
|---|---|---|
| **Vault** (`vault.<root domain>`) | `apps/vault`, data in `/data/vault/vaultdata`, unseal keys in `/etc/dfc/vault-unseal-keys` | **every** CI workflow, `bin/apps*.py`, Terraform secrets |
| **Terraform state DB** | `apps/cluster-admin`, port `9001`, data in `/data/terraform-state-db` | every `terraform` run (backend config is in Vault: `kv/projects/iac/terraform` → `backend-config`) |
| **Redash** (`redash.<root domain>`) | `apps/redash`, data in `/data/redash-postgres` | Redash users. Its data source probably points at **dfc's** anyway DB (port 9002). |
| **airflow / airflow-data / reports** `.anyway.co.il` | DNS → dfc's anyway stack | team. dfc2 has its own copies at `*.dfc2.anyway.co.il`. |
| **oway.org.il**, **www.oway.org.il** | DNS → dfc; dfc's traefik redirects to www.anyway.co.il | old links |
| **ws.anyway.co.il** | DNS → dfc | **looks unused:** no traefik route on either server handles it. Confirm, then point it at dfc2 or delete it. |
| **anyway stack on dfc** | `apps/anyway`: app, DB, Airflow, backups | assumed redundant: www, the apex and safety-data are served from dfc2 since 2026-11-06 |

Already on dfc2: `www.anyway.co.il`, `anyway.co.il`, `safety-data.anyway.co.il`.

## Phase 0: checks before starting (no changes)

1. **Is the dfc anyway stack really unused?**
   - Compare the enabled DAGs in https://airflow.anyway.co.il (dfc) and https://airflow.dfc2.anyway.co.il.
   - Anything that only runs on dfc must be enabled on dfc2 first.
   - Anything that **posts** (news flash, infographics to Telegram/Twitter) must not end up running on both, or posts get duplicated.
2. **Who connects to dfc directly?**
   - The anyway DB on port 9002: Redash, partners, scripts?
     ```bash
     bin/apps.py ssh "sudo ss -tn state established '( sport = :9002 )'"
     ```
   - The Terraform state DB on port 9001.
3. **Room on dfc2.** Use the measurements from #25. Vault, the state DB and Redash add roughly:
   ```bash
   bin/apps.py ssh docker stats --no-stream
   ```
   ```bash
   bin/apps.py ssh "sudo du -sh /data/vault /data/terraform-state-db /data/redash-postgres"
   ```
   Redash is the big one, about 1–1.5 GB of RAM with its workers.
4. **dfc2's security group** (`sg-00ae1cb00f5f12fe5`) must allow 9001 for the state DB. Check it:
   ```bash
   aws ec2 describe-security-groups --region eu-central-1 --group-ids sg-00ae1cb00f5f12fe5 \
     --query 'SecurityGroups[].IpPermissions[].[FromPort,ToPort,IpRanges[].CidrIp]'
   ```
   Also check whether it's the same group Terraform creates in `module.dfc` (`aws_security_group.default`). See Phase 4.
5. **Cache the SSH keys locally**, so `bin/apps*.py` keeps working while Vault is moving. Run `bin/apps.py ssh true` and `bin/apps-dfc2.py ssh true` once. They store the key and hostname under `/etc/dfc/docker`.
6. **Take fresh snapshots** of dfc's volumes (EC2 → Volumes → `main-docker` → Create snapshot).
7. Pick a quiet time, and **tell the team**: Vault, and so all CI and deploys, will be down for ~15–30 minutes in step 3.

## Phase 1: move the services, one at a time

**Order matters:**
- Terraform needs **Vault** (secrets) and the **state DB** (backend), and both are on dfc. So move the state DB first, while Vault is still up.
- Move **Vault last**.

**Each step:**
- moves the data
- flips **one** flag in `modules.tf`, in a small PR
- applies only that change with `-target`
- is checked before the next step

**Never run an untargeted `terraform apply` in the middle of this.**

### Step 1: Terraform state DB
1. Dump on dfc:
   ```bash
   bin/apps.py ssh "docker exec cluster-admin-terraform-state-db-1 pg_dumpall -U postgres | gzip > ~/tfstate.sql.gz"
   ```
   Confirm the container name with `bin/apps.py ssh docker ps` first.
2. Copy it to dfc2. Download from dfc, then upload to dfc2:
   ```bash
   bin/apps.py ssh cat ~/tfstate.sql.gz > tfstate.sql.gz
   ```
   ```bash
   bin/apps-dfc2.py ssh "cat > ~/tfstate.sql.gz" < tfstate.sql.gz
   ```
3. Deploy on dfc2, then restore:
   ```bash
   bin/apps-dfc2.py deploy_app cluster-admin
   ```
   ```bash
   bin/apps-dfc2.py ssh "gunzip -c ~/tfstate.sql.gz | docker exec -i cluster-admin-terraform-state-db-1 psql -U postgres"
   ```
4. Update Vault `kv/projects/iac/terraform` → `backend-config`, so the host is dfc2's (`dfc2-docker-main.<root domain>` or dfc2's IP). **Save the old value first.**
5. Re-initialise and check:
   ```bash
   terraform init -reconfigure "-backend-config=$(bin/get_backend_config.py)"
   ```
   ```bash
   terraform plan
   ```
   The plan must show **the same pending changes as before**, not "create everything". "Create everything" means an empty state, so **stop**.
6. Stop the old one:
   ```bash
   bin/apps.py compose cluster-admin stop
   ```
   Keep its data until Phase 4.

**Rollback:** put the old `backend-config` back in Vault, `terraform init -reconfigure`, and start the old container.

### Step 2: Redash
1. Stop Redash on dfc:
   ```bash
   bin/apps.py compose redash stop
   ```
   Then dump its DB, using the same pattern as step 1, with container `redash-postgres-1` and user `postgres`.
2. On dfc2:
   ```bash
   bin/apps-dfc2.py deploy_app redash
   ```
   ```bash
   bin/apps-dfc2.py compose redash stop server scheduler scheduled-worker adhoc-worker
   ```
   Then restore the dump into `redash-postgres` and start everything again.
3. Point Redash's **anyway data source** at **dfc2's** DB:
   - Redash → Settings → Data Sources.
   - Create the `redash` read-only user on dfc2's DB first if it's missing (`apps-dfc2/anyway/README.md`).
4. DNS: in `modules.tf`, set `redash = true`, open a PR, merge it, then:
   ```bash
   terraform apply -target='module.dfc2.cloudflare_record.extra_hostnames["redash"]'
   ```
5. Check: log in, and run a few saved queries and dashboards.

**Rollback:** set the flag back to `false` and apply, then start Redash on dfc again.

### Step 3: airflow, airflow-data, reports, oway, ws (anyway hostnames)
- dfc2 already answers these hostnames: `apps-dfc2/anyway` and `apps-dfc2/traefik` in this change.
1. First deploy the traefik change on dfc2:
   ```bash
   bin/apps-dfc2.py deploy_app traefik
   ```
2. Flip `airflow`, `reports` and `oway` (and `ws`, if it's still needed) in `modules.tf`, in a PR, then:
   ```bash
   terraform apply -target=module.anyway
   ```
   This only touches the Route53 records.
3. Set `AIRFLOW__WEBSERVER__BASE_URL` in `apps-dfc2/anyway/compose.yaml` to `https://airflow.anyway.co.il`, in a PR. The merge deploys it.
4. Check:
   - https://airflow.anyway.co.il/health
   - https://reports.anyway.co.il
   - https://www.oway.org.il redirects to anyway.co.il
   - the **Monitor uptime** workflow (#25)

   TLS certificates are issued by dfc2's traefik once DNS points there. Before that, its ACME attempts for these names fail, which is harmless.

**Rollback:** set the flags back to `false` and apply.

### Step 4: Vault (last; all CI and deploys are down while it moves)
1. Make sure step 0.5 (cached SSH keys) is done. In your shell, export the Terraform secrets now, while Vault is still up:
   ```bash
   eval "$(bin/get_secret_envvars.py)"
   ```
2. Stop Vault on dfc, so the files stop changing:
   ```bash
   bin/apps.py compose vault stop
   ```
3. Copy the data and the unseal keys to dfc2, keeping ownership:
   ```bash
   bin/apps.py ssh "sudo tar -C /data/vault -czf - vaultdata" > vaultdata.tgz
   ```
   ```bash
   bin/apps-dfc2.py ssh "sudo mkdir -p /data/vault && sudo tar -C /data/vault -xzf -" < vaultdata.tgz
   ```
   ```bash
   bin/apps.py ssh "sudo cat /etc/dfc/vault-unseal-keys" | bin/apps-dfc2.py ssh "sudo mkdir -p /etc/dfc && sudo tee /etc/dfc/vault-unseal-keys >/dev/null"
   ```
4. Start on dfc2:
   ```bash
   bin/apps-dfc2.py deploy_app vault
   ```
   The healthcheck unseals it with the keys.
5. DNS: set `vault = true` in `modules.tf`, then:
   ```bash
   terraform apply -target='module.dfc2.cloudflare_record.extra_hostnames["vault"]'
   ```
   This uses the secrets exported in step 4.1.
6. Check:
   - `vault status` against `https://vault.<root domain>` shows `Sealed: false`.
   - A UI login works.
   - Re-run one CI workflow, e.g. **Monitor DB backups**.

**Rollback:** set `vault = false`, apply, and start Vault on dfc again. Its data is untouched as long as nothing was written on dfc2.

**Delete `vaultdata.tgz` and `tfstate.sql.gz` from your machine afterwards. They hold secrets.**

## Phase 2: stop dfc's anyway stack (reversible)
After 1–2 weeks with everything working from dfc2:
- Stop it:
  ```bash
  bin/apps.py compose anyway stop
  ```
  Nothing is deleted.
- Watch for a week. Is anything missing: DAGs, reports, people asking?

## Phase 3: code clean-up, in a separate PR
- **Workflows:**
  - delete `.github/workflows/anyway.yml` (deploys to dfc)
  - remove the `dfc` option from `reboot-EC2.yml`
  - remove `prod:dfc` from `monitor-db-backups.yml` (#25)
- **Repo:** delete `apps/` and `bin/apps.py`, and update the README.
- **anyway repo:**
  - set `DBRESTORE_AWS_BUCKET=dfc2-anyway-partial-db-dumps` in `db_docker/Dockerfile`. The dev reader user already gets read access to that bucket in this change.
  - stop the `deploy.yml` steps that update `apps/anyway/.env`, and the same in anyway-etl, safety-data-client and anyway-reports.

## Phase 4: delete the dfc server (Terraform). ⚠️ Read carefully
Removing `module "dfc"` destroys its instance, its 500 GB + 100 GB volumes, its Elastic IP, its subnet, its DLM policy and its Cloudflare records. **But two of its resources may also be used by dfc2:**
- `module.dfc.aws_vpc.default[0]` (172.31.0.0/16): dfc2 uses `vpc-028a1b06928595f30`
- `module.dfc.aws_security_group.default[0]`: dfc2 uses `sg-00ae1cb00f5f12fe5`

1. Check whether they're the same:
   ```bash
   terraform state show 'module.dfc.aws_vpc.default[0]' | grep -E '^ *id '
   ```
   ```bash
   terraform state show 'module.dfc.aws_security_group.default[0]' | grep -E '^ *id '
   ```
2. If either matches dfc2's IDs, **move it out of the module before removing it**. Otherwise Terraform deletes dfc2's network.
   - Add root-level `aws_vpc.shared` / `aws_security_group.shared` with the same arguments.
   - Add `moved { from = module.dfc.aws_vpc.default[0]  to = aws_vpc.shared }`, and the same for the security group.
   - Point `module "dfc2"` at them.
   - `terraform plan` must show **moves, not destroys**, for them.
3. Also move the outputs/inputs that come from `module.dfc`. `module "anyway"` takes `dfc_main_docker_*`: point those at `module.dfc2`, and simplify `modules/anyway/dns.tf`.
4. Final snapshot of dfc's volumes. Keep it for a few months; a snapshot costs much less than a volume.
5. Remove `module "dfc"`. `terraform plan` must destroy **only** dfc's resources. Review it line by line, then apply.

## Afterwards
- Re-measure dfc2, then decide the instance type (#26) and the data-disk size.
- Buy the Compute Savings Plan last, once the final setup is known.
