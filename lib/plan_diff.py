"""Structural diff of one resource change (before vs after) into display rows.

Lists are matched by identity instead of position:

* lists of plain values (IP ranges, ports, members) are compared as values,
  so inserting one CIDR shows one `+` row, not a shifted list;
* lists of blocks are paired by an identity key, such as Cloud Armor
  `rule[priority=1000]`, Cloud SQL `authorized_networks[name=office]` or
  `database_flags[name=max_connections]`, GKE `cidr_blocks[display_name=vpn]`,
  Databricks `task[task_key=ingest]`, `grant[principal=analysts]`,
  `access_control[group_name=analysts]` and `library[pypi=requests]`;
* single-item blocks (GCP's many MaxItems=1 blocks) drop the `[0]`:
  `match.config.src_ip_ranges` instead of `match[0].config[0].src_ip_ranges`.
"""
import json
import re

ABSENT = object()  # attribute does not exist on that side

def field(name):
    def ident(x):
        v = x.get(name)
        return (name, v) if is_scalar(v) and v is not None else None
    return ident


def first_set(*names):
    """Databricks access_control: whichever principal field is set."""
    def ident(x):
        for n in names:
            v = x.get(n)
            if isinstance(v, str) and v:
                return (n, v)
        return None
    return ident


def library(x):
    """Databricks library: package name without version (pypi=requests, maven=group:artifact)."""
    for kind, fld in (("pypi", "package"), ("maven", "coordinates"), ("cran", "package")):
        blk = x.get(kind)
        if isinstance(blk, list) and blk and isinstance(blk[0], dict) and blk[0].get(fld):
            name = blk[0][fld]
            if kind == "pypi":
                name = re.split(r"[=<>~!\[ ;]", name, maxsplit=1)[0]
            elif kind == "maven" and name.count(":") >= 2:
                name = name.rsplit(":", 1)[0]
            return (kind, name)
    for kind in ("jar", "whl", "egg", "requirements"):
        v = x.get(kind)
        if isinstance(v, str) and v:
            return (kind, v)
    return None


# Tried in order; the first one that identifies every element of both lists,
# uniquely within each list, is used to pair them.
IDENTITIES = (
    field("priority"),          # Cloud Armor rules, firewall policies
    field("name"),              # authorized_networks, database_flags, node pools, ports, ...
    field("task_key"),          # Databricks job tasks, depends_on
    field("job_cluster_key"),   # Databricks job clusters
    field("principal"),         # Databricks Unity Catalog grants
    first_set("group_name", "user_name", "service_principal_name"),  # Databricks permissions
    field("display_name"),      # GKE master_authorized_networks cidr_blocks
    field("key"),               # tags, labels, taints, metadata items
    field("role"),              # IAM bindings
    field("cidr_block"),
    field("ip_cidr_range"),     # subnet secondary ranges
    field("range_name"),
    library,                    # Databricks cluster libraries
    field("value"),             # authorized_networks without names
    field("id"),
    field("type"),
)

ROW_FIELDS = ("marker", "key", "current", "target", "forces")


def join_key(prefix, key):
    return "%s.%s" % (prefix, key) if prefix else str(key)


def under(path, mark):
    return mark == "" or path == mark or path.startswith(mark + ".") or path.startswith(mark + "[")


def sub(marks, key):
    """Child of an after_unknown / *_sensitive structure."""
    if marks is True:
        return True
    if isinstance(marks, dict):
        return marks.get(key)
    if isinstance(marks, list) and isinstance(key, int) and key < len(marks):
        return marks[key]
    return None


def is_scalar(v):
    return not isinstance(v, (dict, list))


def empty(v):
    return v is ABSENT or v is None


def zeroish(v):
    return (empty(v) or v is False or v == "" or v == [] or v == {}
            or (type(v) in (int, float) and v == 0))


# Provider-derived copies of user labels (google provider >= 5): when the
# user-facing label changes too, the copies are just noise.
DERIVED_LABELS = {
    "effective_labels": ("labels", "resource_labels", "user_labels"),
    "terraform_labels": ("labels", "resource_labels", "user_labels"),
    "effective_annotations": ("annotations",),
}


def drop_derived_labels(rows):
    keys = {r[1] for r in rows}
    out = []
    for r in rows:
        head, _, rest = r[1].partition(".")
        sources = DERIVED_LABELS.get(head)
        if sources and rest and any("%s.%s" % (s, rest) in keys for s in sources):
            continue
        out.append(r)
    return out


def collapse_computed(rows):
    """On replace, fold the wall of computed `-> (known after apply)` rows into one line."""
    keep, folded = [], 0
    for r in rows:
        if r[3] == "(known after apply)" and r[0] in "~+" and not r[4]:
            folded += 1
        else:
            keep.append(r)
    if folded > 1:
        keep.append((" ", "(%d computed attributes)" % folded, "", "(known after apply)", False))
        return keep
    return rows


class Ctx:
    def __init__(self, kind, show_all, secrets, forces):
        self.kind = kind
        self.show_all = show_all
        self.secrets = secrets
        self.forces = forces
        self.rows = []


def fmt(value, sensitive, unknown, secrets):
    if unknown:
        return "(known after apply)"
    if value is ABSENT:
        return ""
    if sensitive or (isinstance(value, str) and value in secrets):
        return "(sensitive value)"
    if isinstance(value, str) and "\n" in value:
        return value.rstrip("\n")  # heredoc-style: show raw lines
    return json.dumps(value, ensure_ascii=False)


# ---------------------------------------------------------------- matching

def identity_key(before, after):
    items = before + after
    if not items or not all(isinstance(x, dict) for x in items):
        return None
    for ident in IDENTITIES:
        ids = [ident(x) for x in items]
        if None in ids:
            continue
        if all(len({json.dumps(ident(x)) for x in side}) == len(side) for side in (before, after)):
            return ident
    return None


def label_value(v):
    return v if isinstance(v, str) else json.dumps(v)


def match_lists(before, after):
    """Pair list elements. Returns [(i or None, j or None, label)]."""
    # Scalars: compare as values (multiset), keep target order, removed first.
    if all(is_scalar(x) for x in before + after):
        pool = {}
        for i, v in enumerate(before):
            pool.setdefault(json.dumps(v), []).append(i)
        pairs, added = [], []
        for j, v in enumerate(after):
            slot = pool.get(json.dumps(v))
            if slot:
                pairs.append((slot.pop(0), j, ""))
            else:
                added.append(j)
        removed = sorted(i for s in pool.values() for i in s)
        if len(removed) == 1 and len(added) == 1:  # one value swapped -> show as ~ change
            return [(removed[0], added[0], "")] + pairs
        return [(i, None, "") for i in removed] + [(None, j, "") for j in added] + pairs

    ident = identity_key(before, after)
    if ident:
        bidx = {json.dumps(ident(x)): i for i, x in enumerate(before)}
        aidx = {json.dumps(ident(x)): j for j, x in enumerate(after)}
        # Target order (pipeline/task order), removed entries after;
        # purely numeric ids (Cloud Armor priorities) sort numerically.
        ids = list(dict.fromkeys(list(aidx) + list(bidx)))
        if all(isinstance(json.loads(k)[1], (int, float)) for k in ids):
            ids.sort(key=lambda k: json.loads(k)[1])
        out = []
        for k in ids:
            name, value = json.loads(k)
            out.append((bidx.get(k), aidx.get(k), "[%s=%s]" % (name, label_value(value))))
        return out

    # No identity: pair identical elements first, the rest by position.
    pairs, free_b = [], list(range(len(before)))
    rest_a = []
    for j, v in enumerate(after):
        hit = next((i for i in free_b if before[i] == v), None)
        if hit is None:
            rest_a.append(j)
        else:
            free_b.remove(hit)
            pairs.append((hit, j))
    for i, j in zip(free_b, rest_a):
        pairs.append((i, j))
    pairs += [(i, None) for i in free_b[len(rest_a):]]
    pairs += [(None, j) for j in rest_a[len(free_b):]]
    pairs.sort(key=lambda p: (p[1] if p[1] is not None else p[0] + 0.5))
    return [(i, j, "[%d]" % (j if j is not None else i)) for i, j in pairs]


# ---------------------------------------------------------------- walking

def walk(ctx, path, rawb, rawa, b, a, bsens, asens, unk, skip=None):
    """Recurse through before (b) / after (a) and append rows to ctx.rows.

    rawb / rawa are the index-based paths into before / after (None when the
    element does not exist on that side); they are what replace_paths use.
    """
    if ctx.kind in ("delete", "forget"):
        a, asens, unk = ABSENT, None, None

    if unk is True:
        if isinstance(b, (dict, list)) and b:
            for k, child in (b.items() if isinstance(b, dict) else enumerate(b)):
                seg = ("[%d]" % k) if isinstance(k, int) else k
                p = path + seg if isinstance(k, int) else join_key(path, k)
                walk(ctx, p, raw(rawb, k), raw(rawa, k), child, ABSENT, sub(bsens, k), sub(asens, k), True)
            return
        return emit(ctx, path, rawb, rawa, b, ABSENT, bsens, asens, True)

    bd, ad = isinstance(b, dict), isinstance(a, dict)
    if (bd or empty(b)) and (ad or empty(a)) and (bd or ad):
        keys = set(b if bd else ()) | set(a if ad else ())
        if isinstance(unk, dict):
            keys |= set(unk)
        for k in sorted(keys):
            if k == skip and not ctx.show_all:
                continue  # already shown in the [key=value] label
            walk(ctx, join_key(path, k), raw(rawb, k), raw(rawa, k),
                 b.get(k, ABSENT) if bd else ABSENT, a.get(k, ABSENT) if ad else ABSENT,
                 sub(bsens, k), sub(asens, k), sub(unk, k))
        return

    bl, al = isinstance(b, list), isinstance(a, list)
    if (bl or empty(b)) and (al or empty(a)) and (bl or al):
        before, after = (b if bl else []), (a if al else [])
        single = (len(before) <= 1 and len(after) <= 1
                  and all(isinstance(x, dict) for x in before + after))
        for i, j, label in match_lists(before, after):
            positional = label[1:-1].isdigit()
            skip = identity_field_to_hide(label, after[j] if j is not None else before[i])
            walk(ctx, path + ("" if single and positional else label),
                 raw(rawb, i) if i is not None else None,
                 raw(rawa, j) if j is not None else None,
                 before[i] if i is not None else ABSENT,
                 after[j] if j is not None else ABSENT,
                 sub(bsens, i) if i is not None else None,
                 sub(asens, j) if j is not None else None,
                 sub(unk, j) if j is not None else None,
                 skip)
        return

    emit(ctx, path, rawb, rawa, b, a, bsens, asens, False)


def identity_field_to_hide(label, elem):
    """`task[task_key=x].task_key = "x"` repeats the label: hide that row, but only
    when the identity is a plain field and the element has something else to show
    (a `depends_on[task_key=x]` holding just the key must still appear)."""
    if "=" not in label or not isinstance(elem, dict):
        return None
    name = label[1:].split("=", 1)[0]
    if not is_scalar(elem.get(name)):
        return None  # e.g. library[pypi=...]: `pypi` is a block, not the label value
    others = [k for k, v in elem.items() if k != name and not zeroish(v)]
    return name if others else None


def raw(prefix, k):
    if prefix is None:
        return None
    return "%s[%d]" % (prefix, k) if isinstance(k, int) else join_key(prefix, k)


def emit(ctx, path, rawb, rawa, b, a, bsens, asens, unk):
    kind = ctx.kind
    if isinstance(b, (dict, list)) and not b and empty(a):
        b = ABSENT  # an empty block / list going away is noise
    if isinstance(a, (dict, list)) and not a and empty(b) and not unk:
        a = ABSENT
    if b is ABSENT and a is ABSENT and not unk:
        return
    if not ctx.show_all:
        if kind in ("create", "read") and a is None and not unk:
            return  # unset optional attributes are noise on create
        if kind in ("delete", "forget") and b is None:
            return

    changed = unk or kind in ("delete", "forget") or not ((empty(a) and empty(b)) or a == b)
    if changed and not unk and kind in ("update", "replace"):
        # Google/Databricks providers (SDKv2) don't distinguish null from "",
        # false, 0 or []: null -> "" is not a real change. On a newly added
        # list item (b ABSENT) only empty values are noise; false / 0 are shown.
        if b is ABSENT:
            changed = not (a is None or a == "" or a == [] or a == {})
        elif zeroish(a) and zeroish(b):
            changed = False
    if not changed and not ctx.show_all:
        return

    if not changed:
        marker = " "
    elif empty(b) and kind not in ("delete", "forget"):
        marker = "+"
    elif empty(a) and not unk:
        marker = "-"
    else:
        marker = "~"

    forces = any(r is not None and (under(r, f) or under(f, r))
                 for f in ctx.forces for r in (rawb, rawa))
    ctx.rows.append((
        marker, path,
        fmt(b, bsens is True, False, ctx.secrets),
        fmt(a, asens is True, unk, ctx.secrets),
        forces,
    ))


def steps_to_path(steps):
    s = ""
    for st in steps:
        s = "%s[%d]" % (s, st) if isinstance(st, int) else join_key(s, st)
    return s


def diff_change(change, kind, show_all=False, prefix="", secrets=frozenset()):
    """Rows (marker, key, current, target, forces_replacement) for one change."""
    forces = {steps_to_path(p) for p in change.get("replace_paths") or []}
    if prefix:
        forces = {join_key(prefix, f) if f else prefix for f in forces}
    ctx = Ctx(kind, show_all, secrets, forces)
    before = change.get("before")
    after = change.get("after")
    walk(ctx, prefix, prefix, prefix,
         ABSENT if before is None and not prefix else before,
         ABSENT if after is None and not prefix else after,
         change.get("before_sensitive"), change.get("after_sensitive"),
         change.get("after_unknown"))
    rows = ctx.rows
    if not show_all:
        rows = drop_derived_labels(rows)
        if kind == "replace":
            rows = collapse_computed(rows)
    return rows
