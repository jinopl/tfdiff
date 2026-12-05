#!/usr/bin/env python3
"""Build a fake Terraform state (v4) from a plan, so a second plan can run
offline with -refresh=false and show real updates instead of creates.

Usage: plan_to_state.py <plan.json> <providers-schema.json> > terraform.tfstate

Values only known after apply (ids, IP ranges GCP assigns, ...) get a
placeholder of the right type from the provider schema, the way a real
apply would fill them in. Without that, Optional+Computed attributes stay
null and the next plan shows false "forces replacement" changes.
Used by tests/gen_fixture.sh; not needed for normal tfdiff use.
"""
import json
import sys
import uuid


def fake(ty, key, label):
    if ty == "string":
        return "fake-%s-%s" % (label, key)
    if ty == "number":
        return 0
    if ty == "bool":
        return False
    kind = ty[0]
    if kind in ("list", "set"):
        return []
    if kind == "map":
        return {}
    if kind == "object":
        return {k: None for k in ty[1]}
    return None


def fill_type(value, unknown, ty, key, label):
    """Fill unknowns inside an attribute of type `ty`."""
    if unknown is True:
        return fake(ty, key, label)
    if not unknown or value is None or isinstance(ty, str):
        return value
    kind, inner = ty[0], ty[1]
    if kind in ("list", "set") and isinstance(unknown, list):
        return [fill_type(v, unknown[i] if i < len(unknown) else False, inner, key, label)
                for i, v in enumerate(value)]
    if kind == "map" and isinstance(unknown, dict):
        return {k: fill_type(v, unknown.get(k), inner, k, label) for k, v in value.items()}
    if kind == "object" and isinstance(unknown, dict):
        return {k: fill_type(v, unknown.get(k), inner.get(k, "string"), k, label)
                for k, v in value.items()}
    return value


def fill_block(values, unknown, block, label):
    if not isinstance(values, dict) or not isinstance(unknown, dict):
        return values
    out = dict(values)
    attrs = block.get("attributes", {})
    blocks = block.get("block_types", {})
    for key, unk in unknown.items():
        if key in attrs:
            ty = attrs[key]["type"] if "type" in attrs[key] else ["object", {}]
            out[key] = fill_type(out.get(key), unk, ty, key, label)
        elif key in blocks:
            nested = blocks[key]["block"]
            cur = out.get(key)
            if unk is True:
                out[key] = []
            elif isinstance(cur, list) and isinstance(unk, list):
                out[key] = [fill_block(v, unk[i] if i < len(unk) else {}, nested, label)
                            for i, v in enumerate(cur)]
            elif isinstance(cur, dict):
                out[key] = fill_block(cur, unk, nested, label)
    return out


def sensitive_paths(marks, steps=()):
    """after_sensitive structure -> state v4 `sensitive_attributes` paths."""
    if marks is True:
        return [list(steps)]
    out = []
    if isinstance(marks, dict):
        for k, v in marks.items():
            out += sensitive_paths(v, steps + ({"type": "get_attr", "value": k},))
    elif isinstance(marks, list):
        for i, v in enumerate(marks):
            out += sensitive_paths(v, steps + ({"type": "index", "value": {"value": i, "type": "number"}},))
    return out


def walk_modules(module):
    yield from module.get("resources", [])
    for child in module.get("child_modules", []):
        yield from walk_modules(child)


def main(plan_path, schema_path):
    with open(plan_path) as fh:
        plan = json.load(fh)
    with open(schema_path) as fh:
        schemas = json.load(fh)["provider_schemas"]
    unknown_by_addr = {rc["address"]: rc["change"].get("after_unknown") or {}
                       for rc in plan.get("resource_changes", [])}
    sensitive_by_addr = {rc["address"]: rc["change"].get("after_sensitive") or {}
                         for rc in plan.get("resource_changes", [])}

    grouped = {}
    for res in walk_modules(plan["planned_values"]["root_module"]):
        if res["mode"] != "managed":
            continue
        provider = res["provider_name"]
        rschema = schemas[provider]["resource_schemas"][res["type"]]
        label = "%s-%s" % (res["type"].replace("_", "-"), res["name"])
        attrs = fill_block(res["values"], unknown_by_addr.get(res["address"], {}),
                           rschema["block"], label)
        inst = {"schema_version": rschema.get("version", 0), "attributes": attrs,
                "sensitive_attributes": sensitive_paths(sensitive_by_addr.get(res["address"], {}))}
        if "index" in res:
            inst["index_key"] = res["index"]
        grouped.setdefault((res["address"].split("[")[0]), {
            "mode": "managed", "type": res["type"], "name": res["name"],
            "provider": 'provider["%s"]' % provider, "instances": [],
        })["instances"].append(inst)

    json.dump({
        "version": 4,
        "terraform_version": plan["terraform_version"],
        "serial": 1,
        "lineage": str(uuid.uuid4()),
        "outputs": {},
        "resources": list(grouped.values()),
        "check_results": None,
    }, sys.stdout, indent=2)


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    main(*sys.argv[1:])
