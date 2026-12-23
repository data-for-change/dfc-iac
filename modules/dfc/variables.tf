variable "infrastructure_root_domain" {
  type = string
  sensitive = true
}

variable "name_prefix" {
  type = string
  default = ""
}

variable "vpc_id" {
  type = string
  default = ""
}

variable "subnet_cidr" {
  type = string
  default = "172.31.32.0/20"
}

variable "security_group_id" {
  type = string
  default = ""
}

variable "vault_policies" {
  type = list(string)
  default = [
    "readonly"
  ]
}

variable "vault_approles" {
  type = list(string)
  default = [
    "terraform_readonly"
  ]
}

variable "extra_hostnames" {
  type = list(string)
  default = []
  description = "extra CNAMEs in the infrastructure root domain pointing to this server, e.g. vault"
}

variable "instance_type" {
  type = string
  default = "m6a.large"
}

variable "cpu_credits" {
  type = string
  default = "unlimited"
  description = "only used for burstable (t*) instance types: unlimited or standard"
}

variable "aws_default_ssh_key_name" {
  type = string
  default = null
}
