# GCP playground for `tfdiff plan`: Cloud Armor, Cloud SQL and GKE.
#
# Nothing here talks to Google Cloud. The provider uses a fake access token,
# and the plans are made with -refresh=false against a generated local state.
# Regenerate the test fixture with:
#
#   tests/gen_fixture.sh gcp
#
# `stage` switches between current (1) and target (2) infrastructure. The
# stage 2 changes are the everyday ones: allow-list edits, a resize, a new
# rule, an upgrade, plus a few risky ones that tfdiff should flag.

terraform {
  required_version = ">= 1.5"
  required_providers {
    google = {
      source  = "hashicorp/google"
      version = "~> 8.0"
    }
  }
}

provider "google" {
  project      = "demo-project"
  region       = "europe-west1"
  access_token = "offline-fake-token" # never used: plans run without refresh
}

variable "stage" {
  type    = number
  default = 1
}

variable "db_password" {
  type      = string
  default   = "fake-db-password-1"
  sensitive = true
}

locals {
  t = var.stage == 2

  office_ranges = local.t ? ["172.16.0.0/12", "10.0.0.0/8", "192.168.0.0/16"] : ["10.0.0.0/8", "192.168.0.0/16"]
  blocked       = local.t ? ["198.51.100.0/24", "203.0.113.0/24"] : ["203.0.113.0/24"]
}

# ------------------------------------------------------------- Cloud Armor

resource "google_compute_security_policy" "edge" {
  name        = "edge-policy"
  description = "Edge WAF policy"

  # Allow the office ranges. Stage 2 adds a CIDR at the front of the list.
  rule {
    action   = "allow"
    priority = 1000
    match {
      versioned_expr = "SRC_IPS_V1"
      config {
        src_ip_ranges = local.office_ranges
      }
    }
    description = "office"
  }

  # Block known bad ranges. Stage 2 adds one range and switches to a 404.
  rule {
    action   = local.t ? "deny(404)" : "deny(403)"
    priority = 2000
    match {
      versioned_expr = "SRC_IPS_V1"
      config {
        src_ip_ranges = local.blocked
      }
    }
    description = "blocklist"
  }

  # Stage 2 adds a brand-new rule, and it allows the whole internet (should be flagged).
  dynamic "rule" {
    for_each = local.t ? [1] : []
    content {
      action   = "allow"
      priority = 1500
      match {
        versioned_expr = "SRC_IPS_V1"
        config {
          src_ip_ranges = ["0.0.0.0/0"]
        }
      }
      description = "temporary open access"
    }
  }

  rule {
    action   = "deny(403)"
    priority = 2147483647
    match {
      versioned_expr = "SRC_IPS_V1"
      config {
        src_ip_ranges = ["*"]
      }
    }
    description = "default deny"
  }
}

# ------------------------------------------------------------- Cloud SQL

resource "google_sql_database_instance" "main" {
  name             = "main-db"
  database_version = "POSTGRES_16"
  region           = "europe-west1"

  # Turning deletion protection off should be flagged.
  deletion_protection = local.t ? false : true

  settings {
    tier = local.t ? "db-custom-2-7680" : "db-custom-1-3840" # tier change restarts the instance

    ip_configuration {
      ipv4_enabled = true

      authorized_networks {
        name  = "office"
        value = "10.0.0.0/8"
      }

      dynamic "authorized_networks" {
        for_each = local.t ? [1] : []
        content {
          name  = "vpn"
          value = "172.16.0.0/12"
        }
      }

      authorized_networks {
        name  = "ci"
        value = local.t ? "192.0.2.10/32" : "192.0.2.0/24" # narrowed
      }
    }

    backup_configuration {
      enabled    = true
      start_time = local.t ? "03:00" : "02:00"
    }

    database_flags {
      name  = "max_connections"
      value = local.t ? "200" : "100"
    }
  }
}

# Moving region forces replacement: data loss unless migrated.
resource "google_sql_database_instance" "reporting" {
  name                = "reporting-db"
  database_version    = "MYSQL_8_0"
  region              = local.t ? "europe-west4" : "europe-west1"
  deletion_protection = false

  settings {
    tier = "db-f1-micro"
  }
}

resource "google_sql_user" "app" {
  name     = "app"
  instance = google_sql_database_instance.main.name
  password = local.t ? "${var.db_password}-rotated" : var.db_password
}

# ------------------------------------------------------------- GKE

resource "google_container_cluster" "primary" {
  name                     = "primary"
  location                 = "europe-west1"
  # Classic pattern: create with one node, then drop the default pool and use
  # google_container_node_pool. The provider marks this deprecated for new GKE
  # versions, which also checks that tfdiff surfaces provider warnings.
  remove_default_node_pool = true
  initial_node_count       = 1
  deletion_protection      = true

  master_authorized_networks_config {
    cidr_blocks {
      cidr_block   = "10.0.0.0/8"
      display_name = "office"
    }

    dynamic "cidr_blocks" {
      for_each = local.t ? [1] : []
      content {
        cidr_block   = "172.16.0.0/12"
        display_name = "vpn"
      }
    }

    cidr_blocks {
      cidr_block   = "192.0.2.0/24"
      display_name = "ci"
    }
  }

  resource_labels = {
    env  = "prod"
    team = local.t ? "platform-sre" : "platform"
  }
}

resource "google_container_node_pool" "general" {
  name     = "general"
  cluster  = google_container_cluster.primary.id
  location = "europe-west1"

  node_count = local.t ? 3 : 2

  node_config {
    machine_type = local.t ? "e2-standard-8" : "e2-standard-4"
    disk_size_gb = 100
    labels = {
      pool = "general"
    }
  }
}
