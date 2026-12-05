#!/usr/bin/env bash
# Regenerate a real-provider plan fixture, fully offline:
#
#   tests/gen_fixture.sh gcp          -> tests/fixtures/gcp_plan.json
#   tests/gen_fixture.sh databricks   -> tests/fixtures/databricks_plan.json
#
#   1. plan stage 1 (current) and turn it into a fake local state
#   2. re-plan stage 1 against that state until it settles (resolves
#      cross-resource references such as node_pool.cluster -> cluster.id)
#   3. plan stage 2 (target) with -refresh=false and save the plan JSON
#
# Needs terraform; init downloads the provider on first run
# (hashicorp/google ~42 MB, databricks/databricks ~32 MB).
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
NAME="${1:?usage: gen_fixture.sh <example name, e.g. gcp or databricks>}"
[[ -f "$ROOT/examples/$NAME/main.tf" ]] || { echo "no examples/$NAME/main.tf" >&2; exit 1; }
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

cp "$ROOT/examples/$NAME/main.tf" "$WORK/"
cd "$WORK"
tf() { terraform "$@" -input=false -no-color; }

tf init >/dev/null
terraform providers schema -json >schema.json

tf plan -refresh=false -out=s1.tfplan >/dev/null
for i in 1 2 3 4; do
  terraform show -json s1.tfplan >s1.json
  python3 -I "$ROOT/tests/plan_to_state.py" s1.json schema.json >terraform.tfstate.new
  mv terraform.tfstate.new terraform.tfstate
  if tf plan -refresh=false -detailed-exitcode -out=s1.tfplan >/dev/null; then
    echo "stage 1 state settled after $i pass(es)" >&2
    break
  fi
  [[ $i == 4 ]] && { echo "stage 1 state did not settle" >&2; tf plan -refresh=false >&2; exit 1; }
done

tf plan -refresh=false -var stage=2 -out=s2.tfplan >"$WORK/s2.log"
grep -A8 '^Warning:' "$WORK/s2.log" >&2 || true
terraform show -json s2.tfplan | python3 -m json.tool >"$ROOT/tests/fixtures/${NAME}_plan.json"
echo "wrote tests/fixtures/${NAME}_plan.json" >&2
