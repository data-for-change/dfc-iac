data "cloudflare_zone" "infrastructure_root_domain" {
  name = var.infrastructure_root_domain
}

resource "cloudflare_record" "main_docker" {
  zone_id = data.cloudflare_zone.infrastructure_root_domain.id
  name    = "${var.name_prefix}docker-main"
  value   = aws_eip.main_docker.public_ip
  type    = "A"
  allow_overwrite = false
  timeouts {}
}

resource "cloudflare_record" "main_docker_target" {
  zone_id = data.cloudflare_zone.infrastructure_root_domain.id
  name    = "*${var.name_prefix == "" ? "" : ".${trim(var.name_prefix,"-")}"}"
  value   = "${cloudflare_record.main_docker.name}.${data.cloudflare_zone.infrastructure_root_domain.name}"
  type    = "CNAME"
}

# explicit records win over the dfc server's "*" wildcard, so a service can move to this server
resource "cloudflare_record" "extra_hostnames" {
  for_each = toset(var.extra_hostnames)
  zone_id = data.cloudflare_zone.infrastructure_root_domain.id
  name    = each.value
  value   = "${cloudflare_record.main_docker.name}.${data.cloudflare_zone.infrastructure_root_domain.name}"
  type    = "CNAME"
}

output "main_docker_hostname" {
  value = "${cloudflare_record.main_docker.name}.${data.cloudflare_zone.infrastructure_root_domain.name}"
}
