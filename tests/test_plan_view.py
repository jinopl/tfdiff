"""Tests for lib/plan_view.py. Run: python3 -m unittest discover -s tests"""
import json
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "lib"))
import plan_view  # noqa: E402

with open(os.path.join(HERE, "fixtures", "demo_plan.json"), encoding="utf-8") as fh:
    PLAN = json.load(fh)


def render(**kw):
    return plan_view.render(PLAN, kw.pop("width", 140), plan_view.Style(False), **kw)


def row(text, key):
    return next(l for l in text.splitlines() if l.split("│")[0].strip().lstrip("~+- ").strip() == key)


class PlanViewTest(unittest.TestCase):
    def test_side_by_side_update(self):
        cells = [c.strip() for c in row(render(), "input.version").split("│")]
        self.assertEqual(cells[1:], ['"1.0.0"', '"1.1.0"'])

    def test_headers_and_summary(self):
        out = render()
        self.assertIn("~ terraform_data.app  (update in-place)", out)
        self.assertIn("+ terraform_data.worker[0]  (create)", out)
        self.assertIn("- terraform_data.cache[0]  (destroy; count index out of range)", out)
        self.assertIn("-/+ terraform_data.network  (replace;", out)
        self.assertIn("Plan: 1 to add, 2 to change, 1 to replace, 1 to destroy.", out)

    def test_forces_replacement_marked(self):
        out = render()
        i = out.splitlines().index(row(out, "triggers_replace"))
        self.assertIn("# forces replacement", out.splitlines()[i + 1])

    def test_sensitive_values_never_printed(self):
        for show_all in (False, True):
            out = render(show_all=show_all)
            self.assertNotIn("demo-only-password", out)
            self.assertNotIn('"changed"', out)
        self.assertIn("(sensitive value)", row(render(), "output.password"))

    def test_unknown_values(self):
        self.assertIn("(known after apply)", row(render(), "output.version"))

    def test_unchanged_hidden_unless_all(self):
        self.assertNotIn("input.replicas", render().split("terraform_data.cache")[0])
        self.assertIn("input.replicas", render(show_all=True))

    def test_outputs_section(self):
        cells = [c.strip() for c in row(render(), "app_version").split("│")]
        self.assertEqual(cells[1:], ['"1.0.0"', '"1.1.0"'])

    def test_no_changes(self):
        out = plan_view.render({"planned_values": {}, "resource_changes": []}, 100, plan_view.Style(False))
        self.assertIn("No changes.", out)

    def test_rejects_non_plan_json(self):
        with self.assertRaises(ValueError):
            plan_view.render({"foo": 1}, 100, plan_view.Style(False))

    def test_narrow_width_wraps(self):
        for line in render(width=60).splitlines():
            self.assertLessEqual(len(line), 80, line)


if __name__ == "__main__":
    unittest.main()
