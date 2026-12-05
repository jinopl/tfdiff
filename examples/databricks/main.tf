# Databricks (on GCP) playground for `tfdiff plan`: clusters, jobs, SQL
# warehouse, Unity Catalog grants, permissions and secrets.
#
# Nothing here talks to Databricks. The provider uses a fake host and token,
# and the plans are made with -refresh=false against a generated local state.
# Regenerate the test fixture with:
#
#   tests/gen_fixture.sh databricks
#
# `stage` switches between current (1) and target (2) configuration.

terraform {
  required_version = ">= 1.5"
  required_providers {
    databricks = {
      source  = "databricks/databricks"
      version = "~> 1.0"
    }
  }
}

provider "databricks" {
  host  = "https://1234567890123456.7.gcp.databricks.com"
  token = "dapi-offline-fake-token" # never used: plans run without refresh
}

variable "stage" {
  type    = number
  default = 1
}

variable "api_key" {
  type      = string
  default   = "fake-api-key-1"
  sensitive = true
}

locals {
  t = var.stage == 2
}

# ------------------------------------------------------------- compute

resource "databricks_cluster" "etl" {
  cluster_name            = "etl"
  spark_version           = local.t ? "16.4.x-scala2.12" : "15.4.x-scala2.12" # runtime upgrade
  node_type_id            = "n2-highmem-4"
  autotermination_minutes = local.t ? 30 : 60

  autoscale {
    min_workers = 2
    max_workers = local.t ? 8 : 4
  }

  spark_conf = {
    "spark.sql.shuffle.partitions"           = local.t ? "400" : "200"
    "spark.databricks.delta.preview.enabled" = "true"
  }

  custom_tags = {
    team = "data"
    cost = local.t ? "etl-prod" : "etl"
  }

  gcp_attributes {
    availability              = "PREEMPTIBLE_WITH_FALLBACK_GCP"
    zone_id                   = "europe-west1-b"
    local_ssd_count           = 1
    use_preemptible_executors = false
  }

  # Libraries are a set: stage 2 adds one and bumps another.
  library {
    pypi {
      package = local.t ? "requests==2.32.3" : "requests==2.31.0"
    }
  }

  library {
    pypi {
      package = "pandas==2.2.2"
    }
  }

  dynamic "library" {
    for_each = local.t ? [1] : []
    content {
      maven {
        coordinates = "com.databricks:spark-xml_2.12:0.18.0"
      }
    }
  }
}

resource "databricks_sql_endpoint" "bi" {
  name             = "bi-warehouse"
  cluster_size     = local.t ? "Medium" : "Small"
  max_num_clusters = local.t ? 3 : 1
  auto_stop_mins   = 20

  tags {
    custom_tags {
      key   = "team"
      value = "analytics"
    }
    custom_tags {
      key   = "env"
      value = local.t ? "prod" : "staging"
    }
  }
}

# ------------------------------------------------------------- jobs

resource "databricks_job" "nightly" {
  name = "nightly-pipeline"

  schedule {
    quartz_cron_expression = local.t ? "0 0 3 * * ?" : "0 0 2 * * ?"
    timezone_id            = "Europe/Brussels"
  }

  job_cluster {
    job_cluster_key = "shared"
    new_cluster {
      spark_version = "15.4.x-scala2.12"
      node_type_id  = "n2-standard-4"
      num_workers   = local.t ? 4 : 2
    }
  }

  task {
    task_key        = "ingest"
    job_cluster_key = "shared"
    notebook_task {
      notebook_path = "/Repos/data/pipeline/ingest"
      base_parameters = {
        source = local.t ? "gs://raw-v2" : "gs://raw"
      }
    }
  }

  # Stage 2 inserts a task in the middle of the pipeline.
  dynamic "task" {
    for_each = local.t ? [1] : []
    content {
      task_key        = "validate"
      job_cluster_key = "shared"
      depends_on {
        task_key = "ingest"
      }
      notebook_task {
        notebook_path = "/Repos/data/pipeline/validate"
      }
    }
  }

  task {
    task_key        = "transform"
    job_cluster_key = "shared"
    depends_on {
      task_key = local.t ? "validate" : "ingest"
    }
    notebook_task {
      notebook_path = "/Repos/data/pipeline/transform"
    }
  }

  email_notifications {
    on_failure = local.t ? ["data-oncall@example.com", "data-team@example.com"] : ["data-team@example.com"]
  }
}

# ------------------------------------------------------------- Unity Catalog

resource "databricks_schema" "bronze" {
  catalog_name = local.t ? "main_v2" : "main" # moving catalog forces replacement
  name         = "bronze"
  comment      = "raw ingested data"
  properties = {
    owner_team = "data"
  }
}

resource "databricks_grants" "bronze" {
  schema = "${databricks_schema.bronze.catalog_name}.bronze"

  grant {
    principal  = "data-engineers"
    privileges = local.t ? ["USE_SCHEMA", "SELECT", "MODIFY", "CREATE_TABLE"] : ["USE_SCHEMA", "SELECT", "MODIFY"]
  }

  grant {
    principal  = "analysts"
    privileges = ["USE_SCHEMA", "SELECT"]
  }

  dynamic "grant" {
    for_each = local.t ? [1] : []
    content {
      principal  = "ml-team"
      privileges = ["USE_SCHEMA", "SELECT"]
    }
  }
}

# ------------------------------------------------------------- access

resource "databricks_permissions" "etl_cluster" {
  cluster_id = databricks_cluster.etl.id

  access_control {
    group_name       = "data-engineers"
    permission_level = local.t ? "CAN_MANAGE" : "CAN_RESTART"
  }

  access_control {
    group_name       = "analysts"
    permission_level = "CAN_ATTACH_TO"
  }

  dynamic "access_control" {
    for_each = local.t ? [1] : []
    content {
      service_principal_name = "11111111-2222-3333-4444-555555555555"
      permission_level       = "CAN_RESTART"
    }
  }
}

resource "databricks_secret_scope" "app" {
  name = "app"
}

resource "databricks_secret" "api_key" {
  scope        = databricks_secret_scope.app.name
  key          = "api-key"
  string_value = local.t ? "${var.api_key}-rotated" : var.api_key
}
