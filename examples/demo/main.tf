# Demo config for `tfdiff plan`. Uses only the built-in terraform_data
# resource, so it needs no providers or cloud credentials.
#
#   terraform -chdir=examples/demo init && terraform -chdir=examples/demo apply -auto-approve
#   tfdiff plan -C examples/demo -- -var app_version=1.1.0 -var region=us-east-1 \
#       -var enable_cache=false -var enable_worker=true -var db_password=changed

terraform {
  required_version = ">= 1.5"
}

variable "app_version" {
  type    = string
  default = "1.0.0"
}

variable "replicas" {
  type    = number
  default = 2
}

variable "region" {
  type    = string
  default = "eu-west-1"
}

variable "db_password" {
  type      = string
  default   = "demo-only-password"
  sensitive = true
}

variable "enable_cache" {
  type    = bool
  default = true
}

variable "enable_worker" {
  type    = bool
  default = false
}

resource "terraform_data" "app" {
  input = {
    version  = var.app_version
    replicas = var.replicas
    tags = {
      team = "platform"
      env  = "dev"
    }
  }
}

# Changing the region forces this resource to be replaced.
resource "terraform_data" "network" {
  input            = { region = var.region, cidr = "10.0.0.0/16" }
  triggers_replace = [var.region]
}

resource "terraform_data" "db" {
  input = { size = "small", password = var.db_password }
}

resource "terraform_data" "cache" {
  count = var.enable_cache ? 1 : 0
  input = { engine = "redis", nodes = 1 }
}

resource "terraform_data" "worker" {
  count = var.enable_worker ? 1 : 0
  input = { queue = "jobs", concurrency = 4 }
}

output "app_version" {
  value = var.app_version
}

output "app" {
  value = terraform_data.app.output
}
