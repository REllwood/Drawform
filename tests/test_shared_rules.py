"""Rules every cloud follows: address ranges, name lengths, options and overrides."""

import ipaddress
import re
import unittest

import drawform
from drawform import Options, cidr
from drawform.model import Diagram, Line, Page, Shape
from drawform.naming import clip, prefix_problem, shorten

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


class ChoiceTests(unittest.TestCase):
    """Where several shapes would do, the report says which one was taken."""

    def message(self, result, code):
        found = [f.message for f in result.report.findings if f.code == code]
        self.assertEqual(len(found), 1, (code, found))
        return found[0]

    def two_subnets(self, cloud, *extra, **zones):
        return [shape("n", "vpc", "Net", cloud), shape("a", "subnet", "Private A", cloud, ["n"]), shape("b", "subnet", "Private B", cloud, ["n"]), *extra]

    def test_a_server_outside_the_subnets(self):
        for cloud in CLOUDS:
            with self.subTest(cloud=cloud):
                r = convert(self.two_subnets(cloud, shape("v", "vm", "Web", cloud, ["n"])))
                self.assertIn('"Private A"', self.message(r, "placed-in-subnet"))
                r = convert(self.two_subnets(cloud, shape("v", "vm", "Web", cloud, ["n", "a"])))
                self.assertNotIn("placed-in-subnet", codes(r))

    def test_a_cluster_outside_the_subnets(self):
        tiers = [shape(f"{t}{z}", "subnet", f"{t} {z}", inside=["n"], zone=z) for t in ("App", "Data") for z in "ab"]
        r = convert([shape("n", "vpc", "Net"), *tiers, shape("k", "kubernetes", "Cluster", inside=["n"])])
        self.assertRegex(self.message(r, "placed-in-subnet"), '"Cluster".*"App a" and "App b"')
        r = convert([shape("n", "vpc", "Net"), *tiers, shape("k", "kubernetes", "Cluster", inside=["n", "Dataa"])])
        self.assertNotIn("placed-in-subnet", codes(r))
        self.assertRegex(terraform(r), r"subnet_ids += \[aws_subnet.data_a.id, aws_subnet.data_b.id\]")

    def test_a_zone_box_inside_a_zone_box(self):
        outer, inner = shape("o", "availability_zone", "Zone", "azure", zone="b"), shape("i", "availability_zone", "Rack", "azure", ["o"])
        server = shape("v", "vm", "Server", "azure", ["i", "o"])
        for order in ([outer, inner, server], [server, inner, outer]):
            self.assertRegex(terraform(convert(order)), r'zone +?= "2"', [s.id for s in order])

    def test_things_shared_by_two_resource_groups(self):
        for service, shared in (("database.cache", "azurerm_private_dns_zone"), ("container_service", "azurerm_container_app_environment")):
            for groups, said in ((("one", "two", "two"), 1), (("one", "one", "one"), 0)):
                with self.subTest(service=service, groups=groups):
                    r = convert([shape("one", "resource_group", "One", "azure"), shape("two", "resource_group", "Two", "azure"), shape("n", "vpc", "Net", "azure", ["one"]),
                                 *(shape(f"c{i}", service, f"Part {i}", "azure", [g, "n"]) for i, g in enumerate(groups))])
                    self.assertEqual(terraform(r).count(f'resource "{shared}"'), 1)
                    self.assertEqual(sum(f.code == "shared-resource-group" and '"Part 0"' in f.message for f in r.report.findings), said)

    def test_a_load_balancer_that_uses_two_zones_of_three(self):
        r = convert([shape("n", "vpc", "Net"), *(shape(z, "subnet", f"Public {z}", inside=["n"], zone=z) for z in "abc"), shape("lb", "load_balancer", "Front", inside=["n"], public="true")])
        self.assertRegex(self.message(r, "placed-in-subnet"), '"Front".*"Public a" and "Public b"')

    def test_a_shape_inside_two_boxes_of_one_kind(self):
        for cloud in CLOUDS:
            for kind in ("subnet", "security_group", "autoscaling"):
                with self.subTest(cloud=cloud, kind=kind):
                    boxes = [shape("n", "vpc", "Net", cloud), shape("a", kind, "First", cloud, ["n"]), shape("b", kind, "Second", cloud, ["n"])]
                    text = self.message(convert([*boxes, shape("v", "vm", "Web", cloud, ["n", "a", "b"])]), "overlapping-boxes")
                    self.assertRegex(text, r'"Web".*"First".*"Second"')

    def test_boxes_inside_each_other_are_not_a_choice(self):
        for cloud in CLOUDS:
            r = convert([shape("n", "vpc", "Net", cloud), shape("a", "security_group", "Outer", cloud, ["n"]), shape("b", "security_group", "Inner", cloud, ["n", "a"]), shape("v", "vm", "Web", cloud, ["b"])])
            self.assertNotIn("overlapping-boxes", codes(r))

    def test_two_boxes_that_contain_each_other(self):
        for cloud in CLOUDS:
            boxes = [shape("n", "vpc", "Net", cloud), shape("a", "subnet", "First", cloud, ["n", "b"]), shape("b", "subnet", "Second", cloud, ["n", "a"])]
            self.assertIn("overlapping-boxes", codes(convert([*boxes, shape("v", "vm", "Web", cloud, ["a"])])))

    def test_a_service_runs_the_image_the_report_names(self):
        r = convert([shape("s", "container_service", "Api"), shape("a", "container_registry", "Repo one"), shape("b", "container_registry", "Repo two")], [line("s", "a"), line("s", "b")])
        self.assertIn('"Repo one"', self.message(r, "push-image"))
        self.assertIn('= "${aws_ecr_repository.repo_one.repository_url}:latest"', terraform(r))
        self.assertEqual([d.status for d in r.report.relations], ["applied", "unsupported"])

    def test_subnets_that_name_no_availability_zone(self):
        def subnets(**data):
            return convert([shape("n", "vpc", "Net"), shape("a", "subnet", "Private app", inside=["n"], **data), shape("b", "subnet", "Private data b", inside=["n"])])
        text = self.message(subnets(), "chosen-zone")
        self.assertIn('"Private app"', text)
        self.assertNotIn("data b", text)
        self.assertNotIn("chosen-zone", codes(subnets(zone="a")))

    def test_a_second_internet_gateway(self):
        r = convert([shape("n", "vpc", "Net"), shape("s", "subnet", "Public", inside=["n"]), shape("g", "internet_gateway", "Gate 1", inside=["n"]), shape("h", "internet_gateway", "Gate 2", inside=["n"])])
        self.assertRegex(self.message(r, "igw-merged"), '"Gate 2".*"Gate 1"')

    def test_nat_gateways_that_share_a_zone_or_leave_one_out(self):
        def nat(*zones):
            subnets = [shape(f"{k}{z}", "subnet", f"{k} {z.upper()}", inside=["n"], zone=z) for k in ("Public", "Private") for z in "ab"]
            return convert([shape("n", "vpc", "Net"), *subnets, *(shape(f"g{i}", "nat_gateway", f"NAT {i}", inside=["n", f"Public{z}"]) for i, z in enumerate(zones))])
        self.assertRegex(self.message(nat("a", "a"), "unused-nat"), '"NAT 1".*"NAT 0"')
        self.assertFalse({"unused-nat"} & codes(nat("a", "b")))
        self.assertFalse({"unused-nat"} & codes(nat("a")))

    def test_the_bare_domain_goes_to_one_target(self):
        for cloud in CLOUDS:
            with self.subTest(cloud=cloud):
                shapes = [shape("n", "vpc", "Net", cloud), shape("z", "dns", "shop.example.com", cloud), *(shape(x, "load_balancer", f"Front {x}", cloud, ["n"], public="true") for x in "ab"),
                          *(shape(f"v{x}", "vm", f"Web {x}", cloud, ["n"]) for x in "ab")]
                routes = [line("a", "va"), line("b", "vb")]
                self.assertRegex(self.message(convert(shapes, [*routes, line("z", "a"), line("z", "b")]), "chosen-domain"), '"Front b".*front-b.*"Front a"')
                self.assertNotIn("chosen-domain", codes(convert(shapes, [*routes, line("z", "a"), line("z", "b", "www.shop.example.com")])))

    def test_a_second_key_is_refused(self):
        for cloud in ("aws", "gcp"):
            for kind in ("bucket", "topic"):
                with self.subTest(cloud=cloud, kind=kind):
                    r = convert([shape("x", kind, "Files", cloud), shape("k", "kms", "Key one", cloud), shape("m", "kms", "Key two", cloud)], [line("x", "k"), line("x", "m")])
                    self.assertEqual([d.status for d in r.report.relations], ["applied", "unsupported"])
                    uses = re.findall(r"^ +\w*(?:kms_key_name|kms_master_key_id) += (\S+)", terraform(r), re.M)
                    self.assertEqual(len(uses), 1, uses)
                    self.assertIn("key_one", uses[0])


class ServerGroupTests(unittest.TestCase):
    """Servers drawn inside a group come from one template."""

    SIZE = {"aws": "m5.large", "gcp": "n2-standard-2", "azure": "Standard_D2s_v5"}

    def group(self, cloud, *servers, lines=(), **options):
        return convert([shape("n", "vpc", "Net", cloud), shape("g", "autoscaling", "Fleet", cloud, ["n"], **options), shape("lb", "load_balancer", "Front", cloud, ["n"]),
                        *(shape(f"v{i}", "vm", f"Web {i}", cloud, ["n", "g"], **data) for i, data in enumerate(servers))], [line("lb", "g"), *lines])

    def test_the_group_takes_the_options_of_its_servers(self):
        for cloud in CLOUDS:
            with self.subTest(cloud=cloud):
                r = self.group(cloud, {"port": 8080, "size": self.SIZE[cloud], "storage_gb": 77}, {"port": 8080})
                tf = terraform(r)
                self.assertRegex(tf, r"port\w* += (?:\[)?\"?8080")
                self.assertIn(self.SIZE[cloud], tf)
                self.assertRegex(tf, r"(?:disk|volume)_size\w* += 77\n")
                self.assertFalse({"shared-template", "ignored-option"} & codes(r))

    def test_servers_that_differ_are_reported(self):
        for cloud in CLOUDS:
            with self.subTest(cloud=cloud):
                r = self.group(cloud, {"port": 8080}, {"port": 9090}, port=7070)
                found = [f.message for f in r.report.findings if f.code == "shared-template"]
                self.assertEqual(len(found), 2, found)
                self.assertRegex(found[0], '"Web 1".*9090.*"Fleet".*8080.*"Web 0"')
                self.assertRegex(found[1], '"Fleet".*7070.*8080.*"Web 0"')
                self.assertNotIn("9090", terraform(r))

    def test_servers_drawn_in_different_subnets(self):
        for cloud in CLOUDS:
            with self.subTest(cloud=cloud):
                r = convert([shape("n", "vpc", "Net", cloud), *(shape(x, "subnet", f"Private {x.upper()}", cloud, ["n"]) for x in "ab"), shape("g", "autoscaling", "Fleet", cloud, ["n"]),
                             *(shape(f"v{x}", "vm", f"Web {x}", cloud, ["n", "g", x]) for x in "ab")])
                if cloud == "aws":
                    self.assertRegex(terraform(r), r"vpc_zone_identifier += \[aws_subnet.private_a.id, aws_subnet.private_b.id\]")
                self.assertEqual("shared-template" in codes(r), cloud != "aws")

    def test_options_a_template_cannot_hold_are_reported(self):
        for cloud in CLOUDS:
            with self.subTest(cloud=cloud):
                r = self.group(cloud, {"public": "true", "tf__user_data": "x"})
                self.assertRegex(" ".join(f.message for f in r.report.findings if f.code == "ignored-option"), '"Web 0": public, tf.user_data .*"Fleet"')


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
    def test_descriptions_are_cut_by_bytes(self):
        self.assertEqual(clip("é" * 10, 5), "éé")
        self.assertEqual(clip("short", 5), "short")
        tf = terraform(convert([shape("f", "function", "数" * 90, "gcp")]))
        self.assertLessEqual(max(len(x.encode()) for x in re.findall(r'display_name += "([^"]*)"', tf)), 100)

    def test_shortened_names_stay_different(self):
        a, b = shorten("customer-orders-service-api", 20), shorten("customer-orders-service-worker", 20)
        self.assertNotEqual(a, b)
        self.assertLessEqual(max(len(a), len(b)), 20)

    def test_added_subnets_of_networks_with_long_equal_names(self):
        shapes = [s for i in range(3) for s in (shape(f"n{i}", "vpc", "N" * 60, "gcp"), shape(f"v{i}", "vm", "Web", "gcp", [f"n{i}"]))]
        found = re.findall(r'google_compute_subnetwork" "\w+" \{\n +name += (".*")', terraform(convert(shapes)))
        self.assertEqual((len(found), len(set(found))), (3, 3), found)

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
