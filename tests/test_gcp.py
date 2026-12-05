"""GCP display tests against a real google-provider plan (tests/fixtures/gcp_plan.json,
regenerated offline by tests/gen_fixture.sh gcp), plus list-matching unit tests.

Run: python3 -m unittest discover -s tests
"""
import json
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "lib"))
import plan_diff  # noqa: E402
import plan_view  # noqa: E402

with open(os.path.join(HERE, "fixtures", "gcp_plan.json"), encoding="utf-8") as fh:
    PLAN = json.load(fh)


def rows_for(address, show_all=False):
    rc = next(r for r in PLAN["resource_changes"] if r["address"] == address)
    kind = plan_view.classify(rc["change"]["actions"])
    return {r[1]: r for r in plan_diff.diff_change(rc["change"], kind, show_all,
                                                   secrets=plan_view.collect_secrets(PLAN))}


def cells(row):
    return row[0], row[2], row[3]


class CloudArmorTest(unittest.TestCase):
    def setUp(self):
        self.rows = rows_for("google_compute_security_policy.edge")

    def test_rules_matched_by_priority(self):
        self.assertEqual(cells(self.rows["rule[priority=2000].action"]), ("~", '"deny(403)"', '"deny(404)"'))
        self.assertEqual(cells(self.rows["rule[priority=1500].action"]), ("+", "", '"allow"'))

    def test_new_rule_does_not_shift_existing_ones(self):
        # The default rule and the office rule's existing ranges are untouched.
        self.assertFalse([k for k in self.rows if "2147483647" in k])
        self.assertNotIn("rule[1].action", self.rows)

    def test_inserted_cidr_is_one_added_row(self):
        office = [r for k, r in self.rows.items()
                  if k.startswith("rule[priority=1000].match.config.src_ip_ranges")]
        self.assertEqual([cells(r) for r in office], [("+", "", '"172.16.0.0/12"')])

    def test_single_blocks_drop_index(self):
        self.assertIn("rule[priority=1500].match.config.src_ip_ranges", self.rows)
        self.assertFalse([k for k in self.rows if "match[0]" in k])


class CloudSqlTest(unittest.TestCase):
    def setUp(self):
        self.rows = rows_for("google_sql_database_instance.main")

    def test_authorized_networks_by_name(self):
        base = "settings.ip_configuration.authorized_networks"
        self.assertEqual(cells(self.rows[base + "[name=ci].value"]),
                         ("~", '"192.0.2.0/24"', '"192.0.2.10/32"'))
        self.assertEqual(cells(self.rows[base + "[name=vpn].value"]), ("+", "", '"172.16.0.0/12"'))
        self.assertFalse([k for k in self.rows if "[name=office]" in k])

    def test_database_flags_keep_identity_even_when_single(self):
        self.assertEqual(cells(self.rows["settings.database_flags[name=max_connections].value"]),
                         ("~", '"100"', '"200"'))

    def test_null_vs_zero_values_hidden(self):
        self.assertNotIn("settings.collation", self.rows)        # null -> ""
        self.assertNotIn("settings.time_zone", self.rows)
        self.assertIn("settings.collation", rows_for("google_sql_database_instance.main", show_all=True))

    def test_tier_and_protection(self):
        self.assertEqual(cells(self.rows["settings.tier"]), ("~", '"db-custom-1-3840"', '"db-custom-2-7680"'))
        self.assertEqual(cells(self.rows["deletion_protection"]), ("~", "true", "false"))

    def test_replace_folds_computed_rows(self):
        rows = rows_for("google_sql_database_instance.reporting")
        self.assertTrue(rows["region"][4], "region should be marked as forcing replacement")
        folded = [k for k in rows if k.endswith("computed attributes)")]
        self.assertEqual(len(folded), 1)
        self.assertLess(len(rows), 5)
        self.assertGreater(len(rows_for("google_sql_database_instance.reporting", show_all=True)), 30)

    def test_password_masked(self):
        self.assertEqual(cells(rows_for("google_sql_user.app")["password"]),
                         ("~", "(sensitive value)", "(sensitive value)"))
        out = plan_view.render(PLAN, 120, plan_view.Style(False), show_all=True)
        self.assertNotIn("fake-db-password-1", out)


class GkeTest(unittest.TestCase):
    def test_master_authorized_networks_by_display_name(self):
        rows = rows_for("google_container_cluster.primary")
        key = "master_authorized_networks_config.cidr_blocks[display_name=vpn].cidr_block"
        self.assertEqual(cells(rows[key]), ("+", "", '"172.16.0.0/12"'))
        self.assertFalse([k for k in rows if "display_name=office" in k or "display_name=ci" in k])

    def test_derived_labels_hidden(self):
        rows = rows_for("google_container_cluster.primary")
        self.assertIn("resource_labels.team", rows)
        self.assertNotIn("effective_labels.team", rows)
        self.assertNotIn("terraform_labels.team", rows)

    def test_node_pool(self):
        rows = rows_for("google_container_node_pool.general")
        self.assertEqual(set(rows), {"node_config.machine_type", "node_count"})


class ListMatchingTest(unittest.TestCase):
    def diff(self, before, after):
        change = {"actions": ["update"], "before": {"x": before}, "after": {"x": after},
                  "after_unknown": {}, "before_sensitive": {}, "after_sensitive": {}}
        return [cells(r) for r in plan_diff.diff_change(change, "update")]

    def test_scalar_insert_front(self):
        self.assertEqual(self.diff(["10.0.0.0/8", "192.168.0.0/16"],
                                   ["172.16.0.0/12", "10.0.0.0/8", "192.168.0.0/16"]),
                         [("+", "", '"172.16.0.0/12"')])

    def test_scalar_remove_middle(self):
        self.assertEqual(self.diff(["a", "b", "c"], ["a", "c"]), [("-", '"b"', "")])

    def test_scalar_reorder_is_no_change(self):
        self.assertEqual(self.diff(["a", "b"], ["b", "a"]), [])

    def test_single_swap_shows_as_change(self):
        self.assertEqual(self.diff(["192.0.2.0/24"], ["192.0.2.10/32"]),
                         [("~", '"192.0.2.0/24"', '"192.0.2.10/32"')])

    def test_blocks_without_identity_pair_equal_items_first(self):
        before = [{"a": 1}, {"a": 2}]
        after = [{"a": 0}, {"a": 1}, {"a": 2}]
        self.assertEqual(self.diff(before, after), [("+", "", "0")])


class RenderTest(unittest.TestCase):
    def test_summary(self):
        out = plan_view.render(PLAN, 120, plan_view.Style(False))
        self.assertIn("Plan: 0 to add, 5 to change, 1 to replace, 0 to destroy.", out)

    def test_lines_fit_width(self):
        for line in plan_view.render(PLAN, 100, plan_view.Style(False)).splitlines():
            self.assertLessEqual(len(line), 100, line)


if __name__ == "__main__":
    unittest.main()
