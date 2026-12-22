"""Random and hostile diagrams. Whatever is drawn, the output has to hold together.

DRAWFORM_FUZZ=3000 tries more diagrams, and DRAWFORM_FUZZ_FIRST=5000 other ones.
A failure names its seed, so `diagram(seed)` draws the same picture again.
"""

import collections
import copy
import os
import random
import re
import unittest

import drawform
from drawform import catalog
from drawform.model import BBox, Diagram, Line, Page, Shape
from drawform.topology import PAIRS

COUNT = int(os.environ.get("DRAWFORM_FUZZ", "250"))
FIRST = int(os.environ.get("DRAWFORM_FUZZ_FIRST", "0"))

LABELS = [
    "Web server", "Orders DB", "Orders DB", "Worker", "", " ", "1", "123 go", "main", "default", "A" * 200, "Zażółć gęślą jaźń", "注文データベース", "Prod / API (v2)",
    'He said "hi"', "${var.secret}", "%{ for x in y }", "back\\slash", "tab\there", "Line one\nline two", "\u0000nul", "emoji 🚀", "10.0.0.0/16", "999.1.1.1/40", "eu-west-2",
    "UK South", "db-", "-lead", "example.com", "postgres", "MySQL 8", "Oracle", "FIFO jobs", "public", "private", "internal", "Availability Zone A", "public subnet",
]
DATA = {
    "size": ["t3.micro", "banana", "", "t4g.nano"], "port": ["80", "8080", "abc", "0", "99999"], "cidr": ["10.0.0.0/16", "10.0.5.0/24", "nope", "10.0.0.0/30", "fd00::/8"],
    "engine": ["postgres", "mysql", "sqlserver", "oracle", ""], "multi_az": ["true", "maybe"], "public": ["true", "false"], "count": ["0", "3", "-2", "many"], "min": ["0", "9"],
    "max": ["1", "0"], "memory": ["512", "1Gi", "x"], "runtime": ["python", "nodejs", "go", "cobol"], "image": ["nginx:1.27", "", 'a"b'], "domain": ["example.org", "not a domain"],
    "fifo": ["true"], "region": ["eu-west-1", "nowhere", "westeurope"], "zone": ["eu-west-1a", "2"], "name": ["thing", "9lives", ""], "variant": ["network", "aurora", "weird"],
    "health_path": ["/healthz", "nope"], "version": ["1.30", "abc"], "tf.custom": ["1", "[1, 2]", '{"a\\n": {"b": 1}}', "expr:foo.bar", "json:{bad"], "skip": ["true"],
    "parent": ["Web server", "s1", "ghost"], "resource_name": ["Custom Name", "!!!"],
}
WORDS = ["", "", "", "HTTPS", ":443", ":8080", "/api/*", "/", "reads", "writes", "reads and writes", "publish", "02:00", "/orders/{id}", "www.example.com", "${x}", "//"]


def diagram(seed):
    r = random.Random(seed)
    clouds = r.sample(drawform.CLOUDS, 2 if r.random() < 0.15 else 1)
    shapes, lines = [], []

    def add(kind, cloud):
        data = {"service": kind, **({"cloud": cloud} if cloud else {})}
        for key in r.sample(sorted(DATA), r.choice([0, 0, 1, 2, 4])):
            data[key] = r.choice(DATA[key])
        shapes.append(Shape(id=f"s{len(shapes)}", page_id=r.choice("pppq"), text=r.choice(LABELS), data=data))
        return shapes[-1]

    def pick(kind, cloud):
        have = [s for s in shapes if s.data["service"] == kind and s.data.get("cloud") == cloud]
        return r.choice(have) if have and r.random() < 0.7 else add(kind, cloud)

    for _ in range(r.choice([1, 2, 3, 5, 8, 13, 25])):
        add(r.choice(sorted(catalog.KINDS)), r.choice([*clouds, *clouds, None]))
    for i in range(r.choice([0, 1, 3, 6, 12, 25])):
        if r.random() < 0.85:
            cloud = r.choice(clouds)
            ends = [pick(kind, cloud).id for kind in r.choice(sorted(PAIRS))]
        else:
            ends = [r.choice([r.choice(shapes).id, None, "ghost"]) for _ in range(2)]
        for a, b in [ends] + ([ends[::-1]] if r.random() < 0.1 else []):
            lines.append(Line(id=f"l{len(lines)}", page_id="p", source_id=a, target_id=b, source_arrow=r.random() < 0.08, target_arrow=r.random() < 0.92, text=r.choice(WORDS), order=i))
    boxes = [s for s in shapes if catalog.KINDS[s.data["service"]].container]
    geometric = r.random() < 0.3
    for i, s in enumerate(shapes):
        s.order = i
        if geometric:
            size = r.choice([1000, 600, 300]) if s in boxes else 50
            s.bbox = BBox(r.uniform(0, 800), r.uniform(0, 800), size, size)
        else:
            s.container_ids = [b.id for b in r.sample(boxes, min(len(boxes), r.choice([0, 1, 1, 2, 3]))) if b is not s]
    return Diagram(title=r.choice(["Shop", "", "9 lives", "Zażółć", "A" * 80, "${x}"]), source_format=r.choice(["lucid-api", "lucid-csv"]),
                   pages=[Page("p", "One"), Page("q", "Two", 1)], shapes=shapes, lines=lines)


BLOCK = re.compile(r'^(resource|data) "([^"]+)" "([^"]+)" \{(?:\}|\n(.*?)^\})', re.M | re.S)
IDENTITY = re.compile(r"^  (?:name|bucket|account_id|secret_id|repository_id|identifier|cluster_identifier|function_name)\s+= (.*)$", re.M)
PARENT = re.compile(r"^  ((?!resource_group|network\b|subnet)\w*(?:_id|_name|_arn|_group|instance|key_ring|cluster|managed_zone)|role|member|user|zone)\s+= (.*)$", re.M)
NOT_UNIQUE = {"random_password", "aws_iam_role_policy", "aws_kms_key"}
REFERENCE = re.compile(r'(?<![\w."-])(data\.)?((?:aws|google|azurerm|random|archive)_[a-z0-9_]+)\.([A-Za-z_][\w-]*)')


def code_only(text):
    """Drop string literals, but keep what they interpolate."""
    return re.sub(r'"(?:[^"\\]|\\.)*"', lambda m: " ".join(re.findall(r"(?<!\$)\$\{([^}]*)\}", m.group())), text)


def problems(result):
    folders = {}
    for name, text in result.files().items():
        if name.endswith(".tf"):
            folders[name.rpartition("/")[0]] = folders.get(name.rpartition("/")[0], "") + text + "\n"
    for text in folders.values():
        uses, taken = {}, {}
        for what, kind, name, body in BLOCK.findall(text):
            # A name may repeat below different parents, for example in two DNS zones.
            same = (what, kind, IDENTITY.findall(body) or body, PARENT.findall(body))
            if what == "resource" and kind not in NOT_UNIQUE and taken.setdefault(repr(same), name) != name:
                yield f"{kind}.{name} and {taken[repr(same)]} are the same thing in the cloud"
            address = ("data." if what == "data" else "") + f"{kind}.{name}"
            if address in uses:
                yield f"{address} is declared twice"
            uses[address] = {"".join(m) if not m[1] else f"{m[0]}{m[1]}.{m[2]}" for m in REFERENCE.findall(code_only(body))}
        for address in {f"{m[0]}{m[1]}.{m[2]}" for m in REFERENCE.findall(code_only(text))} - set(uses):
            yield f"{address} is used but not declared"
        for name in set(re.findall(r"\bvar\.(\w+)", code_only(text))) - set(re.findall(r'^variable "(\w+)"', text, re.M)):
            yield f"var.{name} is used but not declared"
        left = {a: refs & set(uses) for a, refs in uses.items()}
        while ready := [a for a, refs in left.items() if not refs & set(left)]:
            for a in ready:
                del left[a]
        if left:
            yield f"these depend on each other in a circle: {sorted(left)}"
    for line in result.report.relations:
        if line.status == "applied" and not line.effects:
            yield f"connector {line.line_id} is reported as applied but did nothing"
        if line.status != "applied" and not line.evidence:
            yield f"connector {line.line_id} is {line.status} without a reason"
    explained = {f.shape_id for f in result.report.findings}
    for shape in result.report.shapes:
        if shape.status == "resource" and not shape.addresses and shape.shape_id not in explained:
            yield f"shape {shape.shape_id} is reported as a resource but made nothing"


def redrawn(drawing, seed):
    """The same picture, with everything drawn in another order."""
    other, r = copy.deepcopy(drawing), random.Random(seed)
    for items in (other.shapes, other.lines):
        r.shuffle(items)
        for i, item in enumerate(items):
            item.order = i
    return other


def contents(result):
    """What is built, without the parts that may follow drawing order: ranges, rule priorities, rule descriptions, statement ids and the order of lists."""
    out = collections.Counter()
    blocks = [b for name, text in result.files().items() if name.endswith(".tf") for b in BLOCK.findall(text)]
    apis = {name: re.search(r"^  path\s.*$", body, re.M)[0] for _, kind, name, body in blocks if kind == "azurerm_api_management_api"}
    for _, kind, _, body in blocks:
        if kind.startswith("azurerm_api_management_api"):
            # The first API of a target has the plain name, and a second one adds its path. So the path says which API is meant.
            body = re.sub(r"^  (?:name|operation_id)\s.*$", "", body, flags=re.M)
            body = re.sub(r"azurerm_api_management_api\.(\w+)\.name", lambda m: apis[m[1]], body)
            body = re.sub(r'^\s+(?:description|priority|Sid|availability_zone)\s.*$|"[\d.]+/\d+"', "", body, flags=re.M)
            out[kind, " ".join(sorted(re.findall(r"[^\s,\[\]]+", body)))] += 1
    return out


class RandomDiagramTests(unittest.TestCase):
    def test_drawing_order_changes_nothing_without_a_word(self):
        for seed in range(FIRST, FIRST + COUNT, 3):
            with self.subTest(seed=seed):
                drawing = diagram(seed)
                for shape in drawing.shapes:
                    shape.text += f" {shape.id}"  # Every label is different, so a finding that names another shape reads differently.
                try:
                    results = [drawform.convert(d) for d in (drawing, redrawn(drawing, seed))]
                except drawform.ConversionError:
                    continue
                # Ranges and zones always follow the order, and contents() leaves them out.
                findings = [{(f.code, f.message, f.shape_id) for f in r.report.findings if f.code not in ("chosen-cidr", "chosen-zone")} for r in results]
                if findings[0] == findings[1]:
                    self.assertEqual(contents(results[0]), contents(results[1]))

    def test_every_diagram_gives_sound_terraform_or_a_clear_refusal(self):
        converted = 0
        for seed in range(FIRST, FIRST + COUNT):
            with self.subTest(seed=seed):
                drawing = diagram(seed)
                try:
                    result = drawform.convert(drawing)
                except drawform.ConversionError as refusal:
                    self.assertTrue(str(refusal))
                    continue
                converted += 1
                self.assertEqual(list(problems(result)), [])
                self.assertEqual({s.id for s in drawing.shapes}, {s.shape_id for s in result.report.shapes}, "every shape has a decision")
                self.assertEqual({ln.id for ln in drawing.lines}, {r.line_id for r in result.report.relations}, "every connector has a decision")
                if seed % 5 == 0:
                    self.assertEqual(drawform.convert(diagram(seed)).files(), result.files(), "the same diagram gives the same output")
        self.assertGreater(converted, COUNT * 0.9)


if __name__ == "__main__":
    unittest.main()
