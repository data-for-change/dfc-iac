# Moving the dfc server's services to dfc2, one at a time (docs/DECOMMISSION_DFC.md).
# Each flag points that service's DNS at dfc2 instead of dfc. All false = no change.
# Flip one runbook step's flags per PR, only after that step's data move is done, and apply ONLY the
# -target addresses given in the runbook (never an untargeted apply or -target=module.anyway).
locals {
  moved_to_dfc2 = {
    redash  = false # redash.<infrastructure root domain>
    vault   = false # vault.<infrastructure root domain>
    airflow = false # airflow.anyway.co.il + airflow-data.anyway.co.il
    reports = false # reports.anyway.co.il
    ws      = false # ws.anyway.co.il (looks unused, see the runbook)
    oway    = false # oway.org.il + www.oway.org.il
  }
}

module "anyway" {
  source = "./modules/anyway"
  moved_to_dfc2 = local.moved_to_dfc2
  dfc_main_docker_hostname = module.dfc.main_docker_hostname
  dfc_main_docker_ip = module.dfc.main_docker_ip
  dfc2_main_docker_hostname = module.dfc2.main_docker_hostname
  dfc2_main_docker_ip = module.dfc2.main_docker_ip
}

# these nameservers need to be set manually in LiveDNS domain management
#output "anyway_co_il_ns_servers" {value = module.anyway.anyway_co_il_ns_servers}
#output "oway_org_il_ns_servers" {value = module.anyway.oway_org_il_ns_servers}

module "dfc" {
  source = "./modules/dfc"
  infrastructure_root_domain = var.infrastructure_root_domain
}

module "dfc2" {
  source = "./modules/dfc"
  infrastructure_root_domain = var.infrastructure_root_domain
  name_prefix = "dfc2-"
  # was m6a.large (2 vCPU, 8 GiB); see the merge conditions in the PR that changed this
  instance_type = "t3a.large"
  # explicit CNAMEs that override the dfc server's "*" wildcard record, for services moved to dfc2
  extra_hostnames = [for name in ["redash", "vault"] : name if local.moved_to_dfc2[name]]
  # smaller data disk, see docs/DFC2_DATA_DISK.md for when and how. Both lines as below = no change.
  # step 1: set new_data_volume_size (e.g. 250), step 3 (after the copy and a week of checks): keep_old_data_volume = false
  new_data_volume_size = null
  keep_old_data_volume = true
  vpc_id = "vpc-028a1b06928595f30"
  subnet_cidr = "172.31.48.0/20"
  security_group_id = "sg-00ae1cb00f5f12fe5"
  vault_policies = []
  vault_approles = []
  aws_default_ssh_key_name = var.aws_default_ssh_key_name
}
