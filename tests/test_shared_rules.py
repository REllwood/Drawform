"""Rules every cloud follows: address ranges, name lengths, options and overrides."""

import ipaddress
import re
import unittest

import drawform
from drawform import Options, cidr
from drawform.model import Diagram, Line, Page, Shape
from drawform.naming import prefix_problem, shorten

CLOUDS = ("aws", "gcp", "azure")
LONG = "A very long label for a shape that somebody really did type into the box"


def shape(sid, service, text="", cloud="aws", inside=(), **data):
    data = {"service": service, "cloud": cloud, **data}
    return Shape(id=sid, page_id="p", text=text, data={k.replace("__", "."): str(v) for k, v in data.items()}, container_ids=list(inside))


def line(a, b, text=""):
    return Line(id=f"{a}>{b}{text}", page_id="p", source_id=a, target_id=b, target_arrow=True, text=text)


def convert(shapes, lines=(), title="T", **options):
    for i, item in enumerate([*shapes, *lines]):
        item.order = i
    d = Diagram(title=title, source_format="lucid-csv", pages=[Page("p", "One", 0)], shapes=list(shapes), lines=list(lines))
    return drawform.convert(d, Options(**options))


def terraform(result):
    return "\n".join(text for name, text in result.files().items() if name.endswith(".tf"))


def codes(result):
    return {f.code for f in result.report.findings}


class AddressTests(unittest.TestCase):
    def ranges(self, cloud, vpc_cidr, subnets, **more):
        shapes = [shape("v", "vpc", "Net", cloud, **({"cidr": vpc_cidr} if vpc_cidr else {}))]
        shapes += [shape(f"s{i}", "subnet", f"Subnet {'abcdef'[i % 6]}{i}", cloud, ["v"], **({"cidr": c} if c else {})) for i, c in enumerate(subnets)]
        r = convert(shapes, **more)
        text = r.files()["network.tf"]
        nets = [ipaddress.ip_network(m) for m in re.findall(r'(?:cidr_block|ip_cidr_range|address_prefixes) += \[?"([\d./]+)"', text)]
        return r, nets

    def assertUsable(self, cloud, nets):
        if cloud == "aws":
            vpc, subs = nets[0], nets[1:]
            for s in subs:
                self.assertTrue(s.subnet_of(vpc), f"{s} is outside {vpc}")
        else:
            subs = nets
        for i, a in enumerate(subs):
            for b in subs[:i]:
                self.assertFalse(a.overlaps(b), f"{a} overlaps {b}")

    def test_small_networks_still_fit_every_subnet(self):
        for cloud in CLOUDS:
            for vpc, count in (("10.0.0.0/24", 5), ("10.0.0.0/22", 6), ("10.0.0.0/16", 20), (None, 12)):
                with self.subTest(cloud=cloud, vpc=vpc, count=count):
                    _, nets = self.ranges(cloud, vpc, [None] * count)
                    self.assertUsable(cloud, nets)
                    self.assertGreaterEqual(len(nets), count)

    def test_a_network_takes_the_range_its_subnets_state(self):
        r, nets = self.ranges("aws", None, ["192.168.1.0/24", "192.168.2.0/24", None])
        self.assertUsable("aws", nets)
        self.assertEqual(str(nets[0]), "192.168.0.0/16")
        self.assertNotIn("bad-cidr", codes(r))

    def test_ranges_that_cannot_work_are_replaced_and_reported(self):
        cases = [("10.0.0.0/16", ["192.168.1.0/24"]), ("10.0.0.0/16", ["10.0.1.0/24", "10.0.1.0/24"]), ("fd00::/56", [None]),
                 ("10.0.0.0/33", [None]), ("10.0.0.0/8", [None]), ("10.0.0.0/16", ["10.0.0.0/30"])]
        for vpc, subs in cases:
            with self.subTest(vpc=vpc, subs=subs):
                r, nets = self.ranges("aws", vpc, subs)
                self.assertUsable("aws", nets)
                self.assertIn("bad-cidr", codes(r))

    def test_chosen_ranges_are_pointed_out(self):
        r, _ = self.ranges("aws", "10.0.0.0/16", ["10.0.9.0/24", None, None])
        [note] = [f.message for f in r.report.findings if f.code == "chosen-cidr"]
        self.assertIn("Subnet b1", note)
        self.assertNotIn("Subnet a0", note)
        self.assertNotIn('"Net"', note)
        self.assertIn('"Net"', "".join(f.message for f in self.ranges("azure", None, [None])[0].report.findings if f.code == "chosen-cidr"))
        self.assertNotIn("chosen-cidr", codes(self.ranges("aws", "10.0.0.0/16", ["10.0.9.0/24"])[0]))

    def test_a_subnet_added_last_leaves_the_others_alone(self):
        for cloud in CLOUDS:
            with self.subTest(cloud=cloud):
                before = self.ranges(cloud, "10.0.0.0/16", [None] * 4)[1]
                self.assertEqual(self.ranges(cloud, "10.0.0.0/16", [None] * 5)[1][: len(before)], before)

    def test_a_network_with_no_room_is_explained(self):
        with self.assertRaises(drawform.ConversionError) as caught:
            self.ranges("aws", "10.0.0.0/28", [None] * 5)
        self.assertIn("10.0.0.0/28", str(caught.exception))

    def test_a_huge_network_leaves_room_for_another(self):
        for cloud in ("gcp", "azure"):
            with self.subTest(cloud=cloud):
                convert([shape("a", "vpc", "Big", cloud, cidr="10.0.0.0/8"), shape("b", "vpc", "Other", cloud), shape("s", "subnet", "Private", cloud, ["b"])])

    def test_allocator_falls_back_to_smaller_ranges(self):
        pool = cidr.Allocator(ipaddress.ip_network("10.0.0.0/24"), 25)
        pool.reserve(ipaddress.ip_network("10.0.0.0/26"))
        pool.reserve(ipaddress.ip_network("10.0.0.192/26"))
        self.assertEqual(str(pool.next()), "10.0.0.64/26")


class StableNameTests(unittest.TestCase):
    def test_a_named_shape_can_be_relabelled_without_replacing_anything(self):
        kinds = ["bucket", "queue", "topic", "secret", "kms", "nosql", "function", "vm", "autoscaling", "container_service", "kubernetes", "database.sql", "cache", "container_registry", "subnet"]
        for cloud in CLOUDS:
            for kind in kinds:
                with self.subTest(cloud=cloud, kind=kind):
                    first, second = (
                        re.sub(r'^ +(?:description|display_name) += .*\n', "", terraform(convert([shape("n", "vpc", "Net", cloud), shape("x", kind, label, cloud, ["n"], name="orders_main")])), flags=re.M)
                        for label in ("First label", "Second one"))
                    self.assertIn("orders", first)
                    self.assertEqual(first, second)


class AccessTests(unittest.TestCase):
    READ = {"aws": "secretsmanager:GetSecretValue", "gcp": "roles/secretmanager.secretAccessor", "azure": "Key Vault Secrets"}
    WRITE = {"aws": "secretsmanager:PutSecretValue", "gcp": "roles/secretmanager.secretVersionAdder", "azure": "Key Vault Secrets Officer"}

    def test_a_secret_gives_exactly_the_access_that_is_drawn(self):
        cases = {("",): (True, False), ("reads",): (True, False), ("writes",): (False, True), ("reads and writes",): (True, True), ("reads", "writes"): (True, True)}
        for cloud in CLOUDS:
            for words, (reads, writes) in cases.items():
                with self.subTest(cloud=cloud, words=words):
                    tf = terraform(convert([shape("f", "function", "Worker", cloud), shape("s", "secret", "Token", cloud)], [line("f", "s", w) for w in words]))
                    self.assertEqual(self.WRITE[cloud] in tf, writes)
                    if cloud != "azure":  # One Azure role covers both.
                        self.assertEqual(self.READ[cloud] in tf, reads)


class NameTests(unittest.TestCase):
    def test_shortened_names_stay_different(self):
        a, b = shorten("customer-orders-service-api", 20), shorten("customer-orders-service-worker", 20)
        self.assertNotEqual(a, b)
        self.assertLessEqual(max(len(a), len(b)), 20)

    def test_prefix_rules(self):
        for good in ("app", "shop-orders", "a1", "customer-platform-pro"):
            self.assertIsNone(prefix_problem(good), good)
        for bad in ("", "a", "Shop", "app-", "a--b", "1app", "x" * 22, "internal", "internal-tools", "sg-x", "google-shop", "my-google-app", "shop\n"):
            self.assertIsNotNone(prefix_problem(bad), bad)

    def test_any_title_gives_a_valid_prefix(self):
        for title in ("", "Internal tools", "Google Cloud shop", "SG migration", "3 tier", "---", "日本語", "A", LONG, "Customer platform produ- x", "Googley", "internal"):
            with self.subTest(title=title):
                variables = convert([shape("q", "queue", "Jobs")], title=title).files()["variables.tf"]
                prefix = re.search(r'variable "name_prefix" \{.*?default += "([^"]*)"', variables, re.S).group(1)
                self.assertIsNone(prefix_problem(prefix), prefix)


class OptionTests(unittest.TestCase):
    def test_units_are_understood(self):
        for value in ("512", "512MB", "512 Mi", "0.5GB", "0.5 gb"):
            with self.subTest(value=value):
                self.assertRegex(terraform(convert([shape("f", "function", "Api", memory=value)])), r"memory_size +=\s*512\n")
        for value in ("100", "100GB", "100 GiB", "0.1TB"):
            with self.subTest(value=value):
                self.assertRegex(terraform(convert([shape("d", "database.sql", "Db", storage=value)])), r"allocated_storage +=\s*10[0-3]\n")

    def test_values_that_make_no_sense_are_reported_and_not_used(self):
        for kind, key, value in [("vm", "port", "70000"), ("vm", "port", "http"), ("function", "memory", "lots"), ("database.sql", "storage", "big"),
                                 ("queue", "fifo", "maybe"), ("autoscaling", "min", "-7"), ("kubernetes", "version", "latest"), ("dns", "domain", "not a domain!")]:
            with self.subTest(key=key, value=value):
                r = convert([shape("x", kind, "Thing", **{key: value})])
                self.assertIn("bad-shape-data", codes(r))
                self.assertNotIn(f'"{value}"', terraform(r))

    def test_an_option_with_no_effect_is_reported(self):
        r = convert([shape("b", "bucket", "Files", fifo="true")])
        self.assertIn("ignored-option", codes(r))
        self.assertNotIn("ignored-option", codes(convert([shape("q", "queue", "Jobs", fifo="true")])))

    def test_scaling_limits_are_consistent(self):
        def number(text, key):
            return int(re.search(rf"\b{key} += (\d+)", text).group(1))
        for cloud, kind, low, high in [("aws", "autoscaling", "min_size", "max_size"), ("aws", "kubernetes", "min_size", "max_size"), ("gcp", "autoscaling", "min_replicas", "max_replicas"),
                                       ("gcp", "container_service", "min_instance_count", "max_instance_count"), ("azure", "container_service", "min_replicas", "max_replicas")]:
            for options in ({"count": 5}, {"min": 3}, {"max": 1}, {"min": 20}, {"min": 4, "max": 2}):
                with self.subTest(cloud=cloud, kind=kind, options=options):
                    text = convert([shape("x", kind, "Web", cloud, **options)]).files()["compute.tf"]
                    self.assertLessEqual(number(text, low), number(text, high))
                    for key in ("desired_capacity", "desired_size"):
                        if key in text:
                            self.assertLessEqual(number(text, low), number(text, key))
                            self.assertLessEqual(number(text, key), number(text, high))


class OverrideTests(unittest.TestCase):
    MAIN = [
        ("aws", "function", "aws_lambda_function"), ("aws", "vm", "aws_instance"), ("aws", "database.sql", "aws_db_instance"), ("aws", "cache", "aws_elasticache_replication_group"),
        ("aws", "load_balancer", "aws_lb"), ("aws", "container_service", "aws_ecs_service"), ("aws", "kubernetes", "aws_eks_cluster"), ("aws", "nat_gateway", "aws_nat_gateway"),
        ("aws", "autoscaling", "aws_autoscaling_group"), ("aws", "kms", "aws_kms_key"), ("aws", "bucket", "aws_s3_bucket"),
        ("gcp", "function", "google_cloudfunctions2_function"), ("gcp", "vm", "google_compute_instance"), ("gcp", "database.sql", "google_sql_database_instance"),
        ("gcp", "container_service", "google_cloud_run_v2_service"), ("gcp", "kubernetes", "google_container_cluster"), ("gcp", "kms", "google_kms_crypto_key"),
        ("gcp", "autoscaling", "google_compute_region_instance_group_manager"), ("gcp", "nat_gateway", "google_compute_router_nat"),
        ("azure", "vm", "azurerm_linux_virtual_machine"), ("azure", "kubernetes", "azurerm_kubernetes_cluster"), ("azure", "container_service", "azurerm_container_app"),
        ("azure", "nat_gateway", "azurerm_nat_gateway"), ("azure", "bucket", "azurerm_storage_account"),
    ]

    def test_overrides_reach_the_main_resource(self):
        for cloud, kind, rtype in self.MAIN:
            with self.subTest(cloud=cloud, kind=kind):
                text = terraform(convert([shape("x", kind, "Thing", cloud, tf__marker="yes")]))
                holder = next(b for b in re.split(r"\n(?=resource )", text) if '"yes"' in b)
                self.assertTrue(holder.startswith(f'resource "{rtype}"'), holder.splitlines()[0])

    def test_an_override_with_an_invalid_name_is_reported(self):
        self.assertIn("bad-shape-data", codes(convert([shape("q", "queue", "Jobs", **{"tf.bad name!": "1"})])))


if __name__ == "__main__":
    unittest.main()
