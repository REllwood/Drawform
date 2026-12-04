"""Tests against real exports from Lucidchart.

tests/fixtures/lucid-export holds a diagram built in Lucidchart (free plan,
December 2026) with Lucid's own AWS 2024 shapes, exported with File, Export,
JSON and File, Export, CSV of shape data. The account and document IDs were
replaced with placeholders.
"""

import unittest
from pathlib import Path

import drawform
from drawform.parsers import parse

EXPORT = Path(__file__).resolve().parent / "fixtures" / "lucid-export"
JSON = EXPORT / "shop-orders.json"
CSV = EXPORT / "shop-orders.csv"


class RealExportTests(unittest.TestCase):
    def test_json_uses_standard_import_class_names(self):
        classes = {s.text: s.shape_class for s in parse(str(JSON)).shapes}
        self.assertEqual(classes["Amazon EC2"], "ArchAmazonEC2AWS2024")
        self.assertEqual(classes["Public subnet"], "PublicSubnetAWS2024")
        self.assertEqual(classes["Users"], "ResUsers48LightAWS2024")

    def test_containers_report_their_contents(self):
        arch, report = drawform.analyse(str(JSON))
        ec2 = next(c for c in arch.components if c.label == "Amazon EC2")
        self.assertEqual([arch.get(cid).label for cid in ec2.containers], ["Private subnet", "Virtual private cloud (VPC)"])
        self.assertFalse([f for f in report.findings if f.code == "placement-unknown"])

    def test_every_shape_and_connector_is_read(self):
        for source in (JSON, CSV):
            with self.subTest(source=source.suffix):
                _, report = drawform.analyse(str(source))
                statuses = sorted(s.status for s in report.shapes if s.status != "ignored")
                self.assertEqual(statuses, ["actor"] + ["resource"] * 3 + ["resource"] * 6)
                self.assertEqual([r.status for r in report.relations], ["applied"] * 6)
                users = next(s for s in report.shapes if s.label == "Users")
                self.assertEqual(users.kind, "actor.user")

    def test_csv_extra_columns_are_not_shape_data(self):
        _, report = drawform.analyse(str(CSV))
        self.assertFalse([f for f in report.findings if f.code == "unknown-shape-data"])

    def test_json_and_csv_give_the_same_terraform(self):
        tf = lambda src: {k: v for k, v in drawform.convert(str(src)).files().items() if k.endswith(".tf")}
        self.assertEqual(tf(JSON), tf(CSV))


if __name__ == "__main__":
    unittest.main()
