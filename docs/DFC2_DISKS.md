# dfc2 disks: remove the unused 500 GB data disk, grow the root disk to 150 GB

- **Saving:** about **$43/month**: −500 GB (~$48) + 50 GB (~$5) of gp3 (~$0.095/GB-month, eu-central-1, estimate).
- **Downtime:** none. Nothing uses the data disk, and EBS grows the root disk while the server runs.
- **No snapshot needed:** the data disk was never written (see below), so there's nothing to keep.

## Why

The `dfc` module attaches a 500 GB data disk (`/dev/sdf`) to every server. On dfc it holds `/data`. On dfc2 it was never set up, and dfc2 keeps `/data` on its 100 GB root disk:

| Checked on 2026-11-30 (read-only) | Result |
|---|---|
| `lsblk`, `/etc/fstab` | `nvme1n1` (500 G): no filesystem, no mount point, not in `fstab`. `/data` and `/var/lib/docker` are on `/` |
| `fuser`, `lsof`, holders, `pvs`, `mdstat`, `swapon`, systemd/udev/cron, container `Devices`/`Privileged` | nothing uses it |
| `/sys/block/nvme1n1/stat` | 0 writes since the last boot (2026-11-06) |
| CloudWatch `VolumeWriteBytes`, daily, since it was created (2026-02-12) | 292 data points, **max 0.0 bytes**: never written |
| `describe-volumes` | `vol-06379671cc3d0ac92`, created blank (no snapshot), not encrypted |

Reads of the disk return random-looking bytes. EBS can return that for blocks that were never written, so it isn't data.

The root disk is 75% full (25 GB free): `/data` (~35 GB: the DB ~22 GB, Airflow logs ~13 GB) and Docker images (~34 GB). dfc-iac#37 trims the logs and old images; 50 GB more gives room to grow.

## The code

In `modules/dfc/main_docker.tf`:
- **The data disk and its attachment only exist on dfc** (`count = var.name_prefix == "" ? 1 : 0`). `moved` blocks move dfc's existing ones to `[0]`, so dfc's disk isn't touched.
- **dfc2's root disk:** `volume_size` 100 → 150.

## Rules

- **Never run an untargeted `terraform apply`.** The full plan also contains unrelated changes, e.g. 3 DKIM records. Use the targets below and **read the plan before typing `yes`**.
- **Use Terraform 1.17.x**, the same as CI (`required_version` in `main.tf`).
- **ModifyVolume:** after the root disk grows, AWS allows the next size change of that disk only after about 6 hours.

## Steps

**1. Prepare,** from an up-to-date `main`:
```bash
git checkout main && git pull
```
```bash
terraform version
```
It must say `Terraform v1.17.x`.
```bash
terraform init -reconfigure "-backend-config=$(bin/get_backend_config.py)"
```
```bash
eval "$(bin/get_secret_envvars.py)"
```

**2. Check, once more, that the disk is unused** (read-only). All sections must be empty and `writes: 0`:
```bash
bin/apps-dfc2.py ssh "lsblk -o NAME,SIZE,FSTYPE,MOUNTPOINT /dev/nvme1n1; grep -E 'nvme1n1|sdf' /etc/fstab; sudo fuser -vm /dev/nvme1n1 2>&1; ls /sys/block/nvme1n1/holders/; awk '{print \"writes:\",\$7}' /sys/block/nvme1n1/stat"
```

**3. Remove the data disk.**
```bash
terraform apply -target=module.dfc2.aws_volume_attachment.main_docker -target=module.dfc2.aws_ebs_volume.main_docker
```
Type `yes` only if the plan says **`0 to add, 0 to change, 2 to destroy`**, and the 2 are:
- `module.dfc2.aws_volume_attachment.main_docker[0]`: the attachment
- `module.dfc2.aws_ebs_volume.main_docker[0]`: the 500 GB disk, `vol-06379671cc3d0ac92`

Both are marked `(moved from …)` and `(because index [0] is out of range for count)`.
The plan also shows 2 lines `module.dfc.aws_ebs_volume.main_docker has moved to …[0]` and the same for `aws_volume_attachment`. That's expected: dfc's disk only gets a new address.
**Nothing on `module.dfc` may be destroyed or changed.** If it is, type `no`.
CI's plan for this change (run 46357405566) shows exactly this, plus the unrelated DKIM records and the root disk change.

Check:
```bash
bin/apps-dfc2.py ssh "lsblk -o NAME,SIZE,MOUNTPOINT"
```
`nvme1n1` (500 G) is gone. The root disk may now show up under a different `nvme` name, which is harmless.

**4. Grow the root disk.**
```bash
terraform apply -target=module.dfc2.aws_instance.main_docker
```
Type `yes` only if the plan says **`0 to add, 1 to change, 0 to destroy`**, and the only change is `root_block_device` `volume_size` `100 -> 150`, **updated in-place**.
If it says `must be replaced`, or shows other changes to the instance, type `no`.

Wait until AWS has finished resizing (a few minutes), then extend the partition and the filesystem on the server. Neither command needs a restart:
```bash
bin/apps-dfc2.py ssh "lsblk -o NAME,SIZE,MOUNTPOINT; findmnt -no SOURCE /"
```
Use the disk and partition that `/` is on, normally `/dev/nvme0n1` and partition `1`:
```bash
bin/apps-dfc2.py ssh "sudo growpart /dev/nvme0n1 1 && sudo resize2fs /dev/nvme0n1p1 && df -h /"
```
`df` must show about **146G** size and **about 75G** free.
If `growpart` says `NOCHANGE`, AWS hasn't finished resizing yet: wait a few minutes and run it again.

**5. Check that nothing changed for the apps:**
- Actions → **Monitor uptime** → Run workflow. It must pass.
- The next **CI** run on `main` shows no changes left for these resources.

## Rolling back
- **The data disk:** nothing to roll back, since it held no data. If a data disk is ever needed on dfc2, change the `count` back.
- **The root disk:** EBS disks can't shrink, so 150 GB is permanent. Shrinking it would mean moving to a new disk.
