"""Databricks display tests against a real databricks-provider plan
(tests/fixtures/databricks_plan.json, regenerated offline by
`tests/gen_fixture.sh databricks`).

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

with open(os.path.join(HERE, "fixtures", "databricks_plan.json"), encoding="utf-8") as fh:
    PLAN = json.load(fh)


def rows_for(address, show_all=False):
    rc = next(r for r in PLAN["resource_changes"] if r["address"] == address)
    kind = plan_view.classify(rc["change"]["actions"])
    return {r[1]: r for r in plan_diff.diff_change(rc["change"], kind, show_all,
                                                   secrets=plan_view.collect_secrets(PLAN))}


def cells(row):
    return row[0], row[2], row[3]


class JobTest(unittest.TestCase):
    def setUp(self):
        self.rows = rows_for("databricks_job.nightly")

    def test_tasks_matched_by_task_key(self):
        # Inserting "validate" must not look like "transform" being renamed.
        self.assertNotIn("task[task_key=transform].task_key", self.rows)
        self.assertFalse([k for k in self.rows if k.startswith("task[1]") or k.startswith("task[2]")])
        self.assertEqual(cells(self.rows["task[task_key=validate].notebook_task.notebook_path"]),
                         ("+", "", '"/Repos/data/pipeline/validate"'))
        self.assertEqual(cells(self.rows["task[task_key=ingest].notebook_task.base_parameters.source"]),
                         ("~", '"gs://raw"', '"gs://raw-v2"'))

    def test_dependency_change(self):
        dep = "task[task_key=transform].depends_on[task_key=%s].task_key"
        self.assertEqual(cells(self.rows[dep % "validate"]), ("+", "", '"validate"'))
        self.assertEqual(cells(self.rows[dep % "ingest"]), ("-", '"ingest"', ""))

    def test_identity_not_repeated(self):
        self.assertNotIn("task[task_key=validate].task_key", self.rows)
        self.assertIn("task[task_key=validate].task_key",
                      rows_for("databricks_job.nightly", show_all=True))

    def test_job_cluster_by_key(self):
        self.assertEqual(cells(self.rows["job_cluster[job_cluster_key=shared].new_cluster.num_workers"]),
                         ("~", "2", "4"))

    def test_email_list_by_value(self):
        self.assertEqual(cells(self.rows["email_notifications.on_failure"]),
                         ("+", "", '"data-oncall@example.com"'))


class ClusterTest(unittest.TestCase):
    def setUp(self):
        self.rows = rows_for("databricks_cluster.etl")

    def test_library_version_bump_is_one_change(self):
        self.assertEqual(cells(self.rows["library[pypi=requests].pypi.package"]),
                         ("~", '"requests==2.31.0"', '"requests==2.32.3"'))
        self.assertFalse([k for k in self.rows if "pandas" in k])

    def test_new_maven_library(self):
        key = "library[maven=com.databricks:spark-xml_2.12].maven.coordinates"
        self.assertEqual(self.rows[key][0], "+")

    def test_runtime_and_autoscale(self):
        self.assertEqual(cells(self.rows["spark_version"]), ("~", '"15.4.x-scala2.12"', '"16.4.x-scala2.12"'))
        self.assertEqual(cells(self.rows["autoscale.max_workers"]), ("~", "4", "8"))
        self.assertEqual(cells(self.rows["spark_conf.spark.sql.shuffle.partitions"]), ("~", '"200"', '"400"'))


class AccessTest(unittest.TestCase):
    def test_permissions_by_principal(self):
        rows = rows_for("databricks_permissions.etl_cluster")
        self.assertEqual(cells(rows["access_control[group_name=data-engineers].permission_level"]),
                         ("~", '"CAN_RESTART"', '"CAN_MANAGE"'))
        sp = "access_control[service_principal_name=11111111-2222-3333-4444-555555555555].permission_level"
        self.assertEqual(cells(rows[sp]), ("+", "", '"CAN_RESTART"'))
        self.assertFalse([k for k in rows if "analysts" in k])

    def test_grants_by_principal(self):
        rows = {k: r for k, r in rows_for("databricks_grants.bronze").items()}
        self.assertEqual(cells(rows["grant[principal=data-engineers].privileges"]),
                         ("+", "", '"CREATE_TABLE"'))
        self.assertIn("grant[principal=ml-team].privileges", rows)
        self.assertFalse([k for k in rows if "analysts" in k])
        self.assertTrue(rows["schema"][4], "schema change should force replacement")

    def test_warehouse_tags_by_key(self):
        rows = rows_for("databricks_sql_endpoint.bi")
        self.assertEqual(cells(rows["tags.custom_tags[key=env].value"]), ("~", '"staging"', '"prod"'))
        self.assertEqual(cells(rows["cluster_size"]), ("~", '"Small"', '"Medium"'))

    def test_secret_masked(self):
        self.assertEqual(cells(rows_for("databricks_secret.api_key")["string_value"]),
                         ("~", "(sensitive value)", "(sensitive value)"))
        out = plan_view.render(PLAN, 120, plan_view.Style(False), show_all=True)
        self.assertNotIn("fake-api-key-1", out)


class RenderTest(unittest.TestCase):
    def test_summary(self):
        out = plan_view.render(PLAN, 120, plan_view.Style(False))
        self.assertIn("Plan: 0 to add, 5 to change, 2 to replace, 0 to destroy.", out)

    def test_lines_fit_width(self):
        for line in plan_view.render(PLAN, 100, plan_view.Style(False)).splitlines():
            self.assertLessEqual(len(line), 100, line)


if __name__ == "__main__":
    unittest.main()
