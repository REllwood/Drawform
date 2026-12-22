"""What a drawn connector must do in the cloud, checked on the generated Terraform."""

import itertools
import re
import unittest

import drawform
from drawform import catalog

from test_shared_rules import CLOUDS, codes, convert, line, shape, terraform


def blocks(tf, kind):
    """The bodies of every resource of one type."""
    return re.findall(rf'^resource "{kind}" "[^"]+" \{{\n(.*?)^\}}', tf, re.M | re.S)


def names(tf, kind):
    return re.findall(rf'^resource "{kind}" "([^"]+)"', tf, re.M)


def network(cloud, *extra):
    """A network with two public and two private subnets."""
    zones = {"zone": "a"}, {"zone": "b"}
    out = [shape("net", "vpc", "Net", cloud, cidr="10.0.0.0/16")]
    for i, zone in enumerate(zones):
        out.append(shape(f"pub{i}", "subnet", f"Public {'AB'[i]}", cloud, ["net"], cidr=f"10.0.{i}.0/24", **zone))
        out.append(shape(f"priv{i}", "subnet", f"Private {'AB'[i]}", cloud, ["net"], cidr=f"10.0.1{i}.0/24", **zone))
    return [*out, *extra]


def status(result, line_id):
    return next(r for r in result.report.relations if r.line_id == line_id)


class LoadBalancerTests(unittest.TestCase):
    TARGETS = {"aws": "aws_lb_target_group", "gcp": "google_compute_backend_service"}

    def test_two_servers_share_one_pool(self):
        for cloud in CLOUDS:
            with self.subTest(cloud=cloud):
                tf = terraform(convert(network(cloud, shape("lb", "load_balancer", "Front", cloud, ["net", "pub0"], public="true"), *(shape(f"w{i}", "vm", f"Web {i}", cloud, ["net", f"priv{i}"]) for i in range(2))),
                                       [line("u", "lb"), line("lb", "w0"), line("lb", "w1")]))
                if cloud == "azure":
                    self.assertEqual(len(blocks(tf, "azurerm_lb_backend_address_pool")), 1)
                    self.assertEqual(len(blocks(tf, "azurerm_network_interface_backend_address_pool_association")), 2)
                else:
                    self.assertEqual(len(blocks(tf, self.TARGETS[cloud])), 1)
                    members = blocks(tf, "aws_lb_target_group_attachment" if cloud == "aws" else "google_compute_instance_group")
                    self.assertEqual(len(set(re.findall(r"_instance\.(web_\d)", "".join(members)))), 2)

    def test_paths_go_to_the_service_they_are_drawn_to(self):
        for cloud, variant in (("aws", "application"), ("gcp", "application"), ("azure", "application_gateway")):
            with self.subTest(cloud=cloud):
                r = convert(network(cloud, shape("lb", "load_balancer", "Front", cloud, ["net", "pub0"], public="true", variant=variant),
                                    shape("a", "container_service", "Api", cloud, ["net", "priv0"], port=8080), shape("w", "container_service", "Site", cloud, ["net", "priv0"], port=8081)),
                            [line("lb", "a", "/api/*"), line("lb", "w")])
                tf = terraform(r)
                self.assertRegex(tf, r'"/api/\*"')
                self.assertNotIn("ignored-path", codes(r))
                self.assertEqual([status(r, x).status for x in ("lb>a/api/*", "lb>w")], ["applied"] * 2)

    def test_a_network_load_balancer_reports_a_path_it_cannot_use(self):
        r = convert(network("aws", shape("lb", "load_balancer", "Front", "aws", ["net", "pub0"], variant="network"), shape("w", "vm", "Web", "aws", ["net", "priv0"])), [line("lb", "w", "/api/*")])
        self.assertIn("ignored-path", codes(r))

    def test_only_the_load_balancer_can_reach_the_servers(self):
        for cloud, world in (("aws", 'cidr_ipv4 += "0.0.0.0/0"'), ("gcp", '"0.0.0.0/0"')):
            with self.subTest(cloud=cloud):
                tf = terraform(convert(network(cloud, shape("lb", "load_balancer", "Front", cloud, ["net", "pub0"], public="true"), shape("w", "vm", "Web", cloud, ["net", "priv0"], port=8080)), [line("lb", "w")]))
                rules = blocks(tf, "aws_vpc_security_group_ingress_rule" if cloud == "aws" else "google_compute_firewall")
                backend = [b for b in rules if "8080" in b]
                self.assertTrue(backend)
                for rule in backend:
                    self.assertNotRegex(rule, world)

    def test_nothing_drawn_as_public_stays_internal(self):
        for cloud in ("aws", "azure"):
            with self.subTest(cloud=cloud):
                tf = terraform(convert(network(cloud, shape("lb", "load_balancer", "Inner", cloud, ["net", "priv0"]), shape("w", "vm", "Web", cloud, ["net", "priv0"])), [line("lb", "w")]))
                self.assertNotIn("azurerm_public_ip", tf)
                if cloud == "aws":
                    self.assertRegex(blocks(tf, "aws_lb")[0], r"internal += true")


class DatabaseTests(unittest.TestCase):
    PORT = {"postgres": 5432, "mysql": 3306}

    def test_databases_are_private_and_encrypted_in_transit(self):
        for engine in self.PORT:
            aws = terraform(convert(network("aws", shape("d", "database.sql", "Db", "aws", ["net", "priv0"], engine=engine))))
            self.assertRegex(aws, r"publicly_accessible += false")
            self.assertRegex(aws, r"storage_encrypted += true")
            gcp = terraform(convert(network("gcp", shape("d", "database.sql", "Db", "gcp", ["net", "priv0"], engine=engine))))
            self.assertRegex(gcp, r"ipv4_enabled += false")
            azure = terraform(convert(network("azure", shape("d", "database.sql", "Db", "azure", ["net", "priv0"], engine=engine))))
            self.assertIn("delegated_subnet_id", azure)

    def test_only_drawn_clients_reach_the_database(self):
        shapes = network("aws", shape("d", "database.sql", "Db", "aws", ["net", "priv0"]), shape("a", "vm", "Drawn", "aws", ["net", "priv0"]), shape("b", "vm", "Stranger", "aws", ["net", "priv0"]))
        rules = blocks(terraform(convert(shapes, [line("a", "d")])), "aws_vpc_security_group_ingress_rule")
        self.assertEqual(len([r for r in rules if "5432" in r]), 1)
        self.assertNotIn("stranger", "".join(rules))

    def test_a_client_in_another_network_is_refused_with_a_reason(self):
        for cloud in CLOUDS:
            with self.subTest(cloud=cloud):
                r = convert([*network(cloud, shape("d", "database.sql", "Db", cloud, ["net", "priv0"])), shape("n2", "vpc", "Other", cloud, cidr="10.9.0.0/16"), shape("s2", "subnet", "Private far", cloud, ["n2"], cidr="10.9.0.0/24"),
                             shape("w", "vm", "Far", cloud, ["n2", "s2"])], [line("w", "d")])
                self.assertNotEqual(status(r, "w>d").status, "applied")
                self.assertIn("unsupported-connection", codes(r))


class MessagingTests(unittest.TestCase):
    def test_a_fifo_queue_keeps_the_rules_of_fifo(self):
        tf = terraform(convert([shape("q", "queue", "Jobs", fifo="true"), shape("t", "topic", "News"), shape("f", "function", "Worker")], [line("q", "f")]))
        self.assertRegex(tf, r'name += "\$\{var\.name_prefix\}-jobs\.fifo"')
        self.assertRegex(tf, r"fifo_queue += true")

    def test_a_queue_waits_six_times_as_long_as_its_worker(self):
        tf = terraform(convert([shape("q", "queue", "Jobs"), shape("f", "function", "Worker")], [line("q", "f")]))
        timeout, hidden = (int(re.search(rf"^  {key} += (\d+)", tf, re.M).group(1)) for key in ("timeout", "visibility_timeout_seconds"))
        self.assertGreaterEqual(hidden, 6 * timeout)

    def test_a_second_trigger_on_one_bucket_is_refused_with_the_way_out(self):
        # S3 rejects two notifications for the same event.
        r = convert([shape("b", "bucket", "Files"), shape("f", "function", "One"), shape("g", "function", "Two")], [line("b", "f"), line("b", "g")])
        [body] = blocks(terraform(r), "aws_s3_bucket_notification")
        self.assertEqual(body.count("lambda_function {"), 1)
        self.assertEqual((status(r, "b>f").status, status(r, "b>g").status), ("applied", "unsupported"))
        self.assertIn("topic", next(f.message for f in r.report.findings if f.code == "unsupported-connection").lower())

    def test_topics_fan_out_to_every_queue(self):
        tf = terraform(convert([shape("t", "topic", "News"), shape("a", "queue", "First"), shape("b", "queue", "Second")], [line("t", "a"), line("t", "b")]))
        self.assertEqual(len(blocks(tf, "aws_sns_topic_subscription")), 2)
        self.assertEqual(len(blocks(tf, "aws_sqs_queue_policy")), 2)

    def test_an_arrow_out_of_a_queue_reads_and_an_arrow_in_sends(self):
        for cloud, sends, reads in (("aws", "sqs:SendMessage", "sqs:ReceiveMessage"), ("azure", "Azure Service Bus Data Sender", "Azure Service Bus Data Receiver")):
            shapes = [*network(cloud), shape("c", "container_service", "App", cloud, ["net", "priv0"]), shape("q", "queue", "Jobs", cloud)]
            with self.subTest(cloud=cloud):
                into, out = terraform(convert(shapes, [line("c", "q", "sends")])), terraform(convert(shapes, [line("q", "c")]))
                self.assertTrue(sends in into and reads not in into)
                self.assertTrue(reads in out and sends not in out)


class DnsAndEdgeTests(unittest.TestCase):
    def test_every_name_lands_in_its_own_zone(self):
        for cloud, kind in (("aws", "aws_route53_record"), ("gcp", "google_dns_record_set")):
            with self.subTest(cloud=cloud):
                r = convert(network(cloud, shape("z", "dns", "Zone", cloud, domain="example.org"), shape("w", "vm", "Web", cloud, ["net", "pub0"], public="true")), [line("z", "w", "app.example.org")])
                self.assertIn("app", blocks(terraform(r), kind)[0])
                wrong = convert(network(cloud, shape("z", "dns", "Zone", cloud, domain="example.org"), shape("w", "vm", "Web", cloud, ["net", "pub0"], public="true")), [line("z", "w", "app.other.net")])
                self.assertNotIn("other.net", terraform(wrong))
                self.assertTrue("unsupported-connection" in codes(wrong))

    def test_a_cdn_serves_a_private_bucket_through_its_own_identity(self):
        tf = terraform(convert([shape("c", "cdn", "Edge"), shape("b", "bucket", "Site")], [line("c", "b")]))
        self.assertIn("aws_cloudfront_origin_access_control", tf)
        self.assertRegex(blocks(tf, "aws_s3_bucket_public_access_block")[0], r"restrict_public_buckets += true")
        self.assertIn("AWS:SourceArn", tf)

    def test_an_api_gateway_may_call_only_its_own_functions(self):
        tf = terraform(convert([shape("g", "api_gateway", "Api"), shape("f", "function", "Orders"), shape("h", "function", "Other")], [line("g", "f", "/orders/{id}")]))
        self.assertEqual(len(blocks(tf, "aws_lambda_permission")), 1)
        self.assertIn("/orders/{id}", tf)


class PortTests(unittest.TestCase):
    def check(self, cloud, a, b, ports, **own):
        """Join two services by one connector per port, and require every port in the Terraform or in the report."""
        around = [shape("n", "vpc", "Net", cloud), shape("s", "subnet", "Sub", cloud, ["n"], public="true"), shape("t", "vm", "Target", cloud, ["n", "s"]), shape("o", "storage.object", "Files", cloud)]
        ends, behind = [], []
        for i, kind, data in [("b", b, own), *((source, a, {}) for source, _ in ports)]:
            if any(e.id == i for e in ends):
                continue
            ends.append(shape(i, kind, f"Shape {i}", cloud, ["n", "s"] if kind in ("compute.vm", "compute.autoscaling", "compute.container_service") else [], **data))
            if kind in ("edge.cdn", "edge.load_balancer"):
                behind.append(line(i, "o" if kind == "edge.cdn" else "t"))
        try:
            r = convert(around + ends, [line(source, "b", f":{port}") for source, port in ports] + behind)
        except drawform.ConversionError:
            return 0
        if any(d.status != "applied" for d in r.report.relations if ":" in d.line_id):
            return 0
        tf, said = terraform(r), " ".join(f.message for f in r.report.findings)
        with self.subTest(cloud=cloud, a=a, b=b, ports=ports, own=own):
            for _, port in ports:
                self.assertTrue(port in tf or port in said, f"{port} is lost. {said}")
                self.assertFalse(port in tf and f"names port {port}, which has no effect" in said, said)
        return 1

    def test_a_port_on_a_connector_is_used_or_mentioned(self):
        kinds = [k for k in catalog.KINDS if k not in ("network.vpc", "network.subnet")]
        self.assertGreater(sum(self.check(cloud, a, b, [("a", "4321")]) for cloud in CLOUDS for a in kinds for b in kinds), 300)

    def test_a_port_that_another_one_overrules_is_mentioned(self):
        kinds = [k for k in catalog.KINDS if k not in ("network.vpc", "network.subnet")]
        for cloud, a, b in itertools.product(CLOUDS, ("actor.user", "edge.cdn", "edge.load_balancer", "edge.api_gateway"), kinds):
            self.check(cloud, a, b, [("a", "4321")], port="5999")
            self.check(cloud, a, b, [("a", "4321"), ("z", "5999")])
            self.check(cloud, a, b, [("a", "5999"), ("a", "4321")])

    def test_users_on_both_web_ports_get_https_and_a_redirect(self):
        r = convert([shape("u", "user", "Users"), shape("lb", "load_balancer", "Front"), shape("n", "vpc", "Net"), shape("v", "vm", "Web", inside=["n"])],
                    [line("u", "lb", ":80"), line("u", "lb", ":443"), line("lb", "v", ":8080")])
        self.assertEqual(sorted(re.findall(r'aws_lb_listener" "\w+" \{\n.*\n +port +?= (\d+)', terraform(r))), ["443", "80"])
        self.assertNotIn("port-mismatch", codes(r))

    def test_the_https_port_needs_no_warning(self):
        r = convert([shape("f", "function", "Resize"), shape("b", "bucket", "Images")], [line("f", "b", ":443")])
        self.assertNotIn("ignored-option", codes(r))
        for labels in ((":443", ":4321"), (":4321", ":443")):  # The odd one is still mentioned when both are drawn.
            r = convert([shape("f", "function", "Resize"), shape("b", "bucket", "Images")], [line("f", "b", text) for text in labels])
            self.assertIn("ignored-option", codes(r), labels)

    def test_an_arrow_drawn_twice_keeps_the_port_either_one_names(self):
        shapes = [shape("c", "cdn", "Edge", "azure"), shape("s", "container_service", "Site", "azure")]
        for labels in (("/api/*", ":8443"), (":8443", "/api/*"), (":9443", ":8443"), (":8443", ":9443")):
            with self.subTest(labels=labels):
                r = convert(shapes, [line("c", "s", text) for text in labels])
                self.assertRegex(terraform(r), r"target_port += 8443\n")
                self.assertEqual("port-mismatch" in codes(r), ":9443" in labels)


class IdentityTests(unittest.TestCase):
    def test_nobody_gets_a_wildcard(self):
        shapes = {"function": "Fn", "container_service": "App", "vm": "Box"}
        for cloud in CLOUDS:
            with self.subTest(cloud=cloud):
                r = convert(network(cloud, *(shape(k, k, v, cloud, ["net", "priv0"]) for k, v in shapes.items()), shape("b", "bucket", "Files", cloud), shape("q", "queue", "Jobs", cloud), shape("s", "secret", "Token", cloud),
                                    shape("n", "nosql", "Table", cloud)), [line(a, b) for a in shapes for b in "bqsn"])
                iam = r.files().get("iam.tf", "")
                self.assertTrue(iam)
                self.assertNotRegex(iam, r'"(?:\*|s3:\*|sqs:\*|dynamodb:\*|roles/(?:owner|editor)|Owner|Contributor)"')

    def test_the_same_connector_twice_gives_one_grant(self):
        for cloud in CLOUDS:
            with self.subTest(cloud=cloud):
                shapes = [shape("f", "function", "Fn", cloud), shape("b", "bucket", "Files", cloud)]
                once, twice = (terraform(convert(shapes, [line("f", "b")] + extra)) for extra in ([], [line("f", "b", "HTTPS")]))
                self.assertEqual(once, twice)

    def test_reading_never_grants_writing(self):
        for cloud, forbidden in (("aws", "s3:PutObject"), ("gcp", "roles/storage.object(User|Creator|Admin)"), ("azure", "Blob Data Contributor")):
            with self.subTest(cloud=cloud):
                self.assertNotRegex(terraform(convert([shape("f", "function", "Fn", cloud), shape("b", "bucket", "Files", cloud)], [line("f", "b", "reads")])), forbidden)


class AzureTests(unittest.TestCase):
    def test_a_security_group_around_the_subnet_is_not_attached_twice(self):
        group, subnet = shape("g", "security_group", "Web only", "azure", ["n", "s"]), shape("s", "subnet", "Web", "azure", ["n", "g"])  # Each one claims to hold the other.
        for service, own in (("vm", "azurerm_network_interface_security_group_association"), ("compute.autoscaling", "      network_security_group_id")):
            for inside in (["s", "g", "n"], ["g", "s", "n"]):
                with self.subTest(service=service, inside=inside):
                    tf = terraform(convert([shape("n", "vpc", "Net", "azure"), group, subnet, shape("v", service, "Server", "azure", inside)]))
                    self.assertIn("azurerm_subnet_network_security_group_association", tf)
                    self.assertNotIn(own, tf)

    def test_a_delegated_subnet_is_not_shared(self):
        r = convert(network("azure", shape("d", "database.sql", "Db", "azure", ["net", "priv0"], engine="postgres"), shape("w", "vm", "Web", "azure", ["net", "priv0"])), [line("w", "d")])
        self.assertIn("moved-subnet", codes(r))
        homes = re.findall(r"(?:delegated_)?subnet_id += (azurerm_subnet\.\w+)\.id", "".join(blocks(terraform(r), "azurerm_postgresql_flexible_server") + blocks(terraform(r), "azurerm_network_interface")))
        self.assertEqual(len(set(homes)), 2)

    def test_cluster_ranges_stay_clear_of_the_network(self):
        import ipaddress

        for drawn in ("10.0.0.0/16", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"):
            with self.subTest(drawn=drawn):
                tf = terraform(convert([shape("n", "vpc", "Net", "azure", cidr=drawn), shape("k", "kubernetes", "Cluster", "azure", ["n"])]))
                net = ipaddress.ip_network(drawn)
                inside = [ipaddress.ip_network(re.search(rf'{key} += "([^"]+)"', tf).group(1)) for key in ("service_cidr", "pod_cidr")]
                self.assertFalse(any(r.overlaps(net) for r in inside) or inside[0].overlaps(inside[1]))

    def test_storage_names_fit_whatever_the_label(self):
        labels = ["", "日本語", "A" * 80, "a-b_c d", "Files"]
        tf = terraform(convert([shape(f"b{i}", "bucket", label, "azure") for i, label in enumerate(labels)]))
        stems = re.findall(r'0, 8\)\}(\w*)\$\{random_string', tf)
        self.assertEqual(len(set(stems)), len(labels))
        self.assertLessEqual(max(map(len, stems)), 24 - 8 - 6)


if __name__ == "__main__":
    unittest.main()
