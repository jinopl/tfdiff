# tfdiff

[![CI](https://github.com/jinopl/tfdiff/actions/workflows/ci.yml/badge.svg)](https://github.com/jinopl/tfdiff/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/jinopl/tfdiff)](https://github.com/jinopl/tfdiff/releases/latest)

`tfdiff` shows Terraform plan changes side by side: **CURRENT | TARGET**.

## Layout

```
tfdiff/
├── .github/workflows/  # ci.yml (tests on every push/PR), release.yml (publish on v* tags)
├── build.sh            # builds dist/tfdiff, the single file to ship
├── bin/tfdiff          # run from source (same as dist/tfdiff)
├── lib/
│   ├── cli.py          # commands and options; runs terraform plan / show -json
│   ├── plan_view.py    # renders the side-by-side tables
│   └── plan_diff.py    # before/after diff, with list matching by identity
├── examples/
│   ├── helloworld/     # no-provider playground: every change type in one plan
│   ├── gcp/            # Cloud Armor, Cloud SQL, GKE (google provider, runs offline)
│   ├── databricks/     # clusters, jobs, SQL warehouse, UC grants, permissions, secrets
│   └── demo/           # smaller terraform_data demo
└── tests/              # unit tests, real plan fixtures, fixture generator
```

## Install

`tfdiff` ships as one executable file: a Python zipapp, standard library only,
no pip packages. You need Python >= 3.8 (`python3`) and `terraform` on PATH.

Download the latest release:

```bash
curl -fsSL -o ~/.local/bin/tfdiff https://github.com/jinopl/tfdiff/releases/latest/download/tfdiff
```

```bash
chmod +x ~/.local/bin/tfdiff && tfdiff version && tfdiff check
```

To verify the download, compare `sha256sum ~/.local/bin/tfdiff` with the release's `tfdiff.sha256`.

Or build it yourself (runs the tests, then writes `dist/tfdiff` and `dist/tfdiff.sha256`):

```bash
./build.sh
```

## `tfdiff plan`

Runs `terraform plan` and shows each changed resource as a table:

```
  ~ google_compute_security_policy.edge  (update in-place)
      ATTRIBUTE                                        │ CURRENT      │ TARGET
    ───────────────────────────────────────────────────┼──────────────┼─────────────────
    + rule[priority=1000].match.config.src_ip_ranges   │              │ "172.16.0.0/12"
    + rule[priority=1500].action                       │              │ "allow"
    ~ rule[priority=2000].action                       │ "deny(403)"  │ "deny(404)"

-/+ google_sql_database_instance.reporting  (replace; an attribute change forces replacement)
    ~ region                    │ "europe-west1"  │ "europe-west4"
                                │                 │ # forces replacement
      (41 computed attributes)  │                 │ (known after apply)

Plan: 0 to add, 5 to change, 1 to replace, 0 to destroy.
```

```bash
tfdiff plan                                   # plan the current directory
tfdiff plan -C infra/prod -o prod.tfplan      # keep the plan to apply later
tfdiff plan -- -var-file=prod.tfvars          # anything after -- goes to terraform plan
tfdiff plan -f prod.tfplan --all              # view an existing plan, incl. unchanged attrs
terraform show -json x.tfplan | python3 lib/plan_view.py   # renderer on its own
```

### How changes are displayed

- Markers: `+` added, `-` removed, `~` changed, `-/+` replace, `<=` data read.
- Nested values become paths: `settings.ip_configuration.authorized_networks[name=ci].value`.
- **Lists are matched by identity, not position.** Adding one entry shows one `+` row
  instead of shifting every entry after it:
  - plain lists (IPs, CIDRs, ports, members) are compared by value, and a reorder is not a change;
  - lists of blocks are paired by a key, the first one that exists and is unique:
    - GCP: `priority` (Cloud Armor), `name` (authorized networks, database flags,
      node pools), `display_name` (GKE CIDR blocks);
    - Databricks: `task_key` (job tasks, depends_on), `job_cluster_key`, `principal`
      (grants), whichever of `group_name` / `user_name` / `service_principal_name` is set
      (permissions), and package name without version (`library[pypi=requests]`,
      so a version bump is one `~` row);
    - generic: `key`, `role`, `cidr_block`, `value`, `id`, `type`;
  - the key isn't repeated as its own row when the label already shows it;
  - single blocks like `match`, `config` and `settings` drop the `[0]`.
- Provider noise is hidden (use `--all` to see everything):
  - `null` ↔ `""` / `false` / `0` / `[]` (the google provider treats these as the same);
  - `effective_labels` / `terraform_labels` copies when the real label row is shown;
  - on a replacement, computed `(known after apply)` attributes fold into one line.
- Sensitive values print as `(sensitive value)`. Copies of a sensitive value are masked
  too, because Terraform doesn't always mark them. The temporary plan JSON holds secrets
  in plain text, so it is kept in a private temp dir and deleted on exit.
- Terraform warnings (deprecations, failed `check` blocks) are printed above the tables.

## Examples

**No provider needed:** [examples/helloworld/helloworld.tf](examples/helloworld/helloworld.tf)

```bash
cd examples/helloworld
terraform init && terraform apply -auto-approve      # stage 1 = current
../../bin/tfdiff plan -- -var stage=2                # stage 2 = target
```

**GCP:** [examples/gcp/main.tf](examples/gcp/main.tf) covers Cloud Armor rules,
Cloud SQL (tier, flags, authorized networks, region replace) and GKE (authorized
networks, node pool). It can't be applied without a GCP project. Instead,
`tests/gen_fixture.sh gcp` plans it fully offline (fake token, generated state,
`-refresh=false`) and writes `tests/fixtures/gcp_plan.json`:

```bash
tests/gen_fixture.sh gcp                             # downloads hashicorp/google (~42 MB) on first run
python3 lib/plan_view.py tests/fixtures/gcp_plan.json
```

**Databricks (on GCP):** [examples/databricks/main.tf](examples/databricks/main.tf)
covers a cluster (runtime upgrade, autoscale, spark_conf, libraries), a job (a task
inserted mid-pipeline, cron, job cluster), a SQL warehouse, Unity Catalog schema
and grants (catalog move forces replacement), cluster permissions and a secret.
It works the same way, fully offline:

```bash
tests/gen_fixture.sh databricks                      # downloads databricks/databricks (~32 MB) on first run
python3 lib/plan_view.py tests/fixtures/databricks_plan.json
```

Set `TF_PLUGIN_CACHE_DIR=$HOME/.terraform.d/plugin-cache` to download each provider only once.

## `tfdiff check`

Verifies terraform is on PATH.

## Tests

```bash
python3 -m unittest discover -s tests
```

## CI and releases

- **CI** (`.github/workflows/ci.yml`) runs on every push to `main` and every pull request:
  - unit tests on Python 3.8, 3.10, 3.12 and 3.13, plus a build and smoke test of `dist/tfdiff`;
  - an end-to-end run: real `terraform` applies `examples/helloworld` stage 1, then
    `tfdiff plan` shows stage 2, checking the summary line and that no secret leaks.
- **Release** (`.github/workflows/release.yml`) runs when a `v*` tag is pushed. It reruns
  CI, checks that the tag matches `__version__` in `lib/cli.py`, builds `dist/tfdiff`, and
  publishes a GitHub Release with `tfdiff` and `tfdiff.sha256` attached.

To release a new version:

1. Bump `__version__` in `lib/cli.py`, for example to `0.3.0`, then commit and push.
2. Tag that commit and push the tag:

```bash
git tag -a v0.3.0 -m "tfdiff v0.3.0" && git push origin v0.3.0
```

The release appears under Releases in a few minutes, and the
`releases/latest/download/tfdiff` link above picks it up automatically.

## License

MIT. See [LICENSE](LICENSE).
