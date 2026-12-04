import io
import json
import unittest
import zipfile

from drawform.parsers import UnknownFormat, parse

API_DOC = {
    "id": "8e7b19ec-27ff-40e3-beb8-03f51b1661b2",
    "title": "Doc",
    "product": "lucidchart",
    "pages": [
        {
            "id": "p1",
            "title": "Page 1",
            "index": 0,
            "customData": [{"name": "cloud", "value": "aws"}],
            "items": {
                "shapes": [
                    {"id": "vpc", "class": "VirtualPrivateCloudVPCAWS2024", "textAreas": [{"label": "Text", "text": "VPC"}],
                     "customData": [], "linkedData": [], "contains": {"shapes": ["ec2"], "lines": [], "groups": ["g1"]}},
                    {"id": "ec2", "class": "ArchAmazonEC2AWS2024", "textAreas": [{"label": "Text", "text": "Web"}, {"label": "Text1", "text": "t3.small"}],
                     "customData": [{"key": "port", "value": "8080"}], "linkedData": []},
                    {"id": "db", "class": "ArchAmazonRDSAWS2024", "textAreas": [], "customData": [{"key": "engine", "value": None}], "linkedData": []},
                ],
                "lines": [
                    {"id": "l1", "endpoint1": {"style": "None", "connectedTo": "ec2"}, "endpoint2": {"style": "Arrow", "connectedTo": "db"},
                     "textAreas": [{"label": "t0", "text": "SQL"}], "customData": [], "linkedData": []},
                    {"id": "l2", "endpoint1": {"style": "Open Arrow", "connectedTo": "db"}, "endpoint2": {"style": "None", "connectedTo": None},
                     "textAreas": [], "customData": [], "linkedData": []},
                ],
                "groups": [{"id": "g1", "members": ["db"]}],
                "layers": [],
            },
        }
    ],
}

CSV = """Id,Name,Shape Library,Page ID,Contained By,Group,Line Source,Line Destination,Source Arrow,Destination Arrow,Status,Text Area 1,Text Area 2,Comments,engine
1,Document,,,,,,,,,Draft,My doc,,,
2,Page,,,,,,,,,,Page 1,,,
3,AWS Cloud,AWS Architecture 2021,2,,,,,,,,AWS Cloud,,,
4,VPC,AWS Architecture 2021,2,3,,,,,,,VPC,,,
5,Amazon RDS,AWS Architecture 2021,2,3|4,9,,,,,,Orders,DB,,postgres
6,Swim lane child,Flowchart Shapes,2,7:2|4,,,,,,,Lane item,,,
7,Swim lane,Flowchart Shapes,2,,,,,,,,Lanes,,,
8,Line,,2,,,5,4,None,Arrow,,reads,,,
9,Group 1,,2,,,,,,,,,,,
"""


class ApiParserTests(unittest.TestCase):
    def test_shapes_lines_and_custom_data(self):
        d = parse(API_DOC)
        self.assertEqual(d.source_format, "lucid-api")
        self.assertEqual(d.title, "Doc")
        ec2 = d.shape("ec2")
        self.assertEqual(ec2.shape_class, "ArchAmazonEC2AWS2024")
        self.assertEqual(ec2.text, "Web\nt3.small")
        self.assertEqual(ec2.data, {"port": "8080"})
        self.assertEqual(d.shape("db").data, {"engine": ""})
        self.assertEqual(d.pages[0].data, {"cloud": "aws"}, "documented `name` spelling is accepted too")

    def test_contains_is_inverted_and_groups_expanded(self):
        d = parse(API_DOC)
        self.assertEqual(d.shape("ec2").container_ids, ["vpc"])
        self.assertEqual(d.shape("db").container_ids, ["vpc"])
        self.assertEqual(d.shape("db").group_ids, ["g1"])

    def test_arrows_and_dangling_lines(self):
        d = parse(API_DOC)
        l1, l2 = d.lines
        self.assertEqual((l1.source_id, l1.target_id, l1.source_arrow, l1.target_arrow), ("ec2", "db", False, True))
        self.assertEqual(l1.text, "SQL")
        self.assertEqual((l2.source_id, l2.target_id, l2.source_arrow), ("db", None, True))

    def test_json_text_is_accepted(self):
        self.assertEqual(parse(json.dumps(API_DOC)).title, "Doc")


class CsvParserTests(unittest.TestCase):
    def test_document_pages_and_shapes(self):
        d = parse(CSV)
        self.assertEqual(d.source_format, "lucid-csv")
        self.assertEqual(d.title, "My doc")
        self.assertEqual([p.title for p in d.pages], ["Page 1"])
        rds = d.shape("5")
        self.assertEqual((rds.shape_class, rds.library), ("Amazon RDS", "AWS Architecture 2021"))
        self.assertEqual(rds.text, "Orders\nDB")
        self.assertEqual(rds.data, {"engine": "postgres"})
        self.assertEqual(rds.container_ids, ["3", "4"])

    def test_swim_lane_suffix_is_dropped(self):
        self.assertEqual(parse(CSV).shape("6").container_ids, ["7", "4"])

    def test_lines_and_groups(self):
        d = parse(CSV)
        self.assertEqual(len(d.lines), 1)
        line = d.lines[0]
        self.assertEqual((line.source_id, line.target_id, line.target_arrow, line.text), ("5", "4", True, "reads"))
        self.assertEqual([g.id for g in d.groups], ["9"])
        self.assertIn("9", d.shape("5").group_ids)

    def test_header_variant_without_status_and_comments(self):
        text = "ID,Name,Shape Library,Page ID,Contained By,Group,Line Source,Line Destination,Source Arrow,Destination Arrow,Text Area 1\n2,Page,,,,,,,,,P\n3,AWS Lambda,AWS Architecture 2019,2,,,,,,,Fn\n"
        d = parse(text)
        self.assertEqual(d.shape("3").shape_class, "AWS Lambda")


class StandardImportTests(unittest.TestCase):
    DOC = {
        "version": 1,
        "pages": [
            {
                "id": "p",
                "title": "P",
                "shapes": [
                    {"id": "vpc", "type": "namedContainer", "className": "VirtualPrivateCloudVPCAWS2024",
                     "boundingBox": {"x": 0, "y": 0, "w": 500, "h": 500}, "text": "<b>VPC</b>"},
                    {"id": "s3", "type": "namedShape", "className": "ArchAmazonSimpleStorageServiceAWS2024",
                     "boundingBox": {"x": 10, "y": 10, "w": 50, "h": 50}, "text": "Bucket", "customData": [{"key": "k", "value": "v"}]},
                ],
                "lines": [
                    {"id": "l", "lineType": "straight", "endpoint1": {"type": "shapeEndpoint", "shapeId": "s3", "style": "none"},
                     "endpoint2": {"type": "shapeEndpoint", "shapeId": "vpc", "style": "arrow"}, "text": [{"text": "x", "position": 0.5, "side": "middle"}]},
                ],
                "groups": [{"id": "g", "items": ["s3"]}],
            }
        ],
    }

    def test_bounding_boxes_and_text(self):
        d = parse(self.DOC)
        self.assertEqual(d.source_format, "lucid-standard-import")
        self.assertTrue(d.shape("vpc").bbox.contains(d.shape("s3").bbox))
        self.assertEqual(d.shape("vpc").text, "VPC")
        self.assertEqual(d.shape("s3").data, {"k": "v"})
        self.assertEqual((d.lines[0].source_id, d.lines[0].target_arrow, d.lines[0].text), ("s3", True, "x"))

    def test_lucid_zip(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("document.json", json.dumps(self.DOC))
        d = parse(buf.getvalue())
        self.assertEqual(len(d.shapes), 2)


class DetectionTests(unittest.TestCase):
    def test_unknown_inputs_are_rejected(self):
        with self.assertRaises(UnknownFormat):
            parse("hello world")
        with self.assertRaises(UnknownFormat):
            parse({"something": "else"})


if __name__ == "__main__":
    unittest.main()
