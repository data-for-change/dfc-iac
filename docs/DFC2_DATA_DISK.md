# Moving dfc2's /data to a smaller disk (500 GB → e.g. 250 GB)

- **Saving:** about **$24/month** for 250 GB less gp3 (~$0.095/GB-month, eu-central-1, estimate). Snapshots are billed by data actually stored, so they don't change.
- **Why a new disk:** an EBS volume can grow but **never shrink**, so the data is copied to a new disk.

**Status:** not done. The code that comes with this changes nothing until `new_data_volume_size` is set in `modules.tf`. The only `terraform plan` effect is two `moved` entries: the existing disks get a new address, with no destroy.

## ⛔ Conditions before starting (all must be true)

1. **Measured, with room to grow.** Check `/data` usage on dfc2:
   ```bash
   bin/apps-dfc2.py ssh "df -h /data; sudo du -sh /data/*"
   ```
   - The used space must be **at most ~60% of the new size**: ≤150 GB for a 250 GB disk.
   - Estimate growth from the DB size trend, and remember `bin/cleanup_old_logs.py` keeps Airflow logs for 120 days.
   - If it's more, pick a bigger size, or don't do it.
2. **After the dfc shutdown moves** (`docs/DECOMMISSION_DFC.md`, Phase 1). Vault, Redash and the Terraform state DB add their data to dfc2's `/data`, so measure after they've moved.
3. **What lives on `/data`.** If Docker's own data directory is on `/data`, all images and containers move too. Check:
   ```bash
   bin/apps-dfc2.py ssh "docker info --format '{{.DockerRootDir}}'; cat /etc/fstab; lsblk -f"
   ```
4. **`/data` is mounted by UUID or LABEL in `/etc/fstab`,** not by a device name. Device names can change.
5. **Timing:** a quiet time, not during an Airflow run, and not on the 1st of the month (backup day). Expect **~15–60 minutes of downtime** for everything on dfc2, depending on the data size. Tell the team.
6. **A fresh snapshot** of the current data disk: EC2 → Volumes → `dfc2-main-docker` → Create snapshot.

## Steps

### 1. Add the new disk (no downtime)
1. In `modules.tf`, `module "dfc2"`: set `new_data_volume_size = 250` (or the size chosen), in a PR.
2. Apply only that change:
   ```bash
   terraform apply -target=module.dfc2.aws_ebs_volume.main_docker_data_v2 -target=module.dfc2.aws_volume_attachment.main_docker_data_v2
   ```
   The plan must show **2 to add** and nothing else.

### 2. Copy the data
1. Find the new disk. It's the empty one, about 250 GB, with no filesystem. Format it with the **same filesystem type** as the current `/data` (`lsblk -f`), e.g. ext4, and give it a label:
   ```bash
   bin/apps-dfc2.py ssh "lsblk -f"
   ```
   ```bash
   bin/apps-dfc2.py ssh "sudo mkfs.ext4 -L dfc2data2 /dev/NEW_DEVICE && sudo mkdir -p /mnt/newdata && sudo mount LABEL=dfc2data2 /mnt/newdata"
   ```
   **Double-check `NEW_DEVICE`:** `mkfs` erases whatever disk it's given.
2. Warm copy, while everything is still running. Most of the data copies now:
   ```bash
   bin/apps-dfc2.py ssh "sudo rsync -aHAX --numeric-ids --info=progress2 /data/ /mnt/newdata/"
   ```
3. **Downtime starts.** Stop everything that writes to `/data`:
   ```bash
   bin/apps-dfc2.py ssh "docker ps --format '{{.Names}}' > ~/running-containers.txt; docker stop \$(docker ps -q)"
   ```
   If Docker's data directory is on `/data` (condition 3), also run `sudo systemctl stop docker docker.socket`.
4. Final copy, removing anything that changed:
   ```bash
   bin/apps-dfc2.py ssh "sudo rsync -aHAX --numeric-ids --delete /data/ /mnt/newdata/"
   ```
5. Switch the mount. In `/etc/fstab`, point `/data` at `LABEL=dfc2data2` and keep the old line **commented out**, then remount:
   ```bash
   bin/apps-dfc2.py ssh "sudo umount /mnt/newdata && sudo umount /data && sudo mount /data && df -h /data"
   ```
6. Start everything again: start Docker if it was stopped, then
   ```bash
   bin/apps-dfc2.py ssh "docker start \$(cat ~/running-containers.txt)"
   ```
   **Downtime ends.**
7. **Reboot test** (recommended, a few more minutes of downtime): reboot from AWS or the **Reboot EC2** workflow. Check that `/data` comes back from the new disk, `df -h /data` shows ~250 GB, and all containers are up.

### 3. Check, then remove the old disk (after at least a week)
- **Checks:**
  - sites up (Monitor uptime, #25)
  - Airflow DAG runs succeed
  - the monthly backup ran (Monitor DB backups, #25)
  - `df -h /data` looks as expected
- **Then:**
  1. Take a final snapshot of the old disk.
  2. Set `keep_old_data_volume = false` in `modules.tf` (PR), and `terraform plan`. It must destroy **only** `module.dfc2.aws_ebs_volume.main_docker[0]` and `module.dfc2.aws_volume_attachment.main_docker[0]`.
  3. Apply.

## Rollback
- **During or after step 2, while the old disk still exists:**
  1. Stop the containers.
  2. Restore the old `/data` line in `/etc/fstab` and remount.
  3. Start the containers.

  The old disk is untouched until step 3.
- **After step 3:** restore from the final snapshot (EC2 → Snapshots → Create volume → attach as `/dev/sdf`).
