import unittest

from drawform.model import BBox, Diagram, Line, Page, Shape
from drawform.topology import Options, build


def diagram(shapes, lines=(), source="lucid-standard-import", data=None, page_data=None):
    return Diagram(
        title="T",
        source_format=source,
        pages=[Page(id="p", title="P", data=page_data or {})],
        shapes=[Shape(page_id="p", order=i, **s) for i, s in enumerate(shapes)],
        lines=[Line(page_id="p", order=100 + i, **ln) for i, ln in enumerate(lines)],
        data=data or {},
    )


def comp(arch, cid):
    return arch.get(cid)


class ContainmentTests(unittest.TestCase):
    def test_geometry_gives_every_enclosing_container_nearest_first(self):
        d = diagram([
            dict(id="vpc", shape_class="VirtualPrivateCloudVPCAWS2024", text="VPC", bbox=BBox(0, 0, 1000, 1000)),
            dict(id="sub", shape_class="PrivateSubnetAWS2024", text="App", bbox=BBox(10, 10, 400, 400)),
            dict(id="asg", shape_class="AutoScalingGroupAWS2024", text="ASG", bbox=BBox(5, 5, 900, 300)),
            dict(id="ec2", shape_class="ArchAmazonEC2AWS2024", text="Web", bbox=BBox(50, 50, 40, 40)),
        ])
        arch, _ = build(d)
        self.assertEqual(comp(arch, "ec2").containers, ["sub", "asg", "vpc"], "smallest box first")
        self.assertEqual(comp(arch, "ec2").props.get("absorbed_by"), "asg", "an instance in an ASG becomes its template")

    def test_explicit_containers_are_ordered_by_depth(self):
        d = diagram([
            dict(id="1", shape_class="AWS Cloud", library="AWS Architecture 2021", text="AWS"),
            dict(id="2", shape_class="VPC", library="AWS Architecture 2021", text="VPC", container_ids=["1"]),
            dict(id="3", shape_class="Private subnet", library="AWS Architecture 2021", text="S", container_ids=["1", "2"]),
            dict(id="4", shape_class="Amazon RDS", library="AWS Architecture 2021", text="DB", container_ids=["3", "1", "2"]),
        ], source="lucid-csv")
        arch, _ = build(d)
        self.assertEqual(comp(arch, "4").containers, ["3", "2", "1"])

    def test_parent_shape_data_by_label(self):
        d = diagram([
            dict(id="vpc", shape_class="VirtualPrivateCloudVPCAWS2024", text="Main VPC"),
            dict(id="ec2", shape_class="ArchAmazonEC2AWS2024", text="Web", data={"parent": "Main VPC"}),
        ], source="lucid-api")
        arch, report = build(d)
        self.assertEqual(comp(arch, "ec2").containers, ["vpc"])
        self.assertFalse([f for f in report.findings if f.code == "placement-unknown"])

    def test_api_json_without_contents_warns(self):
        d = diagram([
            dict(id="vpc", shape_class="VirtualPrivateCloudVPCAWS2024", text="VPC"),
            dict(id="ec2", shape_class="ArchAmazonEC2AWS2024", text="Web"),
        ], source="lucid-api")
        _, report = build(d)
        self.assertTrue([f for f in report.findings if f.code == "placement-unknown"])


class CloudTests(unittest.TestCase):
    def test_generic_shape_takes_cloud_from_container(self):
        d = diagram([
            dict(id="gc", shape_class="GCP2021GoogleCloudLogoContainer", text="Google Cloud", bbox=BBox(0, 0, 500, 500)),
            dict(id="db", shape_class="RectangleBlock", text="Postgres database", bbox=BBox(10, 10, 50, 50)),
        ])
        arch, _ = build(d)
        self.assertEqual(comp(arch, "db").cloud, "gcp")

    def test_generic_container_takes_cloud_from_contents(self):
        d = diagram([
            dict(id="net", shape_class="RectangleContainerBlock", text="VPC", bbox=BBox(0, 0, 500, 500)),
            dict(id="fn", shape_class="FunctionAppsAzure2024", text="Fn", bbox=BBox(10, 10, 50, 50)),
        ])
        arch, _ = build(d)
        self.assertEqual(comp(arch, "net").cloud, "azure")

    def test_single_cloud_diagram_fills_in_generic_shapes(self):
        d = diagram([
            dict(id="a", shape_class="ArchAWSLambdaAWS2024", text="Fn"),
            dict(id="b", shape_class="", text="Message queue"),
        ])
        arch, _ = build(d)
        self.assertEqual(comp(arch, "b").cloud, "aws")

    def test_mixed_diagram_reports_generic_shapes(self):
        d = diagram([
            dict(id="a", shape_class="ArchAWSLambdaAWS2024", text="Fn"),
            dict(id="b", shape_class="GCP2021CloudRunIcon", text="Run"),
            dict(id="c", shape_class="", text="Message queue"),
        ])
        arch, report = build(d)
        self.assertIsNone(comp(arch, "c"))
        self.assertTrue([f for f in report.errors if f.code == "unknown-cloud"])
        self.assertEqual(report.clouds, ["aws", "gcp"])

    def test_page_and_option_defaults(self):
        d = diagram([dict(id="c", shape_class="", text="Message queue")], page_data={"cloud": "azure"})
        arch, _ = build(d)
        self.assertEqual(comp(arch, "c").cloud, "azure")
        d = diagram([dict(id="c", shape_class="", text="Message queue")])
        arch, _ = build(d, Options(default_cloud="gcp"))
        self.assertEqual(comp(arch, "c").cloud, "gcp")

    def test_region_container_sets_region(self):
        d = diagram([
            dict(id="r", shape_class="RegionAWS2024", text="eu-west-2", bbox=BBox(0, 0, 500, 500)),
            dict(id="q", shape_class="ArchAmazonSimpleQueueServiceAWS2024", text="Q", bbox=BBox(10, 10, 50, 50)),
        ])
        arch, _ = build(d)
        self.assertEqual(comp(arch, "q").props["region"], "eu-west-2")


class RelationTests(unittest.TestCase):
    SHAPES = [
        dict(id="fn", shape_class="ArchAWSLambdaAWS2024", text="Worker"),
        dict(id="q", shape_class="ArchAmazonSimpleQueueServiceAWS2024", text="Jobs"),
        dict(id="t", shape_class="ArchAmazonDynamoDBAWS2024", text="Table"),
        dict(id="note", shape_class="TextBlock", text="Note to self"),
    ]

    def rel(self, **line):
        arch, report = build(diagram(self.SHAPES, [dict(id="l", **line)]))
        return arch.relations, report.relations[0]

    def test_directed_line(self):
        rels, dec = self.rel(source_id="q", target_id="fn", target_arrow=True)
        self.assertEqual((rels[0].source, rels[0].verb), ("q", "triggers"))
        self.assertEqual(dec.status, "applied")

    def test_reverse_arrow_on_symmetric_verb(self):
        rels, _ = self.rel(source_id="t", target_id="fn", target_arrow=True)
        self.assertEqual((rels[0].source, rels[0].target, rels[0].verb), ("fn", "t", "uses"))

    def test_undirected_line_with_one_meaning(self):
        rels, dec = self.rel(source_id="t", target_id="fn")
        self.assertEqual(rels[0].verb, "uses")
        self.assertEqual(dec.direction, "undirected")

    def test_undirected_line_with_two_meanings_is_not_guessed(self):
        rels, dec = self.rel(source_id="q", target_id="fn")
        self.assertEqual(rels, [])
        self.assertEqual(dec.status, "unsupported")

    def test_line_to_non_component_is_ignored(self):
        rels, dec = self.rel(source_id="note", target_id="fn", target_arrow=True)
        self.assertEqual((rels, dec.status), ([], "ignored"))

    def test_dangling_line(self):
        _, dec = self.rel(source_id="fn", target_id=None, target_arrow=True)
        self.assertEqual(dec.status, "dangling")

    def test_label_details(self):
        rels, _ = self.rel(source_id="fn", target_id="t", target_arrow=True, text="reads orders")
        self.assertEqual(rels[0].props["access"], "read")


class ThresholdTests(unittest.TestCase):
    def test_low_confidence_is_reported_not_built(self):
        d = diagram([
            dict(id="a", shape_class="ArchAWSLambdaAWS2024", text="Fn"),
            dict(id="b", shape_class="", text="Nightly export job that writes to the reporting database cluster"),
        ])
        arch, report = build(d)
        self.assertIsNone(comp(arch, "b"))
        self.assertEqual(report.shape("b").status, "below-threshold")

    def test_strict_raises_threshold(self):
        d = diagram([dict(id="b", shape_class="", text="Uploads bucket", data={"cloud": "aws"})])
        arch, report = build(d, Options(strict=True))
        self.assertIsNone(comp(arch, "b"))
        self.assertTrue(report.errors)


if __name__ == "__main__":
    unittest.main()
