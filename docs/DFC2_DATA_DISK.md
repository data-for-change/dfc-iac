# Moving dfc2's /data to a smaller disk (500 GB → e.g. 250 GB)

- **Saving:** about **$24/month** for 250 GB less gp3 (~$0.095/GB-month, eu-central-1, estimate).
- **Snapshots:** the first snapshot of the new disk is a full copy, so expect a one-time increase. After that they're incremental again.
- **Why a new disk:** an EBS volume can grow but **never shrink**, so the data is copied to a new disk.

**Status:** not done. The code that comes with this changes nothing until `new_data_volume_size` is set in `modules.tf`. The only `terraform plan` effect is two `moved` entries: the existing disks get a new address, with no destroy.

## Rules

- **Never run an untargeted `terraform apply` for this.** The plan also shows unrelated pending changes:
  - #24's lifecycle rules, which **delete old dumps**
  - #25's health check removal
  - #26's instance type
  - manual AWS changes that an apply would **undo**, e.g. Ziv's access to `dfc-anyway-cbs`

  Use the exact `-target`s below and **read the plan before typing `yes`**.
- **Run long commands on the server inside `tmux`.** `bin/apps-dfc2.py ssh` uses `ssh -t`, and a dropped connection kills a running `rsync`:
  ```bash
  bin/apps-dfc2.py ssh
  ```
  then `tmux new -s disk` (or `tmux attach -t disk`), and run the server commands below in it.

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
   bin/apps-dfc2.py ssh "docker info --format '{{.DockerRootDir}}'; cat /etc/fstab; lsblk -o NAME,SIZE,SERIAL,FSTYPE,LABEL,MOUNTPOINT"
   ```
4. **`/data` is mounted by UUID or LABEL in `/etc/fstab`,** not by a device name. Note its filesystem type and **mount options** (e.g. `nofail`): the new line must use the same ones.
5. **Timing:**
   - a quiet time, not during an Airflow run, and not on the 1st of the month (backup day)
   - check `/etc/cron.d/` on dfc2 for jobs due during the downtime window
   - expect **~15–60 minutes of downtime** for everything on dfc2, depending on the data size, and tell the team
6. **A fresh snapshot** of the current data disk: EC2 → Volumes → `dfc2-main-docker` → Create snapshot.
7. **#26's instance type** is applied already, or stays out of the plan (see step 1).
8. **If the dfc shutdown (#28) has moved Vault and the Terraform state DB to dfc2,** the downtime (steps 2.4–2.8, including the reboot test) also takes them down:
   - no `terraform` runs during the window
   - all CI and deploys fail during the window, so re-run any red **anyway CI** / **dfc2 anyway CI** runs afterwards
   - pause the **Monitor uptime** workflow (Actions → ⋯ → Disable workflow) so it doesn't open issues during the planned downtime, and enable it again afterwards

## Steps

### 1. Add the new disk (no downtime)
1. In `modules.tf`, `module "dfc2"`: set `new_data_volume_size = 250` (or the size chosen), in a PR.
2. Apply only that change:
   ```bash
   terraform apply -target=module.dfc2.aws_ebs_volume.main_docker_data_v2 -target=module.dfc2.aws_volume_attachment.main_docker_data_v2
   ```
   The plan must show **2 to add and nothing else**. Targeting the attachment also pulls in its dependency `module.dfc2.aws_instance.main_docker`. If the plan shows **any change to the instance** (e.g. #26's instance type not yet applied), **stop**: that change stops and starts the server. Apply #26 separately first, or wait.
3. Note the new volume's ID: EC2 → Volumes → `dfc2-main-docker-data-v2`, e.g. `vol-0abc…`.

### 2. Copy the data
1. **Find the new disk by its serial.** On these instances it shows up as an `nvme…` device, not `/dev/sdg`. Its `SERIAL` is the volume ID without the dash (`vol0abc…`), and it has no filesystem:
   ```bash
   bin/apps-dfc2.py ssh "lsblk -o NAME,SIZE,SERIAL,FSTYPE,LABEL,MOUNTPOINT"
   ```
   **Triple-check `NEW_DEVICE` against the serial:** `mkfs` erases whatever disk it's given.
2. **Format it** with the **same filesystem type** as the current `/data` (condition 3). For ext4:
   ```bash
   bin/apps-dfc2.py ssh "sudo mkfs.ext4 -L dfc2data2 /dev/NEW_DEVICE && sudo mkdir -p /mnt/newdata && sudo mount LABEL=dfc2data2 /mnt/newdata"
   ```
   For xfs, use `mkfs.xfs -L dfc2data2` instead.
3. **Warm copy, while everything is still running.** Most of the data copies now. Run it on the server, inside `tmux`:
   ```bash
   sudo rsync -aHAX --numeric-ids --info=progress2 /data/ /mnt/newdata/
   ```
4. **Downtime starts.** Stop everything that writes to `/data` (on the server):
   ```bash
   docker ps --format '{{.Names}}' > ~/running-containers.txt; docker stop $(docker ps -q)
   ```
   If Docker's data directory is on `/data` (condition 3), also run `sudo systemctl stop docker docker.socket`.
5. **Final copy, with a strict comparison.** It removes anything deleted since step 3, and compares file times to the nanosecond (`--modify-window=-1`, rsync 3.2 or later). Otherwise a database file changed within the same second as the warm copy could be silently skipped. On older rsync, use `--checksum`, which is slower:
   ```bash
   sudo rsync -aHAX --numeric-ids --delete --modify-window=-1 /data/ /mnt/newdata/
   ```
6. **Switch the mount.** In `/etc/fstab`:
   - point `/data` at `LABEL=dfc2data2`, keeping the **same filesystem type and mount options** as the old line
   - keep the old line **commented out**

   Then reload and remount:
   ```bash
   sudo systemctl daemon-reload && sudo umount /mnt/newdata && sudo umount /data && sudo mount /data && df -h /data
   ```
7. **Start everything again:** start Docker if it was stopped, then
   ```bash
   docker start $(cat ~/running-containers.txt)
   ```
   **Downtime ends.**
8. **Reboot test** (recommended, a few more minutes of downtime): reboot from AWS or the **Reboot EC2** workflow. Check that `/data` comes back from the new disk (`df -h /data` shows ~250 GB, `lsblk` shows the label) and that all containers are up.

### 3. Check, then remove the old disk (after at least a week)
- **Checks:**
  - sites up (Monitor uptime, #25)
  - Airflow DAG runs succeed
  - the monthly backup ran (Monitor DB backups, #25)
  - `df -h /data` looks as expected
- **Then:**
  1. Check that the old disk is **not mounted** anymore (it was unmounted in step 2.6, and its fstab line is commented out):
     ```bash
     bin/apps-dfc2.py ssh "lsblk -o NAME,SIZE,SERIAL,MOUNTPOINT; grep -v '^#' /etc/fstab"
     ```
     The 500 GB disk must have no mount point, and no active fstab line may refer to it.
  2. Take a final snapshot of the old disk.
  3. Set `keep_old_data_volume = false` in `modules.tf`, in a PR.
  4. Apply **only** the old disk:
     ```bash
     terraform apply -target='module.dfc2.aws_volume_attachment.main_docker[0]' -target='module.dfc2.aws_ebs_volume.main_docker[0]'
     ```
     The plan must destroy **only** those two, and change nothing on the instance.

## Rollback
- **During or after step 2, while the old disk still exists:**
  1. Stop the containers.
  2. Restore the old `/data` line in `/etc/fstab`, run `systemctl daemon-reload`, and remount.
  3. Start the containers.

  The old disk is untouched until step 3. ⚠️ Anything written to `/data` **after** the switch (DB changes, new Airflow logs, uploads) exists only on the new disk. Rolling back loses it, unless you copy it back first.
- **After step 3:** restore from the final snapshot (EC2 → Snapshots → Create volume → attach as `/dev/sdf`).
