"""Optional checks with a real Terraform binary.

- DRAWFORM_TERRAFORM=/path/to/terraform runs `terraform fmt -check` on every
  golden output (no downloads needed).
- Adding DRAWFORM_VALIDATE=1 also runs `terraform validate` against the real
  provider schemas, and `terraform test` with mocked cloud APIs. The mocked apply
  gives every name and argument a real value, so the providers check them too.
  That downloads the providers, so point TF_PLUGIN_CACHE_DIR at a shared cache.
- DRAWFORM_CLOUD=aws (or gcp, azure) checks one cloud only.
"""

import json
import os
import random
import re
import shutil
import subprocess
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import drawform
from drawform import hcl
from drawform.parsers import parse

HERE = Path(__file__).resolve().parent
GOLDEN = HERE / "golden"
TERRAFORM = os.environ.get("DRAWFORM_TERRAFORM")
CLOUD = os.environ.get("DRAWFORM_CLOUD", "")
LONGEST_PREFIX = "customer-platform-pro"
SSH_KEY = (
    "ssh-rsa AAAAB3NzaC1yc2EAAAADAQABAAABAQC1ihV/2HsSmDcegjAiOnsjJUXFMO1no4k2BWNcrEooylDfo0dNADcJ+JLntUiRIfVpyfjyVYCNJp7/20kZEJSsQGhX/VWfeZCwToJFIjGiTjkz8fi+ciu3IeNhRANenGSMNxRqTyDT3Z8egqreCmaC2w+9/iCjiKgUubzxEHlWzoxA6mquEGIZIiVT+GOHGpm+PR0r6H3gYGP4u++PEX95YY2jpompyVtRuuQMir0jiVzec6bj/DGdhQ6CjuUXXRR2fRJzpB+CYVqYuGhOLme4Ty675iLXuPhcNsFee6KPDoYq3GIC1Bacw92ZpMw/j7h85oRa7Yy2+uqMfExxjxz1"
)

ACCOUNT = "123456789012"
UUID = "00000000-0000-0000-0000-000000000001"
AZURE = f"/subscriptions/{UUID}/resourceGroups/x"
# What the mocked APIs return where a random string would not do.
MOCKS = {
    "aws": {
        "data aws_availability_zones": {"names": ["us-east-1a", "us-east-1b", "us-east-1c"]},
        "data aws_partition": {"partition": "aws"},
        "data aws_caller_identity": {"account_id": ACCOUNT},
        "resource aws_launch_template": {"id": "lt-0123456789abcdef0"},
        "resource aws_db_instance": {"master_user_secret": [{"secret_arn": f"arn:aws:secretsmanager:us-east-1:{ACCOUNT}:secret:x", "secret_status": "active", "kms_key_id": "x"}]},
        "resource aws_rds_cluster": {"master_user_secret": [{"secret_arn": f"arn:aws:secretsmanager:us-east-1:{ACCOUNT}:secret:x", "secret_status": "active", "kms_key_id": "x"}]},
        **{
            f"resource {kind}": {attribute: f"arn:aws:{service}"}
            for kind, attribute, service in [
                ("aws_iam_role", "arn", f"iam::{ACCOUNT}:role/x"),
                ("aws_lb", "arn", f"elasticloadbalancing:us-east-1:{ACCOUNT}:loadbalancer/app/x/50dc6c495c0c9188"),
                ("aws_lb_target_group", "arn", f"elasticloadbalancing:us-east-1:{ACCOUNT}:targetgroup/x/50dc6c495c0c9188"),
                ("aws_lb_listener", "arn", f"elasticloadbalancing:us-east-1:{ACCOUNT}:listener/app/x/50dc6c495c0c9188/50dc6c495c0c9188"),
                ("aws_lambda_function", "arn", f"lambda:us-east-1:{ACCOUNT}:function:x"),
                ("aws_kms_key", "arn", f"kms:us-east-1:{ACCOUNT}:key/x"),
                ("aws_sns_topic", "arn", f"sns:us-east-1:{ACCOUNT}:x"),
                ("aws_sqs_queue", "arn", f"sqs:us-east-1:{ACCOUNT}:x"),
                ("aws_s3_bucket", "arn", "s3:::x"),
                ("aws_cloudfront_distribution", "arn", f"cloudfront::{ACCOUNT}:distribution/x"),
                ("aws_dynamodb_table", "arn", f"dynamodb:us-east-1:{ACCOUNT}:table/x"),
                ("aws_ecr_repository", "arn", f"ecr:us-east-1:{ACCOUNT}:repository/x"),
                ("aws_ecs_task_definition", "arn", f"ecs:us-east-1:{ACCOUNT}:task-definition/x:1"),
                ("aws_secretsmanager_secret", "arn", f"secretsmanager:us-east-1:{ACCOUNT}:secret:x"),
                ("aws_apigatewayv2_api", "execution_arn", f"execute-api:us-east-1:{ACCOUNT}:x"),
            ]
        },
    },
    "gcp": {
        "resource google_compute_network": {"id": "projects/drawform-test/global/networks/x"},
        "resource google_compute_subnetwork": {"id": "projects/drawform-test/regions/us-central1/subnetworks/x"},
        "resource google_service_account": {"email": "x@drawform-test.iam.gserviceaccount.com"},
        "resource google_kms_key_ring": {"id": "projects/drawform-test/locations/us-central1/keyRings/x"},
        "resource google_kms_crypto_key": {"id": "projects/drawform-test/locations/us-central1/keyRings/x/cryptoKeys/x"},
        "resource google_pubsub_topic": {"id": "projects/drawform-test/topics/x"},
        "resource google_pubsub_subscription": {"id": "projects/drawform-test/subscriptions/x"},
        "resource google_project_service_identity": {"member": "serviceAccount:x@gcp-sa-pubsub.iam.gserviceaccount.com"},
        "data google_storage_project_service_account": {"email_address": "x@gs-project-accounts.iam.gserviceaccount.com"},
    },
    "azure": {
        "data azurerm_client_config": {"tenant_id": UUID, "object_id": UUID, "subscription_id": UUID, "client_id": UUID},
        "resource azurerm_key_vault_key": {"id": "https://x.vault.azure.net/keys/x/0123456789abcdef0123456789abcdef"},
        **{
            f"resource azurerm_{kind}": {"id": f"{AZURE}/providers/Microsoft.{path}/x", **more}
            for kind, path, more in [
                ("resource_group", "Resources/x", {}),
                ("virtual_network", "Network/virtualNetworks", {}),
                ("subnet", "Network/virtualNetworks/x/subnets", {}),
                ("network_security_group", "Network/networkSecurityGroups", {}),
                ("network_interface", "Network/networkInterfaces", {}),
                ("public_ip", "Network/publicIPAddresses", {}),
                ("nat_gateway", "Network/natGateways", {}),
                ("private_dns_zone", "Network/privateDnsZones", {}),
                ("dns_zone", "Network/dnsZones", {}),
                ("lb", "Network/loadBalancers", {}),
                ("lb_backend_address_pool", "Network/loadBalancers/x/backendAddressPools", {}),
                ("lb_probe", "Network/loadBalancers/x/probes", {}),
                ("application_gateway", "Network/applicationGateways", {}),
                ("key_vault", "KeyVault/vaults", {}),
                ("storage_account", "Storage/storageAccounts", {"primary_blob_endpoint": "https://x.blob.core.windows.net/", "primary_blob_host": "x.blob.core.windows.net"}),
                ("storage_container", "Storage/storageAccounts/x/blobServices/default/containers", {}),
                ("cosmosdb_account", "DocumentDB/databaseAccounts", {}),
                ("servicebus_namespace", "ServiceBus/namespaces", {}),
                ("servicebus_topic", "ServiceBus/namespaces/x/topics", {}),
                ("servicebus_queue", "ServiceBus/namespaces/x/queues", {}),
                ("servicebus_subscription", "ServiceBus/namespaces/x/topics/x/subscriptions", {}),
                ("container_registry", "ContainerRegistry/registries", {}),
                ("postgresql_flexible_server", "DBforPostgreSQL/flexibleServers", {}),
                ("mysql_flexible_server", "DBforMySQL/flexibleServers", {}),
                ("mssql_server", "Sql/servers", {}),
                ("managed_redis", "Cache/redisEnterprise", {}),
                ("log_analytics_workspace", "OperationalInsights/workspaces", {}),
                ("service_plan", "Web/serverFarms", {}),
                ("cdn_frontdoor_profile", "Cdn/profiles", {}),
                ("cdn_frontdoor_endpoint", "Cdn/profiles/x/afdEndpoints", {}),
                ("cdn_frontdoor_origin_group", "Cdn/profiles/x/originGroups", {}),
                ("cdn_frontdoor_origin", "Cdn/profiles/x/originGroups/x/origins", {}),
                ("cdn_frontdoor_route", "Cdn/profiles/x/afdEndpoints/x/routes", {}),
                ("cdn_frontdoor_custom_domain", "Cdn/profiles/x/customDomains", {}),
                ("user_assigned_identity", "ManagedIdentity/userAssignedIdentities", {"principal_id": UUID}),
                ("container_app_environment", "App/managedEnvironments", {}),
                ("container_app", "App/containerApps", {"identity": {"principal_id": UUID}, "ingress": {"fqdn": "x.azurecontainerapps.io"}}),
                ("function_app_flex_consumption", "Web/sites", {"identity": {"principal_id": UUID}}),
                ("linux_virtual_machine", "Compute/virtualMachines", {"identity": {"principal_id": UUID}, "private_ip_address": "10.0.0.4"}),
                ("linux_virtual_machine_scale_set", "Compute/virtualMachineScaleSets", {"identity": {"principal_id": UUID}}),
                ("kubernetes_cluster", "ContainerService/managedClusters", {"identity": {"principal_id": UUID}}),
            ]
        },
    },
}


def resource_types(result):
    return {kind for name, text in result.files().items() if name.endswith(".tf") for kind in re.findall(r'^resource "(\w+)"', text, re.M)}


def cases():
    """Every golden output, and the coverage diagrams with very long labels."""
    for folder in sorted(p for p in GOLDEN.iterdir() if p.is_dir() and p.name.startswith(CLOUD)):
        yield folder.name, {str(p.relative_to(folder)): p.read_text(encoding="utf-8") for p in folder.rglob("*") if p.is_file()}
    for cloud in [CLOUD] if CLOUD else ["aws", "gcp", "azure"]:
        diagram = parse(str(HERE / "fixtures" / f"{cloud}-coverage.json"))
        short = drawform.convert(diagram)
        kinds = {c.id: c for c in short.architecture.components}
        for shape in diagram.shapes:
            if shape.text.strip() and "region" not in (shape.shape_class or "").lower():
                # Say what each shape is, because a paragraph is not a service name and would be skipped.
                if (known := kinds.get(shape.id)) is not None and known.kind != "passthrough":
                    shape.data.update({k: v for k, v in (("service", known.kind), ("variant", known.variant), ("cloud", known.cloud)) if v})
                # The accents matter: the providers count bytes, and these letters have two or three.
                name, *rest = shape.text.split("\n")
                shape.text = "\n".join([name + " for the whole of the customer platform and all of its partners" + " – für alle Geschäftskunden" * 90, *rest])
        long = drawform.convert(diagram)
        assert resource_types(long) == resource_types(short), resource_types(long) ^ resource_types(short)
        yield f"{cloud}-long-names", long.files()


def answer(name):
    """A value for a variable that has no default."""
    for part, value in (("certificate_arn", f"arn:aws:acm:us-east-1:{ACCOUNT}:certificate/x"), ("package", "package.zip"), ("handler", "main.handler"),
                        ("ssh_public_key", SSH_KEY), ("email", "owner@example.com"), ("domain", "example.com"), ("object_id", UUID), ("password", "Correct-Horse-9-Battery")):
        if part in name:
            return value
    return "drawform-test"


def mock_test(files):
    """A test file that applies the module twice, with the drawn prefix and with the longest one."""
    text = "\n".join(files.values())
    providers = re.findall(r'source +=\s*"hashicorp/([\w-]+)"', files["versions.tf"])
    out = []
    for provider in providers:
        if provider in ("archive", "random"):
            continue
        out.append(f'mock_provider "{provider}" {{')
        for key, values in MOCKS.get({"google": "gcp", "google-beta": "gcp", "azurerm": "azure"}.get(provider, provider), {}).items():
            what, kind = key.split()
            if f'{what} "{kind}"' in text:
                out.append(f'  mock_{what} "{kind}" {{\n    defaults = {{')
                out += [f"      {k} = {json.dumps(v)}" for k, v in values.items()]
                out.append("    }\n  }")
        out.append("}")
    needed = [m[0] for m in re.findall(r'^variable "(\w+)" \{\n(.*?)^\}', files.get("variables.tf", ""), re.M | re.S) if not re.search(r"^  default ", m[1], re.M)]
    given = "".join(f'  {name} = "{answer(name)}"\n' for name in needed)
    out.append(f"variables {{\n{given}}}")
    out.append('run "as_drawn" {\n  command = apply\n}')
    out.append(f'run "longest_prefix" {{\n  command = apply\n  variables {{\n    name_prefix = "{LONGEST_PREFIX}"\n  }}\n}}')
    return "\n".join(out) + "\n"


def terraform(work, *args):
    r = subprocess.run([TERRAFORM, *args, "-no-color"], cwd=work, capture_output=True, text=True)
    return "" if r.returncode == 0 else f"terraform {args[0]}\n{r.stdout}{r.stderr}"


def write(folder, files):
    for name, text in files.items():
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_text(text, encoding="utf-8")


def check(files, ready):
    """Validate one module and apply it against mocked APIs. Returns what went wrong, or nothing."""
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        write(work, {**files, "mock.tftest.hcl": mock_test(files), "package.zip": "not a real package"})
        (work / ".terraform").symlink_to(ready / ".terraform")
        shutil.copy(ready / ".terraform.lock.hcl", work)
        if problem := terraform(work, "validate"):
            return problem
        # Azure fills in this block by itself, which a mocked provider cannot do.
        write(work, {name: text.replace(".kubelet_identity[0].object_id", ".identity[0].principal_id") for name, text in files.items() if ".kubelet_identity" in text})
        return terraform(work, "test")


@unittest.skipUnless(TERRAFORM, "set DRAWFORM_TERRAFORM to run Terraform checks")
class TerraformTests(unittest.TestCase):
    def test_fmt(self):
        for case in sorted(p for p in GOLDEN.iterdir() if p.is_dir()):
            with self.subTest(case=case.name):
                r = subprocess.run([TERRAFORM, "fmt", "-check", "-recursive", "-diff", str(case)], capture_output=True, text=True)
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_any_text_comes_back_from_terraform_unchanged(self):
        pick = random.Random(7).choice
        pieces = ["$", "${", "$${", "$$${", "%", "%{", "%%{", "}", "\\", '"', "\n", "\t", "\r", "é", "🚀", "\u2028", "<<EOT", "#", "//", "/*", "a", "~}"]
        texts = ["".join(pick(pieces) for _ in range(1 + i % 7)) for i in range(1500)]
        block = hcl.Block("locals").set("list", texts).set("map", {f"{i}{t}": t for i, t in enumerate(texts[:300])})
        outputs = [hcl.Block("output", [n]).set("value", hcl.Expr(f"local.{n}")) for n in ("list", "map")]
        with tempfile.TemporaryDirectory() as tmp:
            write(Path(tmp), {"main.tf": hcl.render([block, *outputs])})
            self.assertEqual(terraform(tmp, "apply", "-auto-approve"), "")
            shown = json.loads(subprocess.run([TERRAFORM, "output", "-json"], cwd=tmp, capture_output=True, text=True).stdout)
        self.assertEqual(shown["list"]["value"], texts)
        self.assertEqual(shown["map"]["value"], {f"{i}{t}": t for i, t in enumerate(texts[:300])})

    @unittest.skipUnless(os.environ.get("DRAWFORM_VALIDATE"), "set DRAWFORM_VALIDATE=1 to download providers and validate")
    def test_validate_and_mocked_apply(self):
        with tempfile.TemporaryDirectory() as tmp:
            chosen, ready = list(cases()), {}
            for cloud in sorted({name.split("-")[0] for name, _ in chosen}):
                # Providers are large, so each cloud downloads them once and every case shares them.
                ready[cloud] = Path(tmp) / cloud
                wanted = "".join(sorted({p for name, files in chosen if name.startswith(cloud) for p in re.findall(r'^    [\w"-]+ = \{.*?\}\n', files["versions.tf"], re.M | re.S)}))
                write(ready[cloud], {"versions.tf": f"terraform {{\n  required_providers {{\n{wanted}  }}\n}}\n"})
                self.assertEqual(terraform(ready[cloud], "init", "-backend=false", "-input=false"), "")
            with ThreadPoolExecutor(4) as pool:
                for (name, _), problem in zip(chosen, pool.map(lambda case: check(case[1], ready[case[0].split("-")[0]]), chosen)):
                    with self.subTest(case=name):
                        self.assertFalse(problem, problem)


if __name__ == "__main__":
    unittest.main()
