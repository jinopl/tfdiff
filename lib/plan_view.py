#!/usr/bin/env python3
"""Render `terraform show -json <planfile>` output as a side-by-side
CURRENT | TARGET view, one table per changed resource.

Usage:
    terraform show -json tfplan | plan_view.py [--all] [--width N] [--color auto|always|never]
    plan_view.py plan.json

Standard library only.
"""
import argparse
import json
import os
import re
import shutil
import sys
import textwrap

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from plan_diff import ABSENT, diff_change  # noqa: E402

COLORS = {"red": "31", "green": "32", "yellow": "33", "magenta": "35",
          "cyan": "36", "bold": "1", "dim": "2"}

# kind -> (symbol, color, label)
ACTIONS = {
    "create":  ("+",   "green",   "create"),
    "delete":  ("-",   "red",     "destroy"),
    "update":  ("~",   "yellow",  "update in-place"),
    "replace": ("-/+", "magenta", "replace"),
    "read":    ("<=",  "cyan",    "read"),
    "forget":  ("/",   "dim",     "forget (remove from state only)"),
}

REASONS = {
    "replace_because_tainted": "tainted",
    "replace_because_cannot_update": "an attribute change forces replacement",
    "replace_by_request": "-replace was requested",
    "replace_by_triggers": "replace_triggered_by",
    "delete_because_no_resource_config": "removed from configuration",
    "delete_because_no_module": "module removed from configuration",
    "delete_because_count_index": "count index out of range",
    "delete_because_each_key": "for_each key removed",
    "delete_because_wrong_repetition": "count/for_each mode changed",
    "delete_because_no_move_target": "moved target missing",
}


class Style:
    def __init__(self, enabled):
        self.enabled = enabled

    def __call__(self, text, *names):
        names = [n for n in names if n]
        if not self.enabled or not names or not text:
            return text
        return "\033[%sm%s\033[0m" % (";".join(COLORS[n] for n in names), text)


# ---------------------------------------------------------------- paths

def join_key(prefix, key):
    return "%s.%s" % (prefix, key) if prefix else str(key)


def flatten(value, prefix=""):
    """Nested dict/list -> {"a.b[0].c": leaf}. Empty containers stay as leaves."""
    out = {}
    if isinstance(value, dict) and value:
        for k, v in value.items():
            out.update(flatten(v, join_key(prefix, k)))
    elif isinstance(value, list) and value:
        for i, v in enumerate(value):
            out.update(flatten(v, "%s[%d]" % (prefix, i)))
    else:
        out[prefix] = value
    return out


def marked(struct, prefix=""):
    """Paths flagged `true` in after_unknown / *_sensitive structures."""
    if struct is True:
        return {prefix}
    out = set()
    if isinstance(struct, dict):
        for k, v in struct.items():
            out |= marked(v, join_key(prefix, k))
    elif isinstance(struct, list):
        for i, v in enumerate(struct):
            out |= marked(v, "%s[%d]" % (prefix, i))
    return out


def under(path, mark):
    return mark == "" or path == mark or path.startswith(mark + ".") or path.startswith(mark + "[")


def covered(path, marks):
    return any(under(path, m) for m in marks)


# ---------------------------------------------------------------- values

def collect_secrets(plan):
    """Every string value Terraform marks sensitive anywhere in the plan.

    Terraform does not always propagate the sensitive mark (e.g. a sensitive
    input copied into terraform_data.output), so any leaf equal to one of
    these values is masked too.
    """
    secrets = set()

    def add(value, marks, prefix=""):
        for path, leaf in flatten(value, prefix).items():
            if isinstance(leaf, str) and len(leaf) >= 4 and covered(path, marks):
                secrets.add(leaf)

    for rc in plan.get("resource_changes") or []:
        c = rc.get("change") or {}
        add(c.get("before"), marked(c.get("before_sensitive")))
        add(c.get("after"), marked(c.get("after_sensitive")))
    for name, c in (plan.get("output_changes") or {}).items():
        add(c.get("before"), marked(c.get("before_sensitive"), name), name)
        add(c.get("after"), marked(c.get("after_sensitive"), name), name)
    root_vars = ((plan.get("configuration") or {}).get("root_module") or {}).get("variables") or {}
    for name, var in (plan.get("variables") or {}).items():
        if (root_vars.get(name) or {}).get("sensitive"):
            add(var.get("value"), {""})
    return secrets


def classify(actions):
    if actions == ["no-op"]:
        return None
    if "delete" in actions and "create" in actions:
        return "replace"
    if len(actions) == 1 and actions[0] in ACTIONS:
        return actions[0]
    return None


# ---------------------------------------------------------------- layout

def wrap(text, width):
    lines = []
    for part in text.split("\n"):
        lines.extend(textwrap.wrap(part, width, break_long_words=True,
                                   break_on_hyphens=False, replace_whitespace=False,
                                   drop_whitespace=False) or [""])
    return lines


def wrap_path(path, width):
    """Wrap an attribute path at '.' / '[' boundaries; hard-split only oversized segments."""
    parts = re.findall(r"\.?[^.\[]+|\[[^\]]*\]", path) or [path]
    lines, cur = [], ""
    for part in parts:
        if cur and len(cur) + len(part) > width:
            lines.append(cur)
            cur = ""
        cur += part
        while len(cur) > width:
            lines.append(cur[:width])
            cur = cur[width:]
    return lines + [cur] if cur or not lines else lines


MARKER_STYLE = {"+": "green", "-": "red", "~": "yellow", " ": "dim"}


def render_table(rows, width, st, indent="    "):
    kw = min(max([len(r[1]) for r in rows] + [len("ATTRIBUTE")]), max(16, int(width * 0.3)))
    widest = max(len(line) for r in rows for cell in (r[2], r[3], "# forces replacement", "CURRENT")
                 for line in cell.split("\n"))
    vw = max(10, min(widest, (width - len(indent) - kw - 8) // 2))
    bar = st(" │ ", "dim")
    out = [
        indent + "  " + st("ATTRIBUTE".ljust(kw), "bold") + bar
        + st("CURRENT".ljust(vw), "bold") + bar + st("TARGET", "bold"),
        indent + st("─" * (kw + 3) + "┼" + "─" * (vw + 2) + "┼" + "─" * (vw + 1), "dim"),
    ]
    for marker, key, cur, tgt, forces in rows:
        unchanged = marker == " "
        kl, cl, tl = wrap_path(key, kw), wrap(cur, vw), wrap(tgt, vw)
        tstyles = ["dim" if unchanged else ("cyan" if tgt == "(known after apply)" else "green")] * len(tl)
        if forces:
            tl.append("# forces replacement")
            tstyles.append("magenta")
        for i in range(max(len(kl), len(cl), len(tl))):
            m = st(marker, MARKER_STYLE[marker]) if i == 0 else " "
            k = kl[i] if i < len(kl) else ""
            c = cl[i] if i < len(cl) else ""
            t = tl[i] if i < len(tl) else ""
            out.append((
                indent + m + " "
                + st(k.ljust(kw), "dim" if unchanged else ("magenta" if forces else None)) + bar
                + st(c.ljust(vw), "dim" if unchanged else "red") + bar
                + st(t, tstyles[i] if i < len(tstyles) else None)
            ).rstrip())
    return out


def header(address, kind, change, rc, st):
    sym, color, label = ACTIONS[kind]
    notes = [label]
    if rc.get("action_reason"):
        notes.append(REASONS.get(rc["action_reason"], rc["action_reason"].replace("_", " ")))
    if rc.get("previous_address"):
        notes.append("moved from " + rc["previous_address"])
    if change.get("importing"):
        notes.append("import")
    return "%s %s  %s" % (st(sym.rjust(3), color, "bold"), st(address, "bold"),
                          st("(" + "; ".join(notes) + ")", "dim"))


def render(plan, width, st, show_all=False):
    if "resource_changes" not in plan and "output_changes" not in plan and "planned_values" not in plan:
        raise ValueError("input does not look like `terraform show -json <planfile>` output")

    out, counts = [], {k: 0 for k in ACTIONS}
    secrets = collect_secrets(plan)
    for rc in plan.get("resource_changes") or []:
        change = rc.get("change") or {}
        kind = classify(change.get("actions") or [])
        if kind is None:
            continue
        counts[kind] += 1
        out.append(header(rc["address"], kind, change, rc, st))
        rows = diff_change(change, kind, show_all, secrets=secrets)
        if rows:
            out.extend(render_table(rows, width, st))
        elif change.get("before_sensitive") != change.get("after_sensitive"):
            out.append("    " + st("(only sensitivity changed: no values differ)", "dim"))
        else:
            out.append("    " + st("(no visible attribute changes)", "dim"))
        out.append("")

    orows = []
    for name, change in sorted((plan.get("output_changes") or {}).items()):
        kind = classify(change.get("actions") or [])
        if kind is not None:
            orows.extend(diff_change(change, kind, show_all, prefix=name, secrets=secrets))
    if orows:
        out.append(st("Outputs", "bold"))
        out.extend(render_table(orows, width, st))
        out.append("")

    if not any(counts.values()) and not orows:
        out.append(st("No changes.", "green", "bold") + " Infrastructure matches the configuration.")
    else:
        parts = ["%d to add" % counts["create"], "%d to change" % counts["update"],
                 "%d to replace" % counts["replace"], "%d to destroy" % counts["delete"]]
        if counts["forget"]:
            parts.append("%d to forget" % counts["forget"])
        out.append(st("Plan:", "bold") + " " + ", ".join(parts) + ".")
    return "\n".join(out) + "\n"


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("plan_json", nargs="?", default="-", help="plan JSON file (default: stdin)")
    p.add_argument("-a", "--all", action="store_true", help="also show unchanged / null attributes")
    p.add_argument("-w", "--width", type=int, help="output width (default: terminal width)")
    p.add_argument("--color", choices=["auto", "always", "never"], default="auto")
    args = p.parse_args(argv)

    try:
        if args.plan_json == "-":
            plan = json.load(sys.stdin)
        else:
            with open(args.plan_json, encoding="utf-8") as fh:
                plan = json.load(fh)
    except (OSError, ValueError) as exc:
        print("plan_view: cannot read plan JSON: %s" % exc, file=sys.stderr)
        return 1

    color = args.color == "always" or (
        args.color == "auto" and sys.stdout.isatty() and "NO_COLOR" not in os.environ)
    width = max(60, args.width or shutil.get_terminal_size((160, 24)).columns)
    try:
        sys.stdout.write(render(plan, width, Style(color), args.all))
    except ValueError as exc:
        print("plan_view: %s" % exc, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
