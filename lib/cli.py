"""tfdiff - show Terraform plan changes side by side (CURRENT | TARGET).

This is the command-line entry point. It is also the entry point of the
single-file build (dist/tfdiff, see build.sh). Standard library only;
needs Python >= 3.8 and terraform on PATH.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile

__version__ = "0.2.0"

USAGE = """Usage: tfdiff <command> [args]

Commands:
  plan      Run terraform plan and show changes side by side (current | target)
  check     Verify terraform is installed
  version   Show tfdiff version
  help      Show this help

Run 'tfdiff plan --help' for plan options.
"""

PLAN_USAGE = """Usage: tfdiff plan [options] [-- <extra terraform plan args>]

Runs 'terraform plan' and shows every changed resource as a
CURRENT | TARGET table. Sensitive values are masked.

Options:
  -C, --dir DIR         Terraform working directory (default: .)
  -a, --all             Also show unchanged and null attributes
  -f, --plan-file FILE  Render an existing plan (binary plan file or .json) instead of planning
  -o, --out FILE        Keep the binary plan at FILE so you can 'terraform apply FILE'
  -w, --width N         Output width (default: terminal width)
      --no-color        Disable colors (NO_COLOR is also honored)
  -h, --help            Show this help

Examples:
  tfdiff plan
  tfdiff plan -C infra/prod -o prod.tfplan
  tfdiff plan -- -var-file=prod.tfvars -target=google_sql_database_instance.main
  tfdiff plan -f prod.tfplan --all
"""


class UsageError(Exception):
    pass


def _tty(stream):
    return stream.isatty() and "NO_COLOR" not in os.environ


def info(msg):
    tag = "\033[32m[INFO]\033[0m" if _tty(sys.stderr) else "[INFO]"
    print("%s %s" % (tag, msg), file=sys.stderr)


def error(msg):
    tag = "\033[31m[ERROR]\033[0m" if _tty(sys.stderr) else "[ERROR]"
    print("%s %s" % (tag, msg), file=sys.stderr)


def terraform_bin():
    tf = shutil.which("terraform")
    if not tf:
        raise RuntimeError("terraform is not installed or not in PATH")
    return tf


def warnings_from(log):
    """Warning blocks from terraform's -no-color output (failed checks, deprecations)."""
    out, on = [], False
    for line in log.splitlines():
        if line.startswith("Warning:"):
            on = True
        elif line.startswith(("─", "Note:", "Plan:", "Changes to Outputs")):
            on = False
        if on:
            out.append("  " + line)
    return "\n".join(out)


def parse_plan_args(argv):
    tf_args = []
    if "--" in argv:
        cut = argv.index("--")
        argv, tf_args = argv[:cut], argv[cut + 1:]
    opts = {"dir": ".", "all": False, "plan_file": None, "out": None, "width": None, "color": True}
    it = iter(argv)
    for arg in it:
        def value():
            try:
                return next(it)
            except StopIteration:
                raise UsageError("%s needs a value" % arg)
        if arg in ("-C", "--dir"):
            opts["dir"] = value()
        elif arg in ("-a", "--all"):
            opts["all"] = True
        elif arg in ("-f", "--plan-file"):
            opts["plan_file"] = value()
        elif arg in ("-o", "--out"):
            opts["out"] = value()
        elif arg in ("-w", "--width"):
            v = value()
            if not v.isdigit():
                raise UsageError("--width needs a number, got %r" % v)
            opts["width"] = int(v)
        elif arg == "--no-color":
            opts["color"] = False
        elif arg in ("-h", "--help"):
            opts["help"] = True
        else:
            raise UsageError("unknown plan option: %s" % arg)
    return opts, tf_args


def load_plan(opts, tf_args, tmp):
    """Return the plan as a dict. Plan JSON contains secrets in plain text:
    it is only kept in memory and in a private temp dir removed on exit."""
    tf = terraform_bin()
    wd = opts["dir"]
    if not os.path.isdir(wd):
        raise RuntimeError("directory not found: %s" % wd)

    if opts["plan_file"]:
        path = opts["plan_file"]
        if not os.path.isfile(path):
            raise RuntimeError("plan file not found: %s" % path)
        if path.endswith(".json"):
            with open(path, encoding="utf-8") as fh:
                return json.load(fh)
        binary = os.path.abspath(path)
    else:
        binary = os.path.abspath(opts["out"]) if opts["out"] else os.path.join(tmp, "tfplan")
        info("running terraform plan in %s ..." % wd)
        proc = subprocess.run(
            [tf, "-chdir=" + wd, "plan", "-input=false", "-no-color", "-out=" + binary] + tf_args,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True)
        if proc.returncode != 0:
            sys.stderr.write(proc.stdout)
            raise RuntimeError("terraform plan failed")
        warn = warnings_from(proc.stdout)
        if warn:
            print(warn, file=sys.stderr)

    proc = subprocess.run([tf, "-chdir=" + wd, "show", "-json", binary],
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True)
    if proc.returncode != 0:
        sys.stderr.write(proc.stderr)
        raise RuntimeError("terraform show -json failed")
    return json.loads(proc.stdout)


def cmd_plan(argv):
    import plan_view  # noqa: E402  (bundled next to this file)

    opts, tf_args = parse_plan_args(argv)
    if opts.get("help"):
        print(PLAN_USAGE, end="")
        return 0

    with tempfile.TemporaryDirectory(prefix="tfdiff-") as tmp:  # mode 0700
        plan = load_plan(opts, tf_args, tmp)

    color = opts["color"] and _tty(sys.stdout)
    width = max(60, opts["width"] or shutil.get_terminal_size((160, 24)).columns)
    print()
    sys.stdout.write(plan_view.render(plan, width, plan_view.Style(color), opts["all"]))

    if opts["out"]:
        info("plan saved to %s - apply with: terraform -chdir=%s apply %s"
             % (opts["out"], opts["dir"], os.path.abspath(opts["out"])))
    return 0


def cmd_check():
    tf = terraform_bin()
    out = subprocess.run([tf, "version"], stdout=subprocess.PIPE, universal_newlines=True).stdout
    info("terraform found: %s" % (out.splitlines() or ["?"])[0])
    return 0


def main(argv=None):
    if sys.version_info < (3, 8):
        sys.exit("tfdiff needs Python 3.8 or newer (found %s)" % sys.version.split()[0])
    argv = sys.argv[1:] if argv is None else argv
    cmd, rest = (argv[0], argv[1:]) if argv else ("help", [])
    try:
        if cmd == "plan":
            return cmd_plan(rest)
        if cmd == "check":
            return cmd_check()
        if cmd in ("version", "--version", "-V"):
            print("tfdiff %s" % __version__)
            return 0
        if cmd in ("help", "-h", "--help"):
            print(USAGE, end="")
            return 0
        raise UsageError("unknown command: %s" % cmd)
    except UsageError as exc:
        error(str(exc))
        print(PLAN_USAGE if cmd == "plan" else USAGE, end="", file=sys.stderr)
        return 1
    except (RuntimeError, ValueError, OSError) as exc:
        error(str(exc))
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
