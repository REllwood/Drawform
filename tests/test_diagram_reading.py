"""How a diagram is read: mixed clouds, connectors, labels, pages and malformed input."""

import io
import json
import re
import unittest
import zipfile

import drawform
from drawform import Options, UnknownFormat
from drawform.model import Diagram, Line, Page, Shape
from drawform.parsers import parse


def shape(sid, service, text="", cloud=None, inside=(), page="p", **data):
    if service:
        data["service"] = service
    if cloud:
        data["cloud"] = cloud
    return Shape(id=sid, page_id=page, text=text, data={k.replace("__", "."): v for k, v in data.items()}, container_ids=list(inside))


def line(lid, a, b, text="", arrows=(False, True)):
    return Line(id=lid, page_id="p", source_id=a, target_id=b, source_arrow=arrows[0], target_arrow=arrows[1], text=text)


def diagram(shapes, lines=(), pages=("One",)):
    for i, item in enumerate([*shapes, *lines]):
        item.order = i
    return Diagram(title="T", source_format="lucid-csv", pages=[Page("pq"[i], t, i) for i, t in enumerate(pages)], shapes=list(shapes), lines=list(lines))


def codes(report):
    return {f.code for f in report.findings}


class CloudTests(unittest.TestCase):
    def test_a_box_holding_two_clouds_keeps_its_contents(self):
        r = drawform.convert(diagram([
            shape("box", "vpc", "Shared network"),
            shape("a", "queue", "Jobs", "aws", ["box"]),
            shape("g", "topic", "Events", "gcp", ["box"]),
        ]))
        self.assertEqual(sorted(r.modules), ["aws", "gcp"])
        self.assertIn("unknown-cloud", codes(r.report))

    def test_people_belong_to_no_cloud(self):
        users = Shape(id="u", page_id="p", shape_class="ResUsers48LightAWS2024", text="Users")
        r = drawform.convert(diagram([users, shape("run", "Cloud Run", "Site")], [line("l", "u", "run")]))
        self.assertEqual(list(r.modules), ["gcp"])
        self.assertEqual(r.report.relations[0].status, "applied")

    def test_a_scope_alone_does_not_make_a_module(self):
        r = drawform.convert(diagram([shape("reg", "region", "eu-west-1", "aws"), shape("t", "topic", "Events", "gcp")]))
        self.assertEqual(list(r.modules), ["gcp"])

    def test_a_scope_without_a_cloud_is_not_an_error(self):
        _, report = drawform.analyse(diagram([
            shape("z", "zone", "Zone 1"), shape("a", "queue", "Q", "aws"), shape("g", "topic", "T", "gcp"),
        ]))
        self.assertEqual(report.errors, [])

    def test_a_label_that_contradicts_its_cloud_box_is_reported(self):
        _, report = drawform.analyse(diagram([
            Shape(id="g", page_id="p", shape_class="GCP2021GoogleCloudLogoContainer", text="Google Cloud"),
            Shape(id="s", page_id="p", shape_class="RectangleBlock", text="Amazon S3", container_ids=["g"]),
        ]))
        self.assertIn("cloud-conflict", codes(report))


class RegionTests(unittest.TestCase):
    def region(self, text, cloud):
        r = drawform.convert(diagram([shape("r", "region", text, cloud), shape("q", "queue", "Q", cloud, ["r"])]))
        return r.files()["variables.tf"], codes(r.report)

    def test_region_names_people_write(self):
        for text, cloud, code in [("UK South", "azure", "uksouth"), ("East US 2", "azure", "eastus2"), ("Region: West Europe", "azure", "westeurope"),
                                  ("EU (Ireland)", "aws", "eu-west-1"), ("US East (N. Virginia)", "aws", "us-east-1"), ("europe-west2", "gcp", "europe-west2")]:
            with self.subTest(text=text):
                variables, _ = self.region(text, cloud)
                self.assertIn(f'"{code}"', variables)

    def test_a_zone_becomes_a_real_zone_of_the_region(self):
        for cloud, zone, expected in [("aws", "eu-west-2b", ".names[1]"), ("aws", "b", ".names[1]"), ("aws", "2", ".names[1]"), ("gcp", "europe-west2-b", "-b"), ("gcp", "b", "-b")]:
            with self.subTest(cloud=cloud, zone=zone):
                files = drawform.convert(diagram([
                    shape("v", "vpc", "Net", cloud), shape("s", "subnet", "Private", cloud, ["v"], zone=zone), shape("m", "vm", "Web", cloud, ["s", "v"], zone=zone),
                ])).files()
                text = files["network.tf"] + files["compute.tf"]
                self.assertIn(expected, text)
                self.assertNotRegex(text, r'zone += "[a-f0-9]"')

    def test_a_region_box_that_is_not_understood_is_reported(self):
        _, found = self.region("Head office", "aws")
        self.assertIn("bad-region", found)


class ConnectorTests(unittest.TestCase):
    def relation(self, a, b, text="", arrows=(False, True)):
        """What one connector says: its port and paths, and the report."""
        shapes = [shape("a", a, "A", "aws"), shape("b", b, "B", "aws")]
        arch, report = drawform.analyse(diagram(shapes, [line("l", "a", "b", text, arrows)]))
        rel = arch.relations[0] if arch.relations else None
        return ({"port": rel.props.get("port"), "path": rel.paths[0] if rel.paths else None} if rel else None), report

    def test_label_text_that_is_not_a_path_or_port(self):
        for text in ("HTTP / JSON", "nightly 02:00", "/", "10:30 sync", "read/write", "and/or"):
            with self.subTest(text=text):
                self.assertEqual(self.relation("load_balancer", "vm", text)[0], {"port": None, "path": None})

    def test_ports_and_paths_people_write(self):
        for text, key, value in [("TCP/443", "port", "443"), ("HTTPS (8443)", "port", "8443"), ("port 5432", "port", "5432"), (":80", "port", "80"),
                                 ("https://api.example.com/v1/*", "path", "/v1/*"), ("/api/*", "path", "/api/*")]:
            with self.subTest(text=text):
                self.assertEqual(self.relation("load_balancer", "vm", text)[0][key], value)

    def test_the_same_connector_drawn_twice_is_wired_once(self):
        d = diagram([shape("q", "queue", "Jobs", "aws"), shape("f", "function", "Worker", "aws")], [line("1", "q", "f"), line("2", "q", "f")])
        r = drawform.convert(d)
        self.assertEqual(r.files()["messaging.tf"].count('"aws_lambda_event_source_mapping"'), 1)
        self.assertEqual([x.status for x in r.report.relations], ["applied", "applied"])

    def test_two_access_lines_add_up(self):
        d = diagram([shape("t", "nosql", "Orders", "aws"), shape("f", "function", "Api", "aws")], [line("1", "f", "t", "reads"), line("2", "f", "t", "writes")])
        iam = drawform.convert(d).files()["iam.tf"]
        self.assertIn("dynamodb:GetItem", iam)
        self.assertIn("dynamodb:PutItem", iam)

    def test_two_paths_to_one_target_are_both_kept(self):
        d = diagram([shape("lb", "load_balancer", "Edge", "aws"), shape("s", "container_service", "Api", "aws")], [line("1", "lb", "s", "/a/*"), line("2", "lb", "s", "/b/*")])
        edge = drawform.convert(d).files()["edge.tf"]
        self.assertIn('"/a/*"', edge)
        self.assertIn('"/b/*"', edge)

    def test_a_reply_arrow_is_not_a_problem(self):
        d = diagram([shape("u", "user", "Users"), shape("lb", "load_balancer", "Edge", "aws"), shape("v", "vm", "Web", "aws")],
                    [line("1", "u", "lb"), line("2", "lb", "u"), line("3", "lb", "v"), line("4", "v", "lb")])
        _, report = drawform.analyse(d)
        self.assertNotIn("unsupported-connection", codes(report))

    def test_unattached_connectors_are_reported(self):
        _, report = drawform.analyse(diagram([shape("a", "queue", "Jobs", "aws")], [line("l", "a", None)]))
        self.assertIn("dangling-connection", codes(report))
        with self.assertRaises(drawform.ConversionError):
            drawform.convert(diagram([shape("a", "queue", "Jobs", "aws")], [line("l", "a", None)]), Options(strict=True))

    def test_a_connector_to_an_unknown_shape_is_reported(self):
        d = diagram([shape("a", "function", "Api", "aws"), Shape(id="x", page_id="p", text="Stripe")], [line("l", "a", "x")])
        self.assertIn("unread-connection", codes(drawform.analyse(d)[1]))

    def test_a_connector_to_a_custom_resource_is_reported(self):
        d = diagram([shape("a", "function", "Api", "aws"), shape("x", None, "Flow", terraform_type="aws_sfn_state_machine")], [line("l", "a", "x")])
        self.assertIn("unsupported-connection", codes(drawform.analyse(d)[1]))

    def test_double_headed_arrow_message(self):
        _, report = self.relation("queue", "function", arrows=(True, True))
        text = next(f.message for f in report.findings if f.code == "ambiguous-direction")
        self.assertNotIn("no arrowhead", text)


class NamingTests(unittest.TestCase):
    def test_two_things_with_one_label_do_not_collide_in_the_cloud(self):
        for cloud, service, attr in [("aws", "function", "function_name"), ("gcp", "topic", "name"), ("azure", "queue", "name")]:
            with self.subTest(cloud=cloud):
                text = "".join(drawform.convert(diagram([shape("1", service, "Worker", cloud), shape("2", service, "Worker", cloud)])).files().values())
                values = re.findall(rf'^  {attr} += ("[^\n]*worker[^\n]*")$', text, re.M)
                self.assertEqual(len(values), len(set(values)), values)
                self.assertGreaterEqual(len(values), 2)

    def test_long_labels_stay_distinct(self):
        a, b = "Customer notification dispatch worker for email", "Customer notification dispatch worker for messages"
        text = drawform.convert(diagram([shape("1", "function", a, "aws"), shape("2", "function", b, "aws")])).files()["compute.tf"]
        names = re.findall(r'function_name += (".*")', text)
        self.assertEqual(len(set(names)), 2)

    def test_names_do_not_depend_on_shape_order(self):
        def files(flip):
            pair = [shape("s1", "queue", "Jobs", "aws"), shape("s2", "queue", "Jobs", "aws", fifo="true")]
            return drawform.convert(diagram(pair[::-1] if flip else pair)).files()["messaging.tf"]
        blocks = lambda text: sorted(text.strip().split("\n\n"))
        self.assertEqual(blocks(files(False)), blocks(files(True)))


class PageTests(unittest.TestCase):
    def two_pages(self):
        return diagram([shape("a", "queue", "Old", "aws", page="p"), shape("b", "queue", "New", "aws", page="q")], pages=("Current", "Proposed"))

    def test_several_pages_are_pointed_out(self):
        self.assertIn("several-pages", codes(drawform.convert(self.two_pages()).report))

    def test_choosing_a_page_by_title_or_number(self):
        for page in ("Proposed", "proposed", "2"):
            with self.subTest(page=page):
                r = drawform.convert(self.two_pages(), Options(pages=[page]))
                self.assertIn('"new"', r.files()["messaging.tf"])
                self.assertNotIn('"old"', r.files()["messaging.tf"])
                self.assertNotIn("several-pages", codes(r.report))

    def test_an_unknown_page_is_an_error(self):
        with self.assertRaises(ValueError):
            drawform.convert(self.two_pages(), Options(pages=["Nope"]))


class MalformedInputTests(unittest.TestCase):
    BAD_JSON = [
        {"pages": [{"items": []}]}, {"pages": [{"items": {"shapes": "x", "lines": 3}}]}, {"pages": [{"items": {"shapes": [None, 1, {"id": None}]}}]},
        {"pages": [{"index": "first", "items": {}}]}, {"pages": [{"items": {"shapes": [{"id": "a", "textAreas": {"text": "x"}, "customData": {"a": 1}, "contains": []}]}}]},
        {"pages": [{"items": {"lines": [{"id": 1, "endpoint1": "x", "endpoint2": []}], "groups": [{"id": "g", "members": "ab"}]}}]},
        {"pages": [None, {"items": {}}]}, {"pages": [{"shapes": [{"id": "a", "boundingBox": {"x": "nan"}, "text": 5}], "lines": [{"id": "l", "text": 7}]}]},
        {"pages": {}}, {"pages": 5}, [], [1, 2], "null", "5", "[]", "{", '{"pages"', "",
    ]

    def test_malformed_input_never_crashes(self):
        for doc in self.BAD_JSON:
            for source in (doc, json.dumps(doc)) if not isinstance(doc, str) else (doc,):
                with self.subTest(source=str(source)[:60]):
                    try:
                        drawform.convert(source)
                    except (UnknownFormat, drawform.ConversionError):
                        pass

    def test_zip_files_that_are_not_lucid_files(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("word/document.xml", "<x/>")
        for data in (buf.getvalue(), b"PK\x03\x04broken"):
            with self.assertRaises(UnknownFormat):
                parse(data)

    def test_csv_with_oversized_or_odd_cells(self):
        head = "Id,Name,Shape Library,Page ID,Contained By,Group,Line Source,Line Destination,Source Arrow,Destination Arrow,Status,Text Area 1\n"
        for body in ("3,Amazon SQS,AWS,2,,,,,,,," + "x" * 200_000 + "\n", '3,Amazon SQS,AWS,2,"3|3|3",,,,,,,Self\n', "3,Amazon SQS\n", "3,Amazon SQS,AWS,2,,,,,,,,a,b,c,d\n", '3,"unclosed,AWS,2\n'):
            with self.subTest(body=body[:30]):
                parse(head + body)

    def test_text_that_cannot_be_written_as_utf8(self):
        d = diagram([shape("a", "queue", "Jobs \ud800 \x00", "aws")])
        for text in drawform.convert(d).files().values():
            text.encode("utf-8")

    def test_a_missing_file_says_so(self):
        with self.assertRaises(FileNotFoundError):
            parse("no-such-diagram.csv")

    def test_the_same_id_on_two_pages(self):
        doc = {"title": "D", "pages": [{"id": f"p{i}", "title": f"P{i}", "items": {"shapes": [
            {"id": "x", "class": "ArchAmazonSimpleQueueServiceAWS2024", "textAreas": [{"text": f"Q{i}"}]}]}} for i in (1, 2)]}
        text = drawform.convert(doc).files()["messaging.tf"]
        self.assertIn('"q1"', text)
        self.assertIn('"q2"', text)


if __name__ == "__main__":
    unittest.main()
