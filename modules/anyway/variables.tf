variable "dfc_main_docker_hostname" {
  type = string
}

variable "dfc_main_docker_ip" {
  type = string
}

variable "dfc2_main_docker_hostname" {
  type = string
}

variable "dfc2_main_docker_ip" {
  type = string
}

variable "moved_to_dfc2" {
  type = map(bool)
  default = {}
  description = "service name -> true once its DNS should point to dfc2 (see modules.tf)"
}
