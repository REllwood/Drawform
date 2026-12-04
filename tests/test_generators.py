"""End-to-end tests: examples in, Terraform out.

Golden files under tests/golden pin the exact output, so any change to the
generated Terraform shows up in review. Refresh them with:

    UPDATE_GOLDEN=1 python -m unittest tests.test_generators
"""

import os
import unittest
from pathlib import Path

import drawform
from drawform import ConversionError, Options
from drawform.model import Diagram, Line, Page, Shape

ROOT = Path(__file__).resolve().parent.parent
EXAMPLES = ROOT / "examples"
GOLDEN = Path(__file__).resolve().parent / "golden"
FIXTURES = Path(__file__).resolve().parent / "fixtures"
CASES = {
    "aws-shop": EXAMPLES / "aws-shop.csv",
    "gcp-orders": EXAMPLES / "gcp-orders.json",
    "azure-claims": EXAMPLES / "azure-claims.json",
    "aws-coverage": FIXTURES / "aws-coverage.json",
    "gcp-coverage": FIXTURES / "gcp-coverage.json",
    "azure-coverage": FIXTURES / "azure-coverage.json",
    "aws-implicit": FIXTURES / "aws-implicit.json",
    "gcp-implicit": FIXTURES / "gcp-implicit.json",
    "azure-implicit": FIXTURES / "azure-implicit.json",
    "aws-lucid-export": FIXTURES / "lucid-export" / "shop-orders.json",
}


def files_of(name):
    return drawform.convert(str(CASES[name])).files()


class GoldenTests(unittest.TestCase):
    def check(self, name):
        files = files_of(name)
        folder = GOLDEN / name
        if os.environ.get("UPDATE_GOLDEN"):
            if folder.exists():
                for old in sorted(folder.rglob("*"), reverse=True):
                    old.unlink() if old.is_file() else old.rmdir()
            for rel, text in files.items():
                path = folder / rel
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text, encoding="utf-8")
        expected = {str(p.relative_to(folder)): p.read_text(encoding="utf-8") for p in folder.rglob("*") if p.is_file()}
        self.assertEqual(sorted(files), sorted(expected), "set of generated files changed")
        for rel, text in files.items():
            self.assertEqual(text, expected[rel], f"{name}/{rel} changed. Review it, then refresh with UPDATE_GOLDEN=1")

    def test_aws(self):
        self.check("aws-shop")

    def test_gcp(self):
        self.check("gcp-orders")

    def test_azure(self):
        self.check("azure-claims")

    def test_coverage_diagrams(self):
        for name in ("aws-coverage", "gcp-coverage", "azure-coverage", "aws-implicit", "gcp-implicit", "azure-implicit", "aws-lucid-export"):
            with self.subTest(name=name):
                self.check(name)

    def test_output_is_deterministic(self):
        for name in CASES:
            with self.subTest(name=name):
                self.assertEqual(files_of(name), files_of(name))


class AwsContentTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.files = files_of("aws-shop")

    def test_database_uses_sibling_subnets(self):
        self.assertIn("subnet_ids = [aws_subnet.data_subnet_a.id, aws_subnet.data_subnet_b.id]", self.files["data.tf"])

    def test_no_secrets_and_encryption_on(self):
        data = self.files["data.tf"]
        self.assertIn("manage_master_user_password = true", data)
        self.assertNotIn("password    =", data)
        self.assertIn("storage_encrypted           = true", data)
        self.assertIn("restrict_public_buckets = true", data)

    def test_cdn_only_load_balancer_is_locked_to_cloudfront(self):
        self.assertIn("com.amazonaws.global.cloudfront.origin-facing", self.files["network.tf"])
        self.assertNotIn('cidr_ipv4                    = "0.0.0.0/0"', self.files["network.tf"])

    def test_connectors_become_least_privilege_iam(self):
        iam = self.files["iam.tf"]
        self.assertIn('"sns:Publish"', iam)
        self.assertIn('Sid      = "PaymentApiKeyRead"', iam)
        self.assertNotIn('"*"', iam)

    def test_asg_instances_absorbed(self):
        self.assertNotIn('resource "aws_instance"', self.files["compute.tf"])
        self.assertRegex(self.files["compute.tf"], r'instance_type\s+= "t3.small"')


class GcpContentTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.files = files_of("gcp-orders")

    def test_apis_enabled(self):
        self.assertIn('service            = "run.googleapis.com"', self.files["apis.tf"])

    def test_cloud_sql_is_private_with_iam_users(self):
        data = self.files["data.tf"]
        self.assertIn("ipv4_enabled    = false", data)
        self.assertIn('type     = "CLOUD_IAM_SERVICE_ACCOUNT"', data)
        self.assertIn("google_service_networking_connection.vpc_network", data)

    def test_region_from_diagram(self):
        self.assertIn('default     = "europe-west2"', self.files["variables.tf"])


class AzureContentTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.files = files_of("azure-claims")

    def test_secretless_defaults(self):
        data = self.files["data.tf"]
        self.assertIn("password_auth_enabled         = false", data)
        self.assertIn("shared_access_key_enabled       = false", data)
        self.assertIn("local_authentication_enabled = false", data)

    def test_registered_providers_are_exactly_what_is_used(self):
        self.assertIn('"Microsoft.App"', self.files["providers.tf"])
        self.assertNotIn('"Microsoft.Sql"', self.files["providers.tf"])

    def test_path_routing_on_application_gateway(self):
        edge = self.files["edge.tf"]
        self.assertIn('rule_type          = "PathBasedRouting"', edge)
        self.assertIn('paths                      = ["/api/*"]', edge)


class SafetyTests(unittest.TestCase):
    def doc(self, *shapes, lines=()):
        return Diagram(
            title="Inject ${test}",
            source_format="lucid-api",
            pages=[Page(id="p")],
            shapes=[Shape(page_id="p", order=i, **s) for i, s in enumerate(shapes)],
            lines=[Line(page_id="p", order=50 + i, **ln) for i, ln in enumerate(lines)],
        )

    def test_label_text_cannot_inject_hcl(self):
        evil = 'Orders"}\nresource "null_resource" "x" {\n  ${file("/etc/passwd")}'
        result = drawform.convert(self.doc(dict(id="a", shape_class="ArchAmazonSimpleQueueServiceAWS2024", text=evil)))
        out = "".join(result.files().values())
        self.assertNotIn('resource "null_resource"', out)
        self.assertNotIn('${file("/etc/passwd")}', out)

    def test_multi_cloud_goes_to_subfolders(self):
        result = drawform.convert(self.doc(
            dict(id="a", shape_class="ArchAmazonSimpleQueueServiceAWS2024", text="Q"),
            dict(id="b", shape_class="GCP2021PubsubIcon", text="T"),
        ))
        self.assertIn("aws/messaging.tf", result.files())
        self.assertIn("gcp/messaging.tf", result.files())

    def test_strict_mode_fails_on_unsupported_services(self):
        with self.assertRaises(ConversionError):
            drawform.convert(self.doc(
                dict(id="a", shape_class="ArchAmazonSimpleQueueServiceAWS2024", text="Q"),
                dict(id="b", shape_class="", text="Amazon EventBridge"),
            ), Options(strict=True))

    def test_empty_diagram_fails(self):
        with self.assertRaises(ConversionError):
            drawform.convert(self.doc(dict(id="a", shape_class="TextBlock", text="Hello")))

    def test_passthrough_resource(self):
        result = drawform.convert(self.doc(
            dict(id="a", shape_class="", text="Workflow", data={
                "terraform_type": "aws_sfn_state_machine",
                "tf.name": "orders",
                "tf.role_arn": "expr:aws_iam_role.x.arn",
                "tf.definition": '{"StartAt": "A"}',
                "tf.logging_configuration.level": "ERROR",
            }),
        ))
        custom = result.files()["custom.tf"]
        self.assertIn('resource "aws_sfn_state_machine" "workflow"', custom)
        self.assertIn('role_arn = "expr:aws_iam_role.x.arn"', custom, "expressions stay text unless allowed")
        self.assertIn("logging_configuration {", custom)
        self.assertTrue([f for f in result.report.findings if f.code == "expression-blocked"])

    def test_expressions_when_allowed(self):
        result = drawform.convert(self.doc(
            dict(id="a", shape_class="", text="Workflow", data={
                "terraform_type": "aws_sfn_state_machine",
                "tf.role_arn": "expr:aws_iam_role.x.arn",
                "tf.definition": 'json:{"StartAt": "A"}',
            }),
        ), Options(allow_expressions=True))
        custom = result.files()["custom.tf"]
        self.assertIn("role_arn = aws_iam_role.x.arn", custom)
        self.assertIn("definition = jsonencode({", custom)

    def test_unsupported_engine_is_not_guessed(self):
        result = drawform.convert(self.doc(
            dict(id="db", shape_class="ArchAmazonRDSAWS2024", text="DB", data={"engine": "oracle"}),
            dict(id="fn", shape_class="ArchAWSLambdaAWS2024", text="Fn"),
            lines=[dict(id="l", source_id="fn", target_id="db", target_arrow=True)],
        ))
        self.assertNotIn("aws_db_instance", "".join(result.files().values()))
        self.assertEqual(result.report.shape("db").status, "unresolved")
        self.assertEqual(result.report.relations[0].status, "unsupported")

    def test_kms_grants_do_not_depend_on_line_order(self):
        shapes = (
            dict(id="fn", shape_class="ArchAWSLambdaAWS2024", text="Fn"),
            dict(id="b", shape_class="ArchAmazonSimpleStorageServiceAWS2024", text="Data"),
            dict(id="k", shape_class="ArchAWSKeyManagementServiceAWS2024", text="Key"),
        )
        uses = dict(id="l1", source_id="fn", target_id="b", target_arrow=True)
        enc = dict(id="l2", source_id="b", target_id="k", target_arrow=True)
        for lines in ([uses, enc], [enc, uses]):
            iam = drawform.convert(self.doc(*shapes, lines=lines)).files()["iam.tf"]
            self.assertIn('"kms:Decrypt"', iam)

    def test_name_prefix_is_checked(self):
        with self.assertRaises(ValueError):
            drawform.convert(self.doc(dict(id="a", shape_class="ArchAmazonSimpleQueueServiceAWS2024", text="Q")), Options(name_prefix="Bad_Prefix"))

    def test_tf_overrides_on_generated_resource(self):
        result = drawform.convert(self.doc(
            dict(id="a", shape_class="ArchAmazonSimpleQueueServiceAWS2024", text="Q", data={"tf.delay_seconds": "5"}),
        ))
        self.assertIn("delay_seconds              = 5", result.files()["messaging.tf"])


if __name__ == "__main__":
    unittest.main()
