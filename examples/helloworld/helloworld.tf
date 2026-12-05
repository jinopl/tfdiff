# helloworld.tf — a debugging playground for `tfdiff plan`
#
# It uses only the built-in `terraform_data` resource, so it needs no providers,
# no cloud account and no credentials. Everything lives in local state.
#
# One variable, `stage`, switches between two versions of the "infrastructure".
# Apply stage 1, then plan stage 2, and you get every kind of change at once:
#
#   cd examples/helloworld
#   terraform init
#   terraform apply -auto-approve                       # stage 1 = "current"
#   ../../bin/tfdiff plan -- -var stage=2               # stage 2 = "target"
#   ../../bin/tfdiff plan --all -- -var stage=2         # include unchanged attrs
#
# More things to try:
#   ../../bin/tfdiff plan -- -var stage=2 -var greeting="Hola"     # change a single value
#   ../../bin/tfdiff plan -- -replace=terraform_data.hello         # forced replace (by request)
#   ../../bin/tfdiff plan -- -var stage=2 -target=terraform_data.server  # one resource only
#   ../../bin/tfdiff plan -- -destroy                              # everything to destroy
#   ../../bin/tfdiff plan -o stage2.tfplan -- -var stage=2         # save, then: terraform apply stage2.tfplan
#   terraform show -json stage2.tfplan > stage2.json && python3 ../../lib/plan_view.py stage2.json
#
# Reset back to the start:  terraform apply -auto-approve -var stage=1
# Clean up completely:      terraform destroy -auto-approve && rm -rf .terraform* terraform.tfstate*
#
# What each resource demonstrates (stage 1 -> stage 2):
#   hello            simple string update               ~ update in-place
#   server           every value type: string, number,  ~ update in-place
#                    bool, list, map, nested object,
#                    null -> value, value -> null
#   network          triggers_replace changes           -/+ replace ("# forces replacement")
#   secrets          sensitive variable                 masked as (sensitive value)
#   config_file      multi-line heredoc + long string   wrapped cells
#   users["..."]     for_each: key removed / added      - destroy, + create
#   feature_flag[0]  count 1 -> 0                       - destroy ("count index out of range")
#   new_service[0]   count 0 -> 1                       + create
#   stable           never changes                      hidden (shown with --all)
#   outputs          plain, unknown and sensitive       Outputs table

terraform {
  required_version = ">= 1.5"
}

# ------------------------------------------------------------------ inputs

variable "stage" {
  description = "1 = current infrastructure, 2 = target infrastructure"
  type        = number
  default     = 1

  validation {
    condition     = contains([1, 2], var.stage)
    error_message = "stage must be 1 or 2."
  }
}

variable "greeting" {
  description = "Override the greeting to see a single-attribute diff"
  type        = string
  default     = null
}

variable "api_token" {
  description = "Fake secret, used to check that tfdiff never prints it"
  type        = string
  default     = "hello-fake-token-123"
  sensitive   = true
}

locals {
  target = var.stage == 2

  greeting = coalesce(var.greeting, local.target ? "Hello, World! (v2)" : "Hello, World!")
  region   = local.target ? "us-east-1" : "eu-west-1"
  users    = local.target ? toset(["alice", "carol"]) : toset(["alice", "bob"])
  replicas = local.target ? 3 : 1
}

# ------------------------------------------------------------------ resources

# Simplest case: one string attribute changes.
resource "terraform_data" "hello" {
  input = local.greeting
}

# All the value types side by side, so you can see how each one is flattened and compared.
resource "terraform_data" "server" {
  input = {
    name     = "hello-server"                      # unchanged (hidden unless --all)
    size     = local.target ? "large" : "small"    # string
    replicas = local.replicas                      # number
    public   = local.target                        # bool
    ports    = local.target ? [80, 443] : [80]     # list grows: ports[1] is added
    dns      = local.target ? [] : ["old.example"] # list shrinks to empty
    owner    = local.target ? "team-web" : null    # null -> value
    retired  = local.target ? null : "2026-01-01"  # value -> null
    tags = {                                       # map: one changed, one added, one removed
      env     = local.target ? "prod" : "dev"
      team    = "platform"
      version = local.target ? "2" : null
      legacy  = local.target ? null : "yes"
    }
    health_check = { # nested object
      path     = local.target ? "/healthz" : "/"
      interval = 30
      thresholds = {
        healthy   = local.target ? 2 : 3
        unhealthy = 3
      }
    }
  }
}

# Changing anything in triggers_replace destroys and recreates the resource.
resource "terraform_data" "network" {
  input            = { region = local.region, cidr = "10.0.0.0/16" }
  triggers_replace = [local.region]
}

# Sensitive values must show as (sensitive value), never in plain text,
# including in `output`, which Terraform itself does not mark as sensitive.
resource "terraform_data" "secrets" {
  input = {
    token_version = local.target ? 2 : 1
    token         = local.target ? "${var.api_token}-rotated" : var.api_token
  }
}

# Multi-line and very long strings, to check that cells wrap.
resource "terraform_data" "config_file" {
  input = {
    content     = <<-EOT
      server {
        listen ${local.target ? 443 : 80};
        server_name hello.example.com;
        ${local.target ? "ssl_certificate /etc/ssl/hello.pem;" : "# no tls yet"}
      }
    EOT
    description = "${local.greeting} This description is deliberately long so that it does not fit in a single table cell and has to wrap onto several lines in narrow terminals."
  }
}

# for_each: "bob" is destroyed and "carol" is created; "alice" stays as it is.
resource "terraform_data" "users" {
  for_each = local.users
  input    = { name = each.key, shell = "/bin/bash" }
}

# count 1 -> 0: destroyed because the count index is out of range.
resource "terraform_data" "feature_flag" {
  count = local.target ? 0 : 1
  input = { flag = "beta-ui", enabled = true }
}

# count 0 -> 1: a brand-new resource (CURRENT column is empty).
resource "terraform_data" "new_service" {
  count = local.target ? 1 : 0
  input = { name = "metrics", port = 9100 }
}

# Never changes; shows up only with --all.
resource "terraform_data" "stable" {
  input = "I never change"
}

# A check block: a failing assertion is a warning, not an error, and
# tfdiff plan prints it above the table. It fails in stage 2 on purpose.
check "replicas_within_budget" {
  assert {
    # Uses a local, not terraform_data.server: during plan Terraform skips checks
    # that read resources with pending changes (they are evaluated at apply).
    condition     = local.replicas <= 2
    error_message = "Demo warning from helloworld.tf: replicas is ${local.replicas}, the budget allows at most 2."
  }
}

# ------------------------------------------------------------------ outputs

output "greeting" {
  description = "Known at plan time: shows CURRENT -> TARGET"
  value       = local.greeting
}

output "server_summary" {
  description = "Depends on resource output: shows (known after apply)"
  value       = terraform_data.server.output
}

output "user_names" {
  value = sort(tolist(local.users))
}

output "api_token" {
  value     = terraform_data.secrets.input.token
  sensitive = true
}
