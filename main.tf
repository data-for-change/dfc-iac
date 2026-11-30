terraform {
  # everyone (CI and local runs) must use the same minor version: an apply with a newer Terraform can
  # write the shared state in a format an older one can't read. Upgrade CI (ci.yml) and this together.
  required_version = "~> 1.17.2"
  backend "pg" {}
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "4.31.0"
    }
    kubernetes = {
      source = "hashicorp/kubernetes"
      version = "2.13.1"
    }
    cloudflare = {
      source = "cloudflare/cloudflare"
      version = "3.23.0"
    }
    null = {
      source = "hashicorp/null"
      version = "3.1.1"
    }
  }
}

provider "aws" {
  region = "eu-central-1"
}

provider "cloudflare" {
  api_token = var.cloudflare_api_token
}
