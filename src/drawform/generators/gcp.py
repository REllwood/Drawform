"""Google Cloud generator (hashicorp/google).

Defaults: custom-mode VPCs, required APIs enabled up front, uniform bucket
access with public access prevention, Cloud SQL with IAM database users and
no passwords where the engine allows it, one service account per workload,
and IAM bindings built from the diagram's connectors.
"""

from __future__ import annotations

import re
from typing import Any, Optional

from ..catalog import KINDS
from ..hcl import Attr, Block, Expr, template
from ..ir import Component, Relation
from ..naming import NameRegistry, clip, shorten, snake
from ..paths import read_path
from .base import BaseGenerator, database_name, scaling
from .stubs import function_stub, usable_name

GOOGLE_VERSION = "~> 8.0"
ARCHIVE_VERSION = "~> 2.4"
RANDOM_VERSION = "~> 3.6"
# The first version of each list is the default.
SQL_VERSIONS = {
    "postgres": {"16": "POSTGRES_16", "18": "POSTGRES_18", "17": "POSTGRES_17", "15": "POSTGRES_15", "14": "POSTGRES_14", "13": "POSTGRES_13"},
    "mysql": {"8.0": "MYSQL_8_0", "8.4": "MYSQL_8_4", "5.7": "MYSQL_5_7"},
    "sqlserver": {"2022": "SQLSERVER_2022_EXPRESS", "2025": "SQLSERVER_2025_EXPRESS", "2019": "SQLSERVER_2019_EXPRESS", "2017": "SQLSERVER_2017_EXPRESS"},
}
SQL_PORTS = {"postgres": 5432, "mysql": 3306, "sqlserver": 1433}
REDIS_VERSIONS = {"7": "REDIS_7_2", "7.2": "REDIS_7_2", "7.0": "REDIS_7_0", "6": "REDIS_6_X", "6.x": "REDIS_6_X", "5": "REDIS_5_0", "5.0": "REDIS_5_0"}
# https://docs.cloud.google.com/functions/docs/runtime-support, without the decommissioned ones.
RUNTIMES = {
    "python": ("3.12", "3.15", "3.14", "3.13", "3.11", "3.10"),
    "node": ("22", "26", "24"),
    "go": ("1.26", "1.27", "1.25"),
    "java": ("21", "25", "17"),
    "ruby": ("3.4", "4.0", "3.3"),
    "php": ("8.4", "8.5", "8.3"),
    "dotnet": ("10", "8"),
}
HEALTH_CHECK_RANGES = ["35.191.0.0/16", "130.211.0.0/22"]
# Regions whose zones are not simply a, b and c.
ZONES = {"us-east1": "bcd", "europe-west1": "bcd", "us-central1": "abcf"}
# https://docs.cloud.google.com/api-gateway/docs/deployment-model
API_GATEWAY_REGIONS = ("us-central1", "us-east1", "us-east4", "us-west2", "us-west3", "us-west4", "europe-west1", "europe-west2", "asia-northeast1", "australia-southeast1")
NODE_SCOPES = ["https://www.googleapis.com/auth/cloud-platform"]
# One OpenAPI operation per route and HTTP method.
OPERATIONS = """
  for method in ["get", "post", "put", "patch", "delete"] : method => {
    operationId      = "${method}_${route.id}"
    parameters       = [for name in route.params : { name = name, in = "path", required = true, type = "string" }]
    x-google-backend = { address = route.backend, path_translation = "APPEND_PATH_TO_ADDRESS" }
    responses        = { "200" = { description = "OK" } }
  }
} }"""
EVENT_FUNCTION = "its function starts from events, so it does not answer web requests. Draw a second function for those"


class GcpGenerator(BaseGenerator):
    cloud = "gcp"
    network_word = "VPC network"
    main = {
        "network.vpc": ("google_compute_network",),
        "network.subnet": ("google_compute_subnetwork",),
        "network.nat_gateway": ("google_compute_router_nat",),
        "security.kms": ("google_kms_crypto_key",),
        "security.secret": ("google_secret_manager_secret",),
        "storage.object": ("google_storage_bucket",),
        "database.nosql": ("google_firestore_database",),
        "database.sql": ("google_sql_database_instance",),
        "database.cache": ("google_redis_instance",),
        "messaging.topic": ("google_pubsub_topic",),
        "messaging.queue": ("google_pubsub_topic", "google_pubsub_subscription", "google_cloud_tasks_queue"),
        "devops.container_registry": ("google_artifact_registry_repository",),
        "compute.vm": ("google_compute_instance",),
        "compute.autoscaling": ("google_compute_region_instance_group_manager",),
        "compute.kubernetes": ("google_container_cluster",),
        "compute.container_service": ("google_cloud_run_v2_service",),
        "compute.function": ("google_cloudfunctions2_function",),
        "edge.load_balancer": ("google_compute_url_map",),
        "edge.cdn": ("google_compute_url_map",),
        "edge.api_gateway": ("google_api_gateway_gateway",),
        "edge.dns": ("google_dns_managed_zone",),
    }

    # ------------------------------------------------------------------ setup

    def setup(self) -> None:
        m = self.m
        m.require("google", "hashicorp/google", self._version("google", GOOGLE_VERSION))
        self.region = self.pick_region("us-central1")
        m.variable("project_id", "string", "Google Cloud project to deploy into.", has_default=False)
        m.variable("region", "string", "Google Cloud region to deploy into.", self.region)
        self.prefix_variable()
        m.variable("deletion_protection", "bool", "Protect databases and clusters from accidental deletion.", True)
        m.variable("labels", "map(string)", "Labels added to every resource that supports them.", {})
        provider = Block("provider", ["google"])
        provider.set("project", Expr("var.project_id"))
        provider.set("region", Expr("var.region"))
        provider.set("default_labels", Expr('merge({ project = var.name_prefix, managed-by = "terraform" }, var.labels)'))
        m.provider_blocks.append(provider)
        # Google networks have no range of their own, so a subnet may use any private range.
        self.plan_addresses(networks=(8, 29), subnets=(8, 29), contained=False)

    def _version(self, provider: str, default: str) -> str:
        return self.settings.provider_versions.get(provider, default)

    def _beta(self) -> Expr:
        """The google-beta provider, for the few resources that only exist there."""
        if "google-beta" not in self.m.providers:
            self.m.require("google-beta", "hashicorp/google-beta", self._version("google-beta", GOOGLE_VERSION))
            p = Block("provider", ["google-beta"])
            p.set("project", Expr("var.project_id"))
            p.set("region", Expr("var.region"))
            self.m.provider_blocks.append(p)
        return Expr("google-beta")

    def named(self, stem: str, limit: int = 63, end: str = "") -> Expr:
        return super().named(stem, limit, end)

    def res_name(self, c: Component, limit: int = 63, end: str = "") -> Expr:
        return super().res_name(c, limit, end)

    def api(self, service: str) -> Expr:
        name = snake(service.split(".", 1)[0])
        if not self.m.has("google_project_service", name):
            b = self.m.resource("apis", "google_project_service", name)
            b.set("service", service)
            b.set("disable_on_destroy", False)
        return Expr(f"google_project_service.{name}")

    def _needs(self, block: Block, *services: str) -> None:
        block.set("depends_on", [self.api(s) for s in services])

    @staticmethod
    def _wait_for(block: Block, *addresses: str) -> None:
        after = list(block.get("depends_on") or [])
        block.set("depends_on", after + [Expr(a) for a in addresses if Expr(a) not in after])

    def _random_suffix(self) -> str:
        if not self.m.has("random_id", "suffix"):
            self.m.require("random", "hashicorp/random", self._version("random", RANDOM_VERSION))
            r = self.m.resource("data", "random_id", "suffix")
            r.set("byte_length", 3)
        return "random_id.suffix.hex"

    def _bucket_name(self, slug: str) -> Expr:
        """Bucket names are unique worldwide and may not contain the word google."""
        plain = "-".join(w for w in slug.split("-") if "google" not in w)
        if plain != slug:
            plain = shorten(f"{plain or 'bucket'}-{slug}", len(plain or "bucket") + 5)
        return Expr(f'"${{var.name_prefix}}-{shorten(plain, 30)}-${{{self._random_suffix()}}}"')

    def _tag(self, c: Component) -> str:
        """A network tag. Like a Terraform name, it is unique and starts with a letter."""
        return c.name.replace("_", "-")

    # ---------------------------------------------------------------- network

    def build_network_vpc(self, c: Component) -> None:
        n = self.m.resource("network", "google_compute_network", c.name, c)
        n.set("name", self.res_name(c))
        n.set("auto_create_subnetworks", False)
        n.set("routing_mode", "REGIONAL")
        self._needs(n, "compute.googleapis.com")
        self.h[c.id].update(network=f"google_compute_network.{n.labels[1]}", subnets=[])

    def _implicit_vpc(self, reason: Component) -> Component:
        vpc = self.new_network()
        self.build_network_vpc(vpc)
        self.info("implicit-network", f'"{self.label(reason)}" needs a VPC network and none is drawn, so one was added', reason)
        return vpc

    def _add_subnet(self, net: Component, name: str, c: Optional[Component]) -> dict[str, Any]:
        hn = self.h[net.id]
        rng = (self.nets.get(c.id) if c else None) or self.next_range(net)
        s = self.m.resource("network", "google_compute_subnetwork", name, c)
        s.set("name", self.named(self.slug(c) if c else self.stem(s)))
        s.set("ip_cidr_range", str(rng))
        s.set("region", Expr("var.region"))
        s.set("network", Expr(hn["network"] + ".id"))
        s.set("private_ip_google_access", True)
        info = {"subnet": f"google_compute_subnetwork.{s.labels[1]}", "network": hn["network"], "net": net.id, "range": rng, "component": c}
        hn["subnets"].append(info)
        return info

    def build_network_subnet(self, c: Component) -> None:
        self.h[c.id].update(self._add_subnet(self._vpc_of(c), c.name, c))

    def _subnet_in(self, net: Component, c: Component) -> dict[str, Any]:
        """Some subnet of a network, for a workload that is not drawn inside one."""
        subnets = self.h[net.id]["subnets"]
        if not subnets:
            return self._add_subnet(net, f"{net.name}_default", None)
        self.placed(c, subnets[:1], subnets)
        return subnets[0]

    def subnet_of(self, c: Component) -> dict[str, Any]:
        sub = self.within(c, "network.subnet")
        return self.h[sub.id] if sub is not None else self._subnet_in(self._vpc_of(c), c)

    def build_network_security_group(self, c: Component) -> None:
        self.h[c.id]["tag"] = self._tag(c)
        self.info("firewall-tag", f'"{self.label(c)}" becomes the network tag "{self._tag(c)}" on the instances inside it, for firewall rules you add. The rules for drawn connectors target each instance by its own tag', c)

    def tags_of(self, c: Component) -> list[str]:
        """The component's own tag first, then the one of the security group around it."""
        drawn = self.within(c, "network.security_group")
        return [self._tag(c)] + ([self._tag(drawn)] if drawn is not None else [])

    def firewall(self, c: Component, port: int, sources: list[str], end: str, why: str) -> None:
        name = f"allow_{c.name}_{port}_{end}"
        if self.m.has("google_compute_firewall", name):
            return
        fw = self.m.resource("network", "google_compute_firewall", name)
        fw.set("name", self.named(self.stem(fw)))
        fw.set("network", Expr(self.h[c.id]["network"] + ".id"))
        fw.set("description", clip(why, 2048))
        fw.set("direction", "INGRESS")
        allow = fw.block("allow")
        allow.set("protocol", "tcp")
        allow.set("ports", [str(port)])
        fw.set("source_ranges", sources)
        fw.set("target_tags", [self._tag(c)])

    def build_network_nat_gateway(self, c: Component) -> None:
        net = self._vpc_of(c)
        first = self.h[net.id].setdefault("nat", c)
        if first is not c:
            self.m.addresses[c.id] = list(self.m.addresses[first.id])
            return self.info("nat-merged", f'"{self.label(c)}": one Cloud NAT serves the whole network in a region, so it is the same gateway as "{self.label(first)}"', c)
        r = self.m.resource("network", "google_compute_router", c.name, c)
        r.set("name", self.res_name(c))
        r.set("region", Expr("var.region"))
        r.set("network", Expr(self.h[net.id]["network"] + ".id"))
        nat = self.m.resource("network", "google_compute_router_nat", c.name, c)
        nat.set("name", self.res_name(c))
        nat.set("router", Expr(f"google_compute_router.{r.labels[1]}.name"))
        nat.set("region", Expr("var.region"))
        nat.set("nat_ip_allocate_option", "AUTO_ONLY")
        nat.set("source_subnetwork_ip_ranges_to_nat", "ALL_SUBNETWORKS_ALL_IP_RANGES")
        lc = nat.block("log_config")
        lc.set("enable", True)
        lc.set("filter", "ERRORS_ONLY")

    def build_network_internet_gateway(self, c: Component) -> None:
        self.info("default-route", f'"{self.label(c)}" needs no resource: Google Cloud VPC networks route to the internet by default', c)

    def _psa(self, net: Component) -> Expr:
        hn = self.h[net.id]
        if "psa" not in hn:
            addr = self.m.resource("network", "google_compute_global_address", f"{net.name}_private_services")
            addr.set("name", self.res_name(net, end="-psa"))
            addr.set("purpose", "VPC_PEERING")
            addr.set("address_type", "INTERNAL")
            addr.set("prefix_length", 16)
            addr.set("network", Expr(hn["network"] + ".id"))
            conn = self.m.resource("network", "google_service_networking_connection", net.name)
            conn.set("network", Expr(hn["network"] + ".id"))
            conn.set("service", "servicenetworking.googleapis.com")
            conn.set("reserved_peering_ranges", [Expr(f"google_compute_global_address.{addr.labels[1]}.name")])
            self._needs(conn, "servicenetworking.googleapis.com")
            hn["psa"] = f"google_service_networking_connection.{conn.labels[1]}"
        return Expr(hn["psa"])

    # --------------------------------------------------------------- security

    def build_security_kms(self, c: Component) -> None:
        ring = self.m.resource("security", "google_kms_key_ring", c.name, c)
        ring.set("name", self.res_name(c))
        ring.set("location", Expr("var.region"))
        self._needs(ring, "cloudkms.googleapis.com")
        key = self.m.resource("security", "google_kms_crypto_key", c.name, c)
        key.set("name", self.slug(c))
        key.set("key_ring", Expr(f"google_kms_key_ring.{ring.labels[1]}.id"))
        key.set("rotation_period", "7776000s")
        key.block("lifecycle").set("prevent_destroy", True)
        self.h[c.id].update(key=f"google_kms_crypto_key.{key.labels[1]}")
        self.info("kms-permanent", f'"{self.label(c)}": Cloud KMS key rings and keys cannot be deleted, so the key has prevent_destroy set', c)

    def build_security_secret(self, c: Component) -> None:
        s = self.m.resource("security", "google_secret_manager_secret", c.name, c)
        s.set("secret_id", self.res_name(c))
        s.block("replication").block("auto")
        self._needs(s, "secretmanager.googleapis.com")
        self.h[c.id].update(secret=f"google_secret_manager_secret.{s.labels[1]}")
        self.m.output(f"{c.name}_secret_id", Expr(f"google_secret_manager_secret.{s.labels[1]}.secret_id"), f"Secret ID of {self.label(c)}.")

    # ------------------------------------------------------------------- data

    def build_storage_object(self, c: Component) -> None:
        b = self.m.resource("data", "google_storage_bucket", c.name, c)
        b.set("name", self._bucket_name(self.slug(c)))
        b.set("location", Expr("upper(var.region)"))
        b.set("uniform_bucket_level_access", True)
        b.set("public_access_prevention", "enforced")
        b.set("force_destroy", False)
        b.block("versioning").set("enabled", True)
        addr = f"google_storage_bucket.{b.labels[1]}"
        self.h[c.id].update(bucket=addr, block=b)
        self.m.output(f"{c.name}_bucket", Expr(addr + ".name"), f"Name of the {self.label(c)} bucket.")

    def build_database_nosql(self, c: Component) -> None:
        db = self.m.resource("data", "google_firestore_database", c.name, c)
        db.set("name", self.res_name(c))
        db.set("location_id", Expr("var.region"))
        db.set("type", "FIRESTORE_NATIVE")
        db.set("delete_protection_state", Expr('var.deletion_protection ? "DELETE_PROTECTION_ENABLED" : "DELETE_PROTECTION_DISABLED"'))
        self._needs(db, "firestore.googleapis.com")
        addr = f"google_firestore_database.{db.labels[1]}"
        self.h[c.id].update(database=addr)
        self.m.output(f"{c.name}_database", Expr(addr + ".name"), f"Firestore database name of {self.label(c)}.")

    def build_messaging_topic(self, c: Component) -> None:
        t = self.m.resource("messaging", "google_pubsub_topic", c.name, c)
        t.set("name", self.res_name(c))
        self._needs(t, "pubsub.googleapis.com")
        addr = f"google_pubsub_topic.{t.labels[1]}"
        self.h[c.id].update(topic=addr, block=t)
        self.m.output(f"{c.name}_topic", Expr(addr + ".id"), f"ID of the {self.label(c)} topic.")

    def build_messaging_queue(self, c: Component) -> None:
        if c.variant == "tasks":
            q = self.m.resource("messaging", "google_cloud_tasks_queue", c.name, c)
            q.set("name", self.res_name(c))
            q.set("location", Expr("var.region"))
            self._needs(q, "cloudtasks.googleapis.com")
            self.h[c.id].update(tasks=f"google_cloud_tasks_queue.{q.labels[1]}")
            return
        # A queue is a subscription. It reads the topics drawn into it, and gets
        # a topic of its own when something writes to it directly.
        h = self.h[c.id]
        h.update(inputs=[], readers=[])
        for r in self.relations:
            if r.verb == "subscribes" and r.target == c.id:
                h["inputs"].append((self.arch.get(r.source), self.h[r.source]["topic"]))
        written = any(r.verb == "uses" and r.target == c.id and r.props.get("access") != "read" for r in self.relations)
        if written or not h["inputs"]:
            self.build_messaging_topic(c)
            h["inputs"].append((None, h["topic"]))
        self.info("queue-as-pubsub", f'"{self.label(c)}" becomes a Pub/Sub pull subscription, the Google Cloud equivalent of a queue', c)

    def _finish_queue(self, c: Component) -> None:
        h = self.h[c.id]
        if "inputs" not in h or h.get("consumed_by_function") and not h["readers"]:
            return
        ordered = c.flag("fifo")
        for topic, address in h["inputs"]:
            alone = topic is None or len(h["inputs"]) == 1
            sub = self.m.resource("messaging", "google_pubsub_subscription", c.name if alone else f"{c.name}_{topic.name}", c)
            sub.set("name", self.res_name(c) if alone else self.named(f"{self.slug(c)}-{self.slug(topic)}"))
            self._pull(sub, address)
            if ordered:
                sub.set("enable_message_ordering", True)
            for src, member in h["readers"]:
                self._subscriber(src, member, sub, f"{src.name}_{sub.labels[1]}_subscriber")
                self._env(src, self.env_name(c, "SUBSCRIPTION" if alone else f"{topic.name}_SUBSCRIPTION"), Expr(f"google_pubsub_subscription.{sub.labels[1]}.id"))
        if ordered:
            self.info("ordering-key", f'"{self.label(c)}" keeps messages in order only when the publisher sets an ordering key on them', c)

    @staticmethod
    def _pull(sub: Block, topic: str) -> None:
        sub.set("topic", Expr(topic + ".id"))
        sub.set("ack_deadline_seconds", 60)
        sub.set("message_retention_duration", "604800s")
        sub.block("expiration_policy").set("ttl", "")

    def _subscriber(self, src: Component, member: Expr, sub: Block, name: str) -> None:
        b = self.m.resource("iam", "google_pubsub_subscription_iam_member", name)
        b.set("subscription", Expr(f"google_pubsub_subscription.{sub.labels[1]}.name"))
        b.set("role", "roles/pubsub.subscriber")
        b.set("member", member)

    def build_devops_container_registry(self, c: Component) -> None:
        r = self.m.resource("compute", "google_artifact_registry_repository", c.name, c)
        r.set("location", Expr("var.region"))
        r.set("repository_id", self.res_name(c))
        r.set("format", "DOCKER")
        r.set("description", clip(self.label(c), 1000))
        self._needs(r, "artifactregistry.googleapis.com")
        addr = f"google_artifact_registry_repository.{r.labels[1]}"
        self.h[c.id].update(repo=addr)
        self.m.output(f"{c.name}_repository", Expr(f'"${{var.region}}-docker.pkg.dev/${{var.project_id}}/${{{addr}.repository_id}}"'), f"Docker repository path of {self.label(c)}.")

    def _sql_version(self, c: Component, engine: str) -> str:
        offered = SQL_VERSIONS[engine]
        default = next(iter(offered.values()))
        text = c.props.get("engine_version")
        if not text:
            return default
        plain = re.sub(r"^(?:POSTGRES(?:QL)?|MYSQL|SQLSERVER)_?", "", text.upper()).replace("_", ".")
        if m := re.fullmatch(r"(20\d\d)\.(STANDARD|ENTERPRISE|EXPRESS|WEB)", plain):
            if engine == "sqlserver" and m.group(1) in offered:
                return f"SQLSERVER_{m.group(1)}_{m.group(2)}"
        # PostgreSQL 15.4 is chosen as POSTGRES_15, and MySQL 8 as 8.0.
        found = offered.get(plain) or offered.get(plain.split(".")[0]) or offered.get(".".join(plain.split(".")[:2])) or offered.get(plain + ".0")
        if not found:
            self.error("bad-shape-data", f'"{self.label(c)}": Cloud SQL has no {engine} version "{text}", so {default} is used', c)
        return found or default

    def _sql_tier(self, c: Component, engine: str) -> tuple[str, str]:
        """Machine tier and the edition it needs."""
        size = c.props.get("size")
        default = "db-custom-1-3840"
        if not size:
            return default, "ENTERPRISE"
        tier = size.lower()
        if (m := re.fullmatch(r"db-perf-optimized-n-(\d+)", tier)) and engine != "sqlserver":
            return f"db-perf-optimized-N-{m.group(1)}", "ENTERPRISE_PLUS"
        if m := re.fullmatch(r"db-custom-(\d+)-(\d+)", tier):
            cpus, mb = int(m.group(1)), int(m.group(2))
            if (cpus == 1 or cpus % 2 == 0) and cpus <= 96 and mb % 256 == 0 and mb >= 3840 and 0.9 <= mb / 1024 / max(cpus, 1) <= 6.5:
                return tier, "ENTERPRISE"
        elif re.fullmatch(r"db-(?:f1-micro|g1-small)", tier) and engine != "sqlserver":
            return tier, "ENTERPRISE"
        self.error("bad-shape-data", f'"{self.label(c)}": size "{size}" is not a machine tier Cloud SQL offers for {engine}, so {default} is used', c)
        return default, "ENTERPRISE"

    def build_database_sql(self, c: Component) -> None:
        engine = self.engine_of(c)
        if engine not in SQL_VERSIONS:
            return self.skip(c, "unsupported-engine", f'"{self.label(c)}" uses {engine}, which Cloud SQL does not offer. Set shape data engine to postgres, mysql or sqlserver')
        # Servers and clusters reach it over their network, so it needs a private address there.
        clients = [self.arch.get(r.source) for r in self.relations if r.verb == "connects" and r.target == c.id]
        private = self.within(c, "network.vpc", "network.subnet") is not None or any(
            k.kind not in ("compute.container_service", "compute.function") or self.within(k, "network.subnet") for k in clients)
        net = self._vpc_of(c) if private else None
        tier, edition = self._sql_tier(c, engine)
        inst = self.m.resource("data", "google_sql_database_instance", c.name, c)
        inst.set("name", self.res_name(c))
        inst.set("database_version", self._sql_version(c, engine))
        inst.set("region", Expr("var.region"))
        inst.set("deletion_protection", Expr("var.deletion_protection"))
        if engine == "sqlserver":
            self.m.require("random", "hashicorp/random", self._version("random", RANDOM_VERSION))
            pw = self.m.resource("data", "random_password", c.name, c)
            pw.set("length", 32)
            pw.set("special", True)
            inst.set("root_password", Expr(f"random_password.{pw.labels[1]}.result"))
            self.warn("password-in-state", f'"{self.label(c)}": SQL Server needs a root password, so one is generated and kept in Terraform state. Protect the state file', c)
        s = inst.block("settings")
        s.set("tier", tier)
        s.set("edition", edition)
        s.set("availability_type", "REGIONAL" if c.flag("multi_az") else "ZONAL")
        s.set("disk_type", "PD_SSD")
        s.set("disk_size", self.bounded(c, "storage_gb", 20, 10, 65536))
        s.set("disk_autoresize", True)
        s.set("deletion_protection_enabled", Expr("var.deletion_protection"))
        bc = s.block("backup_configuration")
        bc.set("enabled", True)
        if engine == "postgres":
            bc.set("point_in_time_recovery_enabled", True)
        elif engine == "mysql":
            bc.set("binary_log_enabled", True)
        ip = s.block("ip_configuration")
        depends = [self.api("sqladmin.googleapis.com")]
        if net is not None:
            ip.set("ipv4_enabled", False)
            ip.set("private_network", Expr(self.h[net.id]["network"] + ".id"))
            depends.append(self._psa(net))
        else:
            ip.set("ipv4_enabled", True)
            self.info("sql-public-ip", f'"{self.label(c)}" has a public IP with no authorised networks, so only the Cloud SQL connectors and Auth Proxy can reach it. Draw it inside a VPC for private IP', c)
        ip.set("ssl_mode", "ENCRYPTED_ONLY")
        if engine in ("postgres", "mysql"):
            flag = s.block("database_flags")
            flag.set("name", "cloudsql.iam_authentication" if engine == "postgres" else "cloudsql_iam_authentication")
            flag.set("value", "on")
        inst.set("depends_on", depends)
        addr = f"google_sql_database_instance.{inst.labels[1]}"
        db = self.m.resource("data", "google_sql_database", c.name, c)
        db.set("name", database_name(c))
        db.set("instance", Expr(addr + ".name"))
        self.h[c.id].update(instance=addr, engine=engine, port=SQL_PORTS[engine], net=net.id if net else None)
        self.m.output(f"{c.name}_connection_name", Expr(addr + ".connection_name"), f"Connection name of {self.label(c)}.")

    def build_database_cache(self, c: Component) -> None:
        engine = c.props.get("engine") or "redis"
        if engine != "redis":
            return self.skip(c, "unsupported-engine", f'"{self.label(c)}" uses {engine}. drawform generates Memorystore for Redis only. Set shape data engine=redis if that fits')
        net = self._vpc_of(c)
        text = c.props.get("engine_version") or "7.2"
        version = REDIS_VERSIONS.get(re.sub(r"^redis_?", "", text.lower()).replace("_", "."))
        if version is None:
            version = "REDIS_7_2"
            self.error("bad-shape-data", f'"{self.label(c)}": Memorystore has no Redis version "{text}", so {version} is used', c)
        r = self.m.resource("data", "google_redis_instance", c.name, c)
        r.set("name", self.res_name(c, 40))
        r.set("tier", "STANDARD_HA" if c.flag("multi_az") else "BASIC")
        r.set("memory_size_gb", self.bounded(c, "storage_gb", 1, 1, 300))
        r.set("region", Expr("var.region"))
        r.set("redis_version", version)
        r.set("authorized_network", Expr(self.h[net.id]["network"] + ".id"))
        r.set("connect_mode", "DIRECT_PEERING")
        r.set("transit_encryption_mode", "SERVER_AUTHENTICATION")
        self._needs(r, "redis.googleapis.com")
        addr = f"google_redis_instance.{r.labels[1]}"
        ca = Expr(f'join("\\n", {addr}.server_ca_certs[*].cert)')
        self.h[c.id].update(redis=addr, port=6378, net=net.id, ca=ca)
        self.info("redis-tls", f'"{self.label(c)}" accepts only TLS, on port 6378. Clients need its CA certificate, which is an output', c)
        self.m.output(f"{c.name}_host", Expr(addr + ".host"), f"Host of {self.label(c)}.")
        self.m.output(f"{c.name}_ca_certificate", ca, f"CA certificate that clients of {self.label(c)} must trust.")

    # ---------------------------------------------------------------- compute

    def _sa(self, c: Component, suffix: str = "") -> str:
        name = c.name + (f"_{suffix}" if suffix else "")
        stem = self.slug(c)
        if len(stem) < 4:
            stem = shorten(f"{stem}-{c.name}-account", len(stem) + 5)  # Account IDs need six characters.
        sa = self.m.resource("iam", "google_service_account", name, c)
        # 28 characters, so a PostgreSQL user made from the longest project ID still fits its limit of 63.
        sa.set("account_id", self.named(stem, 28, f"-{suffix}" if suffix else ""))
        sa.set("display_name", f"{clip(self.label(c), 100 - len(suffix) - 1)} {suffix}".strip())
        self._needs(sa, "iam.googleapis.com")
        addr = f"google_service_account.{sa.labels[1]}"
        self.h[c.id].setdefault("sa", addr)
        return addr

    def _member(self, c: Component) -> Expr:
        return self._as_member(self.h[c.id]["sa"])

    @staticmethod
    def _as_member(sa: str) -> Expr:
        return Expr(f'"serviceAccount:${{{sa}.email}}"')

    def _zone(self, c: Component) -> Expr:
        zones = ZONES.get(self.region, "abc")
        letter = c.props.get("zone")
        if not letter:
            # Every region has a zone b, but not every region has a zone a.
            return Expr('"${var.region}-b"')
        if letter not in zones:
            other = zones[(ord(letter) - 97) % len(zones)]
            self.warn("bad-zone", f'"{self.label(c)}" is drawn in zone {letter}, but {self.region} only has zones {", ".join(zones)}, so it was placed in zone {other}', c)
            letter = other
        return Expr(f'"${{var.region}}-{letter}"')

    def _machine(self, c: Component, default: str) -> str:
        size = c.props.get("size")
        if size and not re.fullmatch(r"(?:[a-z][0-9][a-z]?-)?[a-z]+[a-z0-9]*(?:-[a-z0-9]+)+", size.lower()):
            self.error("bad-shape-data", f'"{self.label(c)}": size "{size}" is not a Google Cloud machine type, so {default} is used', c)
            size = None
        return (size or default).lower()

    def _image(self, c: Component, machine: str) -> str:
        if image := c.props.get("image"):
            return image
        self.info("placeholder-image", f'"{self.label(c)}" starts plain Debian 12 with nothing listening. Set shape data image=... or install your software', c)
        return "debian-cloud/debian-12-arm64" if re.match(r"(?:t2a|c4a|n4a)-", machine) else "debian-cloud/debian-12"

    def build_compute_vm(self, c: Component) -> None:
        if c.props.get("absorbed_by"):
            return
        sub = self.subnet_of(c)
        sa = self._sa(c)
        public = self._public_ingress(c)
        machine = self._machine(c, "e2-small")
        vm = self.m.resource("compute", "google_compute_instance", c.name, c)
        vm.set("name", self.res_name(c))
        vm.set("machine_type", machine)
        vm.set("zone", self._zone(c))
        vm.set("tags", self.tags_of(c))
        ip = vm.block("boot_disk").block("initialize_params")
        ip.set("image", self._image(c, machine))
        ip.set("size", self.bounded(c, "storage_gb", 20, 10, 65536))
        ni = vm.block("network_interface")
        ni.set("subnetwork", Expr(sub["subnet"] + ".id"))
        if public:
            ni.block("access_config")
        sab = vm.block("service_account")
        sab.set("email", Expr(sa + ".email"))
        sab.set("scopes", ["cloud-platform"])
        vm.block("shielded_instance_config").set("enable_secure_boot", True)
        vm.set("metadata", {"enable-oslogin": "TRUE"})
        self._needs(vm, "compute.googleapis.com")
        addr = f"google_compute_instance.{vm.labels[1]}"
        self.h[c.id].update(instance=addr, network=sub["network"], net=sub["net"], port=self.port_of(c, 80), public=public)
        self.m.output(f"{c.name}_internal_ip", Expr(addr + ".network_interface[0].network_ip"), f"Internal IP of {self.label(c)}.")

    def _limits(self, c: Component, low: int, high: int) -> tuple[int, int]:
        """Minimum and maximum size. A drawn count is the least that must run, because nothing here takes a target."""
        least, wanted, most = scaling(c, low, high)
        if c.props.get("count") and not c.props.get("min"):
            least = wanted
        return least, max(most, least, 1)

    def build_compute_autoscaling(self, c: Component) -> None:
        members = [m for m in self.of("compute.vm") if m.props.get("absorbed_by") == c.id]
        self.one_subnet(c, members)
        sub = self.subnet_of(members[0] if members else c)
        sa = self._sa(c)
        machine = self._machine(c, "e2-small")
        it = self.m.resource("compute", "google_compute_instance_template", c.name, c)
        it.set("name_prefix", template(Expr("var.name_prefix"), "-" + self.slug(c, 20) + "-"))
        it.set("machine_type", machine)
        it.set("tags", self.tags_of(c))
        d = it.block("disk")
        d.set("source_image", self._image(c, machine))
        d.set("auto_delete", True)
        d.set("boot", True)
        d.set("disk_size_gb", self.bounded(c, "storage_gb", 20, 10, 65536))
        it.block("network_interface").set("subnetwork", Expr(sub["subnet"] + ".id"))
        sab = it.block("service_account")
        sab.set("email", Expr(sa + ".email"))
        sab.set("scopes", ["cloud-platform"])
        it.block("shielded_instance_config").set("enable_secure_boot", True)
        it.set("metadata", {"enable-oslogin": "TRUE"})
        it.block("lifecycle").set("create_before_destroy", True)
        self._needs(it, "compute.googleapis.com")
        mig = self.m.resource("compute", "google_compute_region_instance_group_manager", c.name, c)
        mig.set("name", self.res_name(c))
        mig.set("base_instance_name", self._tag(c))
        mig.set("region", Expr("var.region"))
        mig.block("version").set("instance_template", Expr(f"google_compute_instance_template.{it.labels[1]}.self_link_unique"))
        n = max(len(members), 1)
        low, high = self._limits(c, n, max(2 * n, 2))
        auto = self.m.resource("compute", "google_compute_region_autoscaler", c.name, c)
        auto.set("name", self.res_name(c))
        auto.set("region", Expr("var.region"))
        addr = f"google_compute_region_instance_group_manager.{mig.labels[1]}"
        auto.set("target", Expr(addr + ".id"))
        ap = auto.block("autoscaling_policy")
        ap.set("min_replicas", low)
        ap.set("max_replicas", high)
        ap.set("cooldown_period", 60)
        ap.block("cpu_utilization").set("target", 0.6)
        self.h[c.id].update(mig=addr, group=mig, network=sub["network"], net=sub["net"], port=self.port_of(c, 80), public=False)
        for m in members:
            self.h[m.id].update(self.h[c.id])

    def build_compute_kubernetes(self, c: Component) -> None:
        sub = self.subnet_of(c)
        sa = self._sa(c, "workload")
        nodes = self._sa(c, "nodes")
        standard = any(c.props.get(k) for k in ("size", "count", "min", "max"))
        cl = self.m.resource("compute", "google_container_cluster", c.name, c)
        cl.set("name", self.res_name(c, 40))
        cl.set("location", Expr("var.region"))
        cl.set("network", Expr(sub["network"] + ".id"))
        cl.set("subnetwork", Expr(sub["subnet"] + ".id"))
        cl.set("deletion_protection", Expr("var.deletion_protection"))
        if standard:
            # Google provider 8.x: no default pool. The node pool below is managed separately.
            cl.set("initial_node_count", 0)
            cl.block("workload_identity_config").set("workload_pool", Expr('"${var.project_id}.svc.id.goog"'))
        else:
            cl.set("enable_autopilot", True)
            defaults = cl.block("cluster_autoscaling").block("auto_provisioning_defaults")
            defaults.set("service_account", Expr(nodes + ".email"))
            defaults.set("oauth_scopes", NODE_SCOPES)
        cl.block("ip_allocation_policy")
        cl.block("release_channel").set("channel", "REGULAR")
        self._needs(cl, "container.googleapis.com")
        caddr = f"google_container_cluster.{cl.labels[1]}"
        roles = ["roles/logging.logWriter", "roles/monitoring.metricWriter"]
        if not any(r.verb == "pulls" and r.source == c.id for r in self.relations):
            roles.append("roles/artifactregistry.reader")
        for role in roles:
            self._wait_for(cl, self._project_role(c, role, self._as_member(nodes), suffix="nodes"))
        if standard:
            self._node_pool(c, caddr, nodes)
        self.h[c.id].update(sa=sa, nodes=nodes, network=sub["network"], net=sub["net"])
        self.info("workload-identity", f'"{self.label(c)}": grants from connectors go to the {sa} service account. Bind it to a Kubernetes service account with Workload Identity', c)
        self.info("public-endpoint", f'"{self.label(c)}": the Kubernetes API is reachable from the internet and protected by IAM. Limit it with tf.master_authorized_networks_config', c)
        self.m.output(f"{c.name}_cluster_name", Expr(caddr + ".name"), f"Name of the {self.label(c)} cluster.")

    def _node_pool(self, c: Component, cluster: str, nodes: str) -> None:
        np = self.m.resource("compute", "google_container_node_pool", c.name, c)
        np.set("name", "default")
        np.set("cluster", Expr(cluster + ".id"))
        np.set("location", Expr("var.region"))
        if c.props.get("min") or c.props.get("max"):
            low, high = self._limits(c, 1, 3)
            scale = np.block("autoscaling")
            scale.set("total_min_node_count", low)
            scale.set("total_max_node_count", high)
        else:
            count = c.int_prop("count", 3)
            np.set("node_count", -(-count // 3))
            self.info("nodes-per-zone", f'"{self.label(c)}" is a regional cluster, so its pool has {-(-count // 3)} node(s) in each zone of the region', c)
        nc = np.block("node_config")
        nc.set("machine_type", self._machine(c, "e2-standard-2"))
        nc.set("service_account", Expr(nodes + ".email"))
        nc.set("oauth_scopes", NODE_SCOPES)
        nc.block("workload_metadata_config").set("mode", "GKE_METADATA")

    def _private_subnet(self, c: Component) -> Optional[dict[str, Any]]:
        """The subnet a serverless workload uses to reach private addresses, or None when it needs none."""
        sub = self.within(c, "network.subnet")
        if sub is not None:
            info = self.h[sub.id]
        else:
            goals = [r.target for r in self.relations if r.verb == "connects" and r.source == c.id and self.h[r.target].get("net")]
            if not goals:
                return None
            info = self._subnet_in(self.arch.get(self.h[goals[0]]["net"]) or self.implicit_vpc, c)
            self.info("vpc-egress", f'"{self.label(c)}" is not drawn inside a subnet, but "{self.label(self.arch.get(goals[0]))}" has only a private address, so it gets an outbound connection to that network', c)
        if info["range"].prefixlen > 26:
            self.warn("small-subnet", f'"{self.label(c)}" needs a subnet of /26 or larger for its connection to the network, and {info["range"]} is smaller', c)
        return info

    def _cpu_memory(self, c: Component, default: int) -> tuple[int, int]:
        """vCPUs and MB in a combination Cloud Run accepts."""
        mb = self.bounded(c, "memory", default, 128, 32768)
        wanted = float(c.props.get("cpu") or 1)
        needed = next(n for n, most in ((1, 4096), (2, 8192), (4, 16384), (6, 24576), (8, 32768)) if mb <= most)
        cpu = next((n for n in (1, 2, 4, 6, 8) if n >= max(wanted, needed)), 8)
        least = {4: 2048, 6: 4096, 8: 4096}.get(cpu, 128)
        if c.props.get("cpu") and cpu != wanted or c.props.get("memory") and mb < least:
            self.warn("adjusted-option", f'"{self.label(c)}": Cloud Run does not offer {wanted:g} CPU with {mb} MB, so {cpu} CPU with {max(mb, least)} MB is used', c)
        return cpu, max(mb, least)

    def build_compute_container_service(self, c: Component) -> None:
        sa = self._sa(c)
        svc = self.m.resource("compute", "google_cloud_run_v2_service", c.name, c)
        svc.set("name", self.res_name(c, 49))
        svc.set("location", Expr("var.region"))
        svc.set("deletion_protection", False)
        svc.set("ingress", "INGRESS_TRAFFIC_INTERNAL_ONLY")
        t = svc.block("template")
        t.set("service_account", Expr(sa + ".email"))
        low, high = self._limits(c, 0, 10)
        sc = t.block("scaling")
        sc.set("min_instance_count", low)
        sc.set("max_instance_count", high)
        cont = t.block("containers")
        image = c.props.get("image")
        cont.set("image", image or "us-docker.pkg.dev/cloudrun/container/hello")
        if not image:
            self.info("placeholder-image", f'"{self.label(c)}" runs Google\'s sample "hello" image. Set shape data image=... to deploy your own', c)
        # Callers always arrive on port 443, so only the routes behind it say where the container listens.
        ports = self.connector_ports(c, "routes", "origin")
        port = c.int_prop("port", min(ports) if ports else 8080)
        cont.block("ports").set("container_port", port)
        self.listens[c.id].add(port)
        cpu, mb = self._cpu_memory(c, 512)
        cont.block("resources").set("limits", {"cpu": str(cpu), "memory": f"{mb}Mi"})
        sub = self._private_subnet(c)
        if sub is not None:
            va = t.block("vpc_access")
            ni = va.block("network_interfaces")
            ni.set("network", Expr(sub["network"] + ".id"))
            ni.set("subnetwork", Expr(sub["subnet"] + ".id"))
            va.set("egress", "PRIVATE_RANGES_ONLY")
        self._needs(svc, "run.googleapis.com")
        addr = f"google_cloud_run_v2_service.{svc.labels[1]}"
        self.h[c.id].update(run=addr, uri=addr + ".uri", service=addr + ".name", front=svc, container=cont, template=t, net=sub["net"] if sub else None, callers=set())
        self.m.output(f"{c.name}_url", Expr(addr + ".uri"), f"URL of {self.label(c)}.")

    def _function_source_bucket(self) -> str:
        if not self.m.has("google_storage_bucket", "function_source"):
            b = self.m.resource("compute", "google_storage_bucket", "function_source")
            b.set("name", self._bucket_name("fn-source"))
            b.set("location", Expr("upper(var.region)"))
            b.set("uniform_bucket_level_access", True)
            b.set("public_access_prevention", "enforced")
        return "google_storage_bucket.function_source"

    def _starts_from(self, c: Component) -> Optional[Component]:
        """The topic, queue or bucket whose events run a function. A function has one trigger."""
        for r in self.relations:
            if r.verb == "triggers" and r.target == c.id and self._cannot_trigger(self.arch.get(r.source)) is None:
                return self.arch.get(r.source)
        return None

    def _cannot_trigger(self, src: Component) -> Optional[str]:
        h = self.h[src.id]
        if "tasks" in h:
            return "Cloud Tasks calls the web address stored in each task. Let the function that creates the task name the target"
        if len(h.get("inputs", [])) > 1:
            return "the queue collects several topics and a function has one trigger. Draw one of the topics to the function"
        return None

    def build_compute_function(self, c: Component) -> None:
        found = self.runtime_of(c, RUNTIMES)
        if found is None:
            return
        language, version = found
        event = self._starts_from(c)
        sa = self._sa(c)
        fn = self.m.resource("compute", "google_cloudfunctions2_function", c.name, c)
        fn.set("name", self.res_name(c))
        fn.set("location", Expr("var.region"))
        bc = fn.block("build_config")
        bc.set("runtime", {"node": "nodejs"}.get(language, language) + version.replace(".", ""))
        handler = c.props.get("handler")
        if language in ("python", "node"):
            if handler and not usable_name(handler):
                self.error("bad-shape-data", f'"{self.label(c)}": handler "{handler}" is not a function name, so "handler" is used', c)
                handler = None
            handler = handler or "handler"
        elif not handler:
            handler = self.m.variable(f"{c.name}_handler", "string", f"Entry point of {self.label(c)}, in the form {language} expects.", has_default=False)
        bc.set("entry_point", handler)
        storage = bc.block("source").block("storage_source")
        if language in ("python", "node"):
            self.m.require("archive", "hashicorp/archive", self._version("archive", ARCHIVE_VERSION))
            stub_dir = f"functions/{c.name}"
            for path, body in function_stub("gcp", language, self.label(c), handler=handler, event=event is not None).items():
                self.m.extra_files[f"{stub_dir}/{path}"] = body
            arc, _ = self.m.data("compute", "archive_file", c.name)
            arc.set("type", "zip")
            arc.set("source_dir", Expr(f'"${{path.module}}/{stub_dir}"'))
            arc.set("output_path", Expr(f'"${{path.module}}/.build/{c.name}.zip"'))
            bucket = self._function_source_bucket()
            obj = self.m.resource("compute", "google_storage_bucket_object", c.name, c)
            obj.set("name", Expr(f'"{c.name}-${{data.archive_file.{c.name}.output_md5}}.zip"'))
            obj.set("bucket", Expr(bucket + ".name"))
            obj.set("source", Expr(f"data.archive_file.{c.name}.output_path"))
            storage.set("bucket", Expr(bucket + ".name"))
            storage.set("object", Expr(f"google_storage_bucket_object.{obj.labels[1]}.name"))
            self.info("function-stub", f'"{self.label(c)}" deploys a starter handler from {stub_dir}. Replace it with your code', c)
        else:
            storage.set("bucket", self.m.variable(f"{c.name}_source_bucket", "string", f"Bucket holding the source zip for {self.label(c)}.", has_default=False))
            storage.set("object", self.m.variable(f"{c.name}_source_object", "string", f"Object name of the source zip for {self.label(c)}.", has_default=False))
        svc = fn.block("service_config")
        low, high = self._limits(c, 0, 10)
        if low:
            svc.set("min_instance_count", low)
        svc.set("max_instance_count", high)
        if c.props.get("cpu"):
            cpu, mb = self._cpu_memory(c, 256)
            svc.set("available_cpu", str(cpu))
        else:
            mb = self.bounded(c, "memory", 256, 128, 32768)
        svc.set("available_memory", f"{mb}M")
        svc.set("timeout_seconds", 60)
        svc.set("service_account_email", Expr(sa + ".email"))
        env: dict[str, Any] = {}
        svc.set("environment_variables", env)
        svc.set("ingress_settings", "ALLOW_INTERNAL_ONLY")
        sub = self._private_subnet(c)
        if sub is not None:
            svc.set("direct_vpc_egress", "VPC_EGRESS_PRIVATE_RANGES_ONLY")
            ni = svc.block("direct_vpc_network_interface")
            ni.set("network", Expr(sub["network"] + ".id"))
            ni.set("subnetwork", Expr(sub["subnet"] + ".id"))
        self._needs(fn, "cloudfunctions.googleapis.com", "cloudbuild.googleapis.com", "run.googleapis.com", "artifactregistry.googleapis.com")
        addr = f"google_cloudfunctions2_function.{fn.labels[1]}"
        self.h[c.id].update(function=addr, uri=addr + ".service_config[0].uri", service=addr + ".service_config[0].service", run=addr, fn_block=fn, env=env, front=svc,
                            net=sub["net"] if sub else None, event=event, callers=set())
        self.m.output(f"{c.name}_url", Expr(addr + ".url"), f"URL of {self.label(c)}.")

    # ------------------------------------------------------------------- edge

    def _cannot_serve(self, dst: Component) -> Optional[str]:
        """Why a load balancer or Cloud CDN cannot send traffic to a component, or None."""
        if dst.id in self.skipped:
            return "one end was not generated"
        if dst.kind == "compute.function" and self.h[dst.id]["event"] is not None:
            return EVENT_FUNCTION
        if dst.kind == "edge.load_balancer":
            return None if self.h[dst.id]["routed"] else "the load balancer has no targets"
        if dst.kind in ("compute.vm", "compute.autoscaling", "compute.container_service", "compute.function", "storage.object"):
            return None
        return f"a load balancer cannot route to {KINDS[dst.kind].title}"

    def build_edge_load_balancer(self, c: Component) -> None:
        if c.props.get("public") and not c.flag("public"):
            return self.skip(c, "internal-lb", f'"{self.label(c)}" is drawn as internal, and drawform only generates Google Cloud\'s global external load balancer, so it was not generated. Set shape data public=true if it may face the internet')
        if c.variant == "network":
            self.warn("lb-type", f'"{self.label(c)}" is drawn as a network load balancer. On Google Cloud drawform generates an HTTP load balancer instead', c)
        inbound = [r for r in self.relations if r.target == c.id]
        if c.props.get("protocol") == "https" or c.int_prop("port", 0) == 443 or any(r.props.get("protocol") == "https" or r.props.get("port") == "443" for r in inbound):
            self.warn("https-not-generated", f'"{self.label(c)}" is drawn with HTTPS, but drawform generates an HTTP listener. Add a certificate and an HTTPS proxy before sending real traffic', c)
        ports = {int(r.props["port"]) for r in inbound if r.verb == "ingress" and r.props.get("port")} - {443}
        front = c.int_prop("port", min(ports) if ports else 80)
        routed = any(r.source == c.id and r.verb == "routes" and not self._cannot_serve(self.arch.get(r.target)) for r in self.relations)
        self.h[c.id].update(pools={}, patterns={}, default=None, cdn=False, port=80 if front == 443 else front, routed=routed, lb=c)

    def build_edge_cdn(self, c: Component) -> None:
        origins = [o for o in (self.arch.get(r.target) for r in self.relations if r.source == c.id and r.verb == "origin") if not self._cannot_serve(o)]
        if not origins:
            return self.skip(c, "cdn-without-origin", f'"{self.label(c)}" has no origin it can use, so it was not generated. Connect it to a bucket, a service or a load balancer')
        lb = next((o for o in origins if o.kind == "edge.load_balancer"), None)
        if lb is None:
            self.h[c.id].update(pools={}, patterns={}, default=None, cdn=True, port=80, lb=c)
        else:
            # Cloud CDN is a switch on a load balancer, so everything it serves goes through that one.
            self.h[c.id]["lb"] = lb
            self.info("cdn-on-lb", f'"{self.label(c)}" is Cloud CDN switched on for the load balancer "{self.label(lb)}"', c)

    def build_edge_api_gateway(self, c: Component) -> None:
        sa = self._sa(c)
        api = self.m.resource("edge", "google_api_gateway_api", c.name, c)
        api.set("provider", self._beta())
        api.set("api_id", self.res_name(c, 49))
        self._needs(api, "apigateway.googleapis.com", "servicemanagement.googleapis.com", "servicecontrol.googleapis.com")
        self.h[c.id].update(api=f"google_api_gateway_api.{api.labels[1]}", routes={}, ids=NameRegistry(), shapes=set(), sa=sa)

    def build_edge_dns(self, c: Component) -> None:
        domain = self.zone_domain(c)
        if self.merged_zone(c, domain):
            return
        z = self.m.resource("edge", "google_dns_managed_zone", c.name, c)
        z.set("name", self.res_name(c))
        if domain:
            z.set("dns_name", domain + ".")
        else:
            var = self.m.variable(f"{c.name}_domain", "string", f"Domain name for the {self.label(c)} zone, without the trailing dot.", has_default=False)
            z.set("dns_name", Expr(f'"${{{var.text}}}."'))
        z.block("dnssec_config").set("state", "on")
        self._needs(z, "dns.googleapis.com")
        addr = f"google_dns_managed_zone.{z.labels[1]}"
        self.h[c.id].update(zone=addr, aliases=[])
        self.m.output(f"{c.name}_name_servers", Expr(addr + ".name_servers"), f"Name servers for {self.label(c)}.")

    # -------------------------------------------------------------- relations

    def _project_role(self, c: Component, role: str, member: Expr, suffix: str = "", condition: Optional[tuple[str, str]] = None) -> str:
        name = f"{c.name}{'_' + suffix if suffix else ''}_{snake(role.split('/')[-1])}"
        if not self.m.has("google_project_iam_member", name):
            b = self.m.resource("iam", "google_project_iam_member", name, c)
            b.set("project", Expr("var.project_id"))
            b.set("role", role)
            b.set("member", member)
            if condition:
                cond = b.block("condition")
                cond.set("title", condition[0])
                cond.set("expression", Expr(condition[1]))
        return f"google_project_iam_member.{name}"

    def _run_role(self, dst: Component, name: str, member: Any) -> str:
        """Let a member call a Cloud Run service or a function, which runs as one."""
        if not self.m.has("google_cloud_run_v2_service_iam_member", name):
            inv = self.m.resource("iam", "google_cloud_run_v2_service_iam_member", name)
            inv.set("name", Expr(self.h[dst.id]["service"]))
            inv.set("location", Expr("var.region"))
            inv.set("role", "roles/run.invoker")
            inv.set("member", member)
        return f"google_cloud_run_v2_service_iam_member.{name}"

    def _env(self, c: Component, key: str, value: Any) -> None:
        h = self.h[c.id]
        if "env" in h:
            h["env"][key] = value
        elif "container" in h and key not in h.setdefault("env_keys", set()):
            h["env_keys"].add(key)
            e = h["container"].block("env")
            e.set("name", key)
            e.set("value", value)

    def wire_uses(self, rel: Relation, src: Component, dst: Component) -> None:
        member = self._member(src)
        access = rel.props.get("access", "readwrite")
        hd = self.h[dst.id]
        nm = f"{src.name}_{dst.name}"
        if dst.kind == "messaging.topic":
            return self._use_topic(rel, src, dst, access)
        if dst.kind == "messaging.queue" and "inputs" in hd:
            if access != "read":
                self._publisher(src, dst)
            if access != "write":
                hd["readers"].append((src, member))
            return self.effect(rel, f"Pub/Sub access ({access}) for {self.label(src)}")
        if dst.kind == "database.nosql":
            role = "roles/datastore.viewer" if access == "read" else "roles/datastore.user"
            self._project_role(
                src, role, member, suffix=dst.name,
                condition=(f"{dst.name} only", f'"resource.name == \\"projects/${{var.project_id}}/databases/${{{hd["database"]}.name}}\\""'),
            )
            self._env(src, self.env_name(dst, "DATABASE"), Expr(hd["database"] + ".name"))
            return self.effect(rel, f"IAM {role} on the {self.label(dst)} database")
        if dst.kind == "storage.object":
            role = {"read": "roles/storage.objectViewer", "write": "roles/storage.objectCreator"}.get(access, "roles/storage.objectUser")
            self._env(src, self.env_name(dst, "BUCKET"), Expr(hd["bucket"] + ".name"))
            self._bucket_role(src, dst, role)
            return self.effect(rel, f"IAM {role} for {self.label(src)}")
        elif dst.kind == "messaging.queue":
            if access == "read":
                return self.unwired(rel, "Cloud Tasks calls its targets, so nothing reads from it")
            role = "roles/cloudtasks.enqueuer"
            b = self.m.resource("iam", "google_cloud_tasks_queue_iam_member", nm)
            b.set("name", Expr(hd["tasks"] + ".name"))
            b.set("location", Expr(hd["tasks"] + ".location"))
            self._env(src, self.env_name(dst, "QUEUE"), Expr(hd["tasks"] + ".id"))
        elif dst.kind == "security.secret":
            role = "roles/secretmanager.secretVersionAdder" if access == "write" else "roles/secretmanager.secretAccessor"
            if access == "readwrite":  # No single role covers both.
                add = self.m.resource("iam", "google_secret_manager_secret_iam_member", nm + "_add")
                add.set("secret_id", Expr(hd["secret"] + ".id"))
                add.set("role", "roles/secretmanager.secretVersionAdder")
                add.set("member", member)
            b = self.m.resource("iam", "google_secret_manager_secret_iam_member", nm)
            b.set("secret_id", Expr(hd["secret"] + ".id"))
            self._env(src, self.env_name(dst, "SECRET"), Expr(hd["secret"] + ".id"))
        else:
            role = "roles/cloudkms.cryptoKeyEncrypterDecrypter"
            b = self.m.resource("iam", "google_kms_crypto_key_iam_member", nm)
            b.set("crypto_key_id", Expr(hd["key"] + ".id"))
        b.set("role", role)
        b.set("member", member)
        self.effect(rel, f"IAM {role} for {self.label(src)}")

    def _bucket_role(self, user: Component, bucket: Component, role: str) -> None:
        """Object access. Each role is given once, whether a trigger or a drawn arrow asks for it."""
        given = self.h[user.id].setdefault("bucket_roles", {}).setdefault(bucket.id, set())
        if role in given:
            return
        given.add(role)
        b = self.m.resource("iam", "google_storage_bucket_iam_member", f"{user.name}_{bucket.name}" + (f"_{snake(role.split('.')[-1])}" if len(given) > 1 else ""))
        b.set("bucket", Expr(self.h[bucket.id]["bucket"] + ".name"))
        b.set("role", role)
        b.set("member", self._member(user))

    def _publisher(self, src: Component, dst: Component) -> None:
        topic = self.h[dst.id]["topic"]
        b = self.m.resource("iam", "google_pubsub_topic_iam_member", f"{src.name}_{dst.name}")
        b.set("topic", Expr(topic + ".name"))
        b.set("role", "roles/pubsub.publisher")
        b.set("member", self._member(src))
        self._env(src, self.env_name(dst, "TOPIC"), Expr(topic + ".id"))

    def _use_topic(self, rel: Relation, src: Component, dst: Component, access: str) -> None:
        """Publishing grants a role. Receiving needs a subscription: pushed to Cloud Run, pulled by servers."""
        if access != "write" and src.kind == "compute.function":
            why = "a function receives messages through its trigger. Draw the arrow from the topic to the function"
            if access == "read":
                return self.unwired(rel, why)
            self.warn("one-way", f'"{self.label(src)}" may publish to "{self.label(dst)}" but receives nothing from it, because {why}', src)
            access = "write"
        if access != "read":
            self._publisher(src, dst)
            self.effect(rel, f"IAM roles/pubsub.publisher for {self.label(src)}")
        if access == "write":
            return
        sub = self.m.resource("messaging", "google_pubsub_subscription", f"{dst.name}_{src.name}")
        sub.set("name", self.named(f"{self.slug(dst)}-{self.slug(src)}"))
        self._pull(sub, self.h[dst.id]["topic"])
        if src.kind == "compute.container_service":
            push = sub.block("push_config")
            push.set("push_endpoint", Expr(self.h[src.id]["uri"]))
            push.block("oidc_token").set("service_account_email", Expr(self.h[src.id]["sa"] + ".email"))
            self._wait_for(sub, self._run_role(src, f"{src.name}_push", self._member(src)))
            self.info("pubsub-push", f'"{self.label(src)}" receives messages from "{self.label(dst)}" as POST requests to /', src)
            return self.effect(rel, f"push subscription to {self.label(src)}")
        self._subscriber(src, self._member(src), sub, f"{src.name}_{dst.name}_subscriber")
        self.effect(rel, f"pull subscription for {self.label(src)}")

    def wire_connects(self, rel: Relation, src: Component, dst: Component) -> None:
        hs, hd = self.h[src.id], self.h[dst.id]
        if hd["net"] is not None and hs["net"] != hd["net"]:
            return self.unwired(rel, "they are in different networks, and drawform does not generate peering")
        self.check_port(rel, src, dst, hd["port"])
        if dst.kind == "database.cache":
            self._env(src, self.env_name(dst, "HOST"), Expr(hd["redis"] + ".host"))
            self._env(src, self.env_name(dst, "PORT"), Expr(hd["redis"] + ".port"))
            self._env(src, self.env_name(dst, "CA_CERTIFICATE"), hd["ca"])
            return self.effect(rel, "reaches Memorystore over the VPC network")
        member = self._member(src)
        self._project_role(src, "roles/cloudsql.client", member)
        self._env(src, self.env_name(dst, "CONNECTION_NAME"), Expr(hd["instance"] + ".connection_name"))
        if hd["net"] is not None:
            self._env(src, self.env_name(dst, "HOST"), Expr(hd["instance"] + ".private_ip_address"))
        elif src.kind == "compute.container_service":
            self._sql_socket(self.h[src.id], hd["instance"])
        if hd["engine"] == "sqlserver":
            if not hd.get("told"):
                self.warn("sql-login", f'"{self.label(dst)}": Cloud SQL for SQL Server has no IAM sign-in, so its clients get no login. Create one and hand it over through Secret Manager', dst)
            hd["told"] = True
            return self.effect(rel, "Cloud SQL client role, without a database login")
        self._project_role(src, "roles/cloudsql.instanceUser", member)
        if not self.m.has("google_sql_user", f"{dst.name}_{src.name}"):
            user = self.m.resource("data", "google_sql_user", f"{dst.name}_{src.name}")
            # PostgreSQL user names leave out the end of the address.
            user.set("name", Expr(f'trimsuffix({hs["sa"]}.email, ".gserviceaccount.com")' if hd["engine"] == "postgres" else f'{hs["sa"]}.email'))
            user.set("instance", Expr(hd["instance"] + ".name"))
            user.set("type", "CLOUD_IAM_SERVICE_ACCOUNT")
        if not hd.get("told"):
            self.info("sql-grants", f'"{self.label(dst)}": its IAM database users start without privileges. Sign in as an administrator once and GRANT them access to their tables', dst)
        hd["told"] = True
        self.effect(rel, "Cloud SQL client role and IAM database user")

    @staticmethod
    def _sql_socket(h: dict[str, Any], instance: str) -> None:
        """The Cloud SQL socket under /cloudsql. All instances share one volume."""
        name = Expr(instance + ".connection_name")
        if "sockets" not in h:
            vol = h["template"].block("volumes")
            vol.set("name", "cloudsql")
            h["sockets"] = vol.block("cloud_sql_instance")
            mount = h["container"].block("volume_mounts")
            mount.set("name", "cloudsql")
            mount.set("mount_path", "/cloudsql")
        known = h["sockets"].get("instances") or []
        h["sockets"].set("instances", known + [name] if name not in known else known)

    def wire_pulls(self, rel: Relation, src: Component, dst: Component) -> None:
        if src.kind == "compute.function":
            return self.unwired(rel, "functions are built from source code, not from an image in a registry")
        if src.kind == "compute.container_service":
            return self.effect(rel, "no grant needed: Cloud Run reads every registry in its own project")
        member = self._as_member(self.h[src.id].get("nodes") or self.h[src.id]["sa"])
        b = self.m.resource("iam", "google_artifact_registry_repository_iam_member", f"{src.name}_{dst.name}")
        b.set("location", Expr(self.h[dst.id]["repo"] + ".location"))
        b.set("repository", Expr(self.h[dst.id]["repo"] + ".name"))
        b.set("role", "roles/artifactregistry.reader")
        b.set("member", member)
        self.effect(rel, "Artifact Registry reader")

    def wire_ingress(self, rel: Relation, src: Component, dst: Component) -> None:
        h = self.h[dst.id]
        if dst.kind == "compute.vm":
            port = int(rel.props.get("port") or h["port"])
            self.firewall(dst, port, ["0.0.0.0/0"], "internet", f"{self.label(src)} to {self.label(dst)}")
            self.effect(rel, f"public IP, and the firewall is open to the internet on port {port}")
        elif dst.kind == "compute.autoscaling":
            self.unwired(rel, "instances in a group get no public IP. Put a load balancer in front")
        elif dst.kind == "compute.kubernetes":
            self.unwired(rel, "traffic enters a cluster through a Kubernetes service or ingress, which drawform does not generate")
        elif dst.kind == "compute.function" and h["event"] is not None:
            self.unwired(rel, EVENT_FUNCTION)
        elif dst.kind in ("compute.container_service", "compute.function"):
            h["callers"].add("internet")
            self.effect(rel, "public web address")
        else:
            self.effect(rel, "public entry point")

    # -- load balancers and Cloud CDN

    def _pool_key(self, dst: Component, port: int, patterns: list[str]) -> tuple[Any, ...]:
        """Targets with the same key share a backend. Servers drawn side by side do."""
        return ("vm", port, tuple(sorted(patterns)), dst.props.get("health_path")) if dst.kind == "compute.vm" else (dst.id, port)

    def wire_routes(self, rel: Relation, src: Component, dst: Component) -> None:
        if src.kind == "edge.api_gateway":
            return self._api_route(rel, src, dst)
        self._serve(rel, src, dst)

    def wire_origin(self, rel: Relation, src: Component, dst: Component) -> None:
        if dst.kind == "edge.load_balancer" and not self._cannot_serve(dst):
            self.h[dst.id]["cdn"] = True
            if rel.paths:
                self.warn("ignored-path", f'"{self.label(src)}" is Cloud CDN on the load balancer "{self.label(dst)}", so it covers every path. {", ".join(rel.paths)} was ignored', src)
            return self.effect(rel, f"Cloud CDN enabled on {self.label(dst)}")
        self._serve(rel, src, dst)

    def _serve(self, rel: Relation, owner: Component, dst: Component) -> None:
        """Send a load balancer's traffic, or part of it, to a component."""
        if why := self._cannot_serve(dst):
            return self.unwired(rel, why)
        front = self.h[owner.id]["lb"]
        hl, h = self.h[front.id], self.h[dst.id]
        patterns: list[str] = []
        for path in rel.paths:
            patterns += [p for p in read_path(path).patterns() if p not in patterns]
            if any("*" in p[:-1] for p in patterns):
                return self.unwired(rel, f"Google Cloud load balancers allow a wildcard only at the end of a path, so {path} cannot be routed")
        port = int(rel.props.get("port") or h["port"]) if dst.kind in ("compute.vm", "compute.autoscaling") else 0
        key = self._pool_key(dst, port, patterns)
        free = [p for p in patterns if hl["patterns"].setdefault(p, key) == key]
        if patterns and not free:
            return self.unwired(rel, f'another target already receives {", ".join(rel.paths)}')
        if len(free) < len(patterns):
            self.warn("duplicate-path", f'"{self.label(front)}" sends {", ".join(p for p in patterns if p not in free)} to several targets. "{self.label(dst)}" does not receive it', front)
        if not patterns:
            if hl["default"] not in (None, key):
                return self.unwired(rel, "another target already receives everything that has no path. Put a path such as /api/* on one of the connectors")
            hl["default"] = key
        pool = hl["pools"].setdefault(key, {"targets": [], "patterns": [], "port": port})
        pool["targets"] += [dst] if dst not in pool["targets"] else []
        pool["patterns"] += [p for p in free if p not in pool["patterns"]]
        h.setdefault("callers", set()).add("lb")
        self.effect(rel, f'{"backend bucket" if dst.kind == "storage.object" else "backend service"} of "{self.label(front)}"')

    def _backend(self, lb: Component, pool: dict[str, Any], cdn: bool) -> str:
        """The backend bucket or backend service of one pool."""
        first, port = pool["targets"][0], pool["port"]
        bucket = first.kind == "storage.object"
        rtype = "google_compute_backend_bucket" if bucket else "google_compute_backend_service"
        name, stem = f"{lb.name}_{first.name}", f"{self.slug(lb)}-{self.slug(first)}"
        if self.m.has(rtype, name):
            name, stem = f"{name}_{port}", f"{stem}-{port}"
        b = self.m.resource("edge", rtype, name)
        b.set("name", self.named(stem))
        if bucket:
            b.set("bucket_name", Expr(self.h[first.id]["bucket"] + ".name"))
            b.set("enable_cdn", True if cdn else None)
            self._needs(b, "compute.googleapis.com")
            self._public_bucket(first)
            return f"{rtype}.{name}"
        b.set("load_balancing_scheme", "EXTERNAL_MANAGED")
        b.set("protocol", "HTTP")
        if first.kind in ("compute.container_service", "compute.function"):
            b.block("backend").set("group", Expr(self._serverless_group(first) + ".id"))
        else:
            hc = self.m.resource("edge", "google_compute_health_check", name)
            hc.set("name", self.named(stem))
            http = hc.block("http_health_check")
            http.set("port", port)
            http.set("request_path", first.props.get("health_path") or "/")
            self._needs(hc, "compute.googleapis.com")
            b.set("port_name", f"port-{port}")
            b.set("health_checks", [Expr(f"google_compute_health_check.{name}.id")])
            for target in pool["targets"]:
                be = b.block("backend")
                be.set("group", self._group(target, port))
                be.set("balancing_mode", "UTILIZATION")
                be.set("capacity_scaler", 1.0)
                self.firewall(target, port, HEALTH_CHECK_RANGES, "health_checks", "Google Cloud load balancer and health check ranges")
        if cdn:
            b.set("enable_cdn", True)
            cp = b.block("cdn_policy")
            cp.set("cache_mode", "CACHE_ALL_STATIC")
            cp.set("signed_url_cache_max_age_sec", 3600)
        return f"{rtype}.{name}"

    def _serverless_group(self, dst: Component) -> str:
        """Cloud Run services and 2nd gen functions share one kind of endpoint group."""
        if not self.m.has("google_compute_region_network_endpoint_group", dst.name):
            neg = self.m.resource("edge", "google_compute_region_network_endpoint_group", dst.name, dst)
            neg.set("name", self.res_name(dst))
            neg.set("network_endpoint_type", "SERVERLESS")
            neg.set("region", Expr("var.region"))
            neg.block("cloud_run").set("service", Expr(self.h[dst.id]["run"] + ".name"))
            self._needs(neg, "compute.googleapis.com")
        return f"google_compute_region_network_endpoint_group.{dst.name}"

    def _group(self, dst: Component, port: int) -> Expr:
        """The instance group behind a backend, with this port named on it."""
        h = self.h[dst.id]
        if dst.kind == "compute.vm":
            # An instance can belong to one load balanced group only, so every load balancer shares it.
            if "group" not in h:
                ig = h["group"] = self.m.resource("compute", "google_compute_instance_group", dst.name, dst)
                ig.set("name", self.res_name(dst))
                ig.set("zone", Expr(h["instance"] + ".zone"))
                ig.set("instances", [Expr(h["instance"] + ".self_link")])
            address = Expr(f"google_compute_instance_group.{dst.name}.self_link")
        else:
            address = Expr(h["mig"] + ".instance_group")
        if port not in h.setdefault("named_ports", set()):
            h["named_ports"].add(port)
            np = h["group"].block("named_port")
            np.set("name", f"port-{port}")
            np.set("port", port)
        return address

    def _public_bucket(self, c: Component) -> None:
        hb = self.h[c.id]
        if hb.get("public"):
            return
        hb["public"] = True
        hb["block"].set("public_access_prevention", "inherited")
        m = self.m.resource("iam", "google_storage_bucket_iam_member", f"{c.name}_public_read")
        m.set("bucket", Expr(hb["bucket"] + ".name"))
        m.set("role", "roles/storage.legacyObjectReader")  # Reads objects, without listing them.
        m.set("member", "allUsers")
        self.warn("public-bucket", f'"{self.label(c)}" is served by a load balancer or CDN, so anyone who knows the name of an object can read it', c)

    def _build_lb(self, c: Component) -> None:
        hl = self.h[c.id]
        if not hl["pools"]:
            return self.warn("lb-without-targets", f'"{self.label(c)}" has no backends, so no load balancer was generated', c)
        ids = {key: self._backend(c, pool, hl["cdn"]) for key, pool in hl["pools"].items()}
        default = hl["default"]
        if default is None:
            default = next(iter(ids))
            self.info("lb-default", f'"{self.label(c)}": every connector has a path, so requests that match none go to "{self.label(hl["pools"][default]["targets"][0])}"', c)
        for target in hl["pools"][default]["targets"]:
            if target.kind == "storage.object" and not self.h[target.id].get("website"):
                self.h[target.id]["website"] = True
                self.h[target.id]["block"].block("website").set("main_page_suffix", "index.html")
        addr = self.m.resource("edge", "google_compute_global_address", c.name, c)
        addr.set("name", self.res_name(c))
        self._needs(addr, "compute.googleapis.com")
        um = self.m.resource("edge", "google_compute_url_map", c.name, c)
        um.set("name", self.res_name(c))
        um.set("default_service", Expr(ids[default] + ".id"))
        ruled = [(pool["patterns"], ids[key]) for key, pool in hl["pools"].items() if pool["patterns"] and key != default]
        if ruled:
            hr = um.block("host_rule")
            hr.set("hosts", ["*"])
            hr.set("path_matcher", "paths")
            pm = um.block("path_matcher")
            pm.set("name", "paths")
            pm.set("default_service", Expr(ids[default] + ".id"))
            for patterns, backend in ruled:
                pr = pm.block("path_rule")
                pr.set("paths", patterns)
                pr.set("service", Expr(backend + ".id"))
        proxy = self.m.resource("edge", "google_compute_target_http_proxy", c.name, c)
        proxy.set("name", self.res_name(c))
        proxy.set("url_map", Expr(f"google_compute_url_map.{um.labels[1]}.id"))
        fr = self.m.resource("edge", "google_compute_global_forwarding_rule", c.name, c)
        fr.set("name", self.res_name(c))
        fr.set("target", Expr(f"google_compute_target_http_proxy.{proxy.labels[1]}.id"))
        fr.set("port_range", str(hl["port"]))
        self.listens[c.id].add(hl["port"])
        fr.set("ip_address", Expr(f"google_compute_global_address.{addr.labels[1]}.id"))
        fr.set("load_balancing_scheme", "EXTERNAL_MANAGED")
        fr.set("ip_protocol", "TCP")
        hl["address"] = f"google_compute_global_address.{addr.labels[1]}"
        self.info("http-only", f'"{self.label(c)}" listens on HTTP port {hl["port"]}. Add a managed certificate and HTTPS proxy for production', c)
        self.m.output(f"{c.name}_ip", Expr(f"google_compute_global_address.{addr.labels[1]}.address"), f"Public IP of {self.label(c)}.")

    # -- API Gateway

    def _api_route(self, rel: Relation, api: Component, dst: Component) -> None:
        ha, hd = self.h[api.id], self.h[dst.id]
        if dst.kind == "edge.load_balancer":
            return self.unwired(rel, "API Gateway calls Cloud Run services and functions directly. Draw the arrow to them")
        if hd.get("event") is not None:
            return self.unwired(rel, EVENT_FUNCTION)

        def keys(parts: tuple[str, ...], scope: str) -> list[str]:
            stem = "/" + "/".join(parts)
            rest = "tail" if "{rest}" in parts else "rest"
            return ([stem] if scope != "below" else []) + ([f"{stem.rstrip('/')}/{{{rest}=**}}"] if scope != "exact" else [])

        found: list[str] = []
        for path in map(read_path, rel.paths):
            found += keys(path.parts, path.scope)
        if not found and "/" not in ha["routes"]:
            found = keys((), "both")
        elif not found:
            found = keys((self.slug(dst),), "both")
            self.warn("route-path", f'"{self.label(api)}" routes to several targets without paths, so "{self.label(dst)}" got {found[0]}. Put the path on the connector label', api)
        # /users/{id} and /users/{name} are the same path to the gateway.
        fresh = [k for k in dict.fromkeys(found) if re.sub(r"\{\w+", "{", k) not in ha["shapes"]]
        if not fresh:
            return self.unwired(rel, f'another target already receives {", ".join(rel.paths) or found[0]}')
        for key in fresh:
            ha["shapes"].add(re.sub(r"\{\w+", "{", key))
            ha["routes"][key] = {"id": ha["ids"].claim(snake(key, fallback="root")), "backend": Expr(hd["uri"]), "params": re.findall(r"\{(\w+)", key)}
        self._run_role(dst, f"{api.name}_{dst.name}", self._as_member(ha["sa"]))
        hd["callers"].add("api")
        self.effect(rel, f"API path {', '.join(fresh)}")

    def _build_api(self, c: Component) -> None:
        ha = self.h[c.id]
        if not ha["routes"]:
            return self.warn("api-without-routes", f'"{self.label(c)}" has no backends, so no API config was generated', c)
        routes, spec = f"{c.name}_routes", f"{c.name}_openapi"
        self.m.locals[routes] = {path: ha["routes"][path] for path in sorted(ha["routes"])}
        self.m.locals[spec] = {
            "swagger": "2.0",
            "info": {"title": self.label(c), "version": "1.0.0"},
            "schemes": ["https"],
            "produces": ["application/json"],
            "paths": Expr(f"{{ for path, route in local.{routes} : path => {{{OPERATIONS}"),
        }
        cfg = self.m.resource("edge", "google_api_gateway_api_config", c.name, c)
        cfg.set("provider", self._beta())
        cfg.set("api", Expr(ha["api"] + ".api_id"))
        cfg.set("api_config_id_prefix", template(Expr("var.name_prefix"), "-"))
        doc = cfg.block("openapi_documents").block("document")
        doc.set("path", "openapi.json")
        doc.set("contents", Expr(f"base64encode(jsonencode(local.{spec}))"))
        cfg.block("gateway_config").block("backend_config").set("google_service_account", Expr(ha["sa"] + ".email"))
        cfg.block("lifecycle").set("create_before_destroy", True)
        gw = self.m.resource("edge", "google_api_gateway_gateway", c.name, c)
        gw.set("provider", self._beta())
        gw.set("api_config", Expr(f"google_api_gateway_api_config.{cfg.labels[1]}.id"))
        gw.set("gateway_id", self.res_name(c, 49))
        gw.set("region", self._gateway_region(c))
        self.info("api-spec", f'"{self.label(c)}" gets an OpenAPI 2.0 spec that forwards the common HTTP methods. Edit local.{routes} and local.{spec} to match your API', c)
        self.m.output(f"{c.name}_hostname", Expr(f"google_api_gateway_gateway.{gw.labels[1]}.default_hostname"), f"Hostname of {self.label(c)}.")

    def _gateway_region(self, c: Component) -> Expr:
        if self.region in API_GATEWAY_REGIONS:
            return Expr("var.region")
        area = self.region.split("-")[0]
        near = next((r for r in API_GATEWAY_REGIONS if r.startswith(area + "-")), "us-central1")
        self.warn("api-gateway-region", f'"{self.label(c)}": API Gateway is not offered in {self.region}, so the gateway runs in {near}. Change it with var.api_gateway_region', c)
        return self.m.variable("api_gateway_region", "string", "Region of the API gateways. API Gateway is only offered in some regions.", near)

    # -- events

    def _gcs_agent(self) -> str:
        gcs, new = self.m.data("iam", "google_storage_project_service_account", "gcs")
        if new:
            gcs.set("project", Expr("var.project_id"))
        return '"serviceAccount:${data.google_storage_project_service_account.gcs.email_address}"'

    def wire_triggers(self, rel: Relation, src: Component, dst: Component) -> None:
        hs, hd = self.h[src.id], self.h[dst.id]
        if why := self._cannot_trigger(src):
            return self.unwired(rel, why)
        if hd["event"] is not src:
            return self.unwired(rel, f'a function has one trigger, and "{self.label(hd["event"])}" already runs it')
        fn: Block = hd["fn_block"]
        member = self._member(dst)
        for service in ("eventarc.googleapis.com", "pubsub.googleapis.com"):
            self._wait_for(fn, self.api(service).text)
        self._wait_for(fn, self._project_role(dst, "roles/eventarc.eventReceiver", member))
        et = fn.block("event_trigger")
        et.set("trigger_region", Expr("var.region"))
        if src.kind == "storage.object":
            et.set("event_type", "google.cloud.storage.object.v1.finalized")
            ef = et.block("event_filters")
            ef.set("attribute", "bucket")
            ef.set("value", Expr(hs["bucket"] + ".name"))
            if not self.m.has("google_project_iam_member", "gcs_pubsub_publisher"):
                pb = self.m.resource("iam", "google_project_iam_member", "gcs_pubsub_publisher")
                pb.set("project", Expr("var.project_id"))
                pb.set("role", "roles/pubsub.publisher")
                pb.set("member", Expr(self._gcs_agent()))
            self._wait_for(fn, "google_project_iam_member.gcs_pubsub_publisher")
            self._bucket_role(dst, src, "roles/storage.objectViewer")
        else:
            topic = hs["inputs"][0][1] if "inputs" in hs else hs["topic"]
            et.set("event_type", "google.cloud.pubsub.topic.v1.messagePublished")
            et.set("pubsub_topic", Expr(topic + ".id"))
            hs["consumed_by_function"] = True
            if src.flag("fifo"):
                self.warn("ignored-option", f'"{self.label(src)}": a function trigger does not keep messages in order, so fifo has no effect for "{self.label(dst)}"', src)
        et.set("retry_policy", "RETRY_POLICY_RETRY")
        et.set("service_account_email", Expr(hd["sa"] + ".email"))
        self._run_role(dst, f"{dst.name}_{src.name}_invoker", member)
        self.effect(rel, "Eventarc trigger")

    def wire_subscribes(self, rel: Relation, src: Component, dst: Component) -> None:
        if "inputs" not in self.h[dst.id]:
            return self.unwired(rel, "Cloud Tasks queues cannot subscribe to a topic")
        self.effect(rel, f"{self.label(dst)} reads from {self.label(src)}")

    def wire_encrypts(self, rel: Relation, src: Component, dst: Component) -> None:
        key, hs = self.h[dst.id]["key"], self.h[src.id]
        if "cmk" in hs:
            return self.unwired(rel, "it is already encrypted with another key")
        if src.kind == "storage.object":
            hs["block"].block("encryption").set("default_kms_key_name", Expr(key + ".id"))
            agent, who = Expr(self._gcs_agent()), "storage"
        elif hs.get("topic"):
            hs["block"].set("kms_key_name", Expr(key + ".id"))
            agent, who = Expr(self._pubsub_agent() + ".member"), "pubsub"
        elif "inputs" in hs:
            return self.unwired(rel, "the queue reads another topic and stores nothing itself. Draw the arrow from that topic")
        else:
            return self.unwired(rel, f"customer managed keys for {KINDS[src.kind].title} are not generated for Google Cloud")
        hs["cmk"] = key
        name = f"{dst.name}_{who}_agent"
        if not self.m.has("google_kms_crypto_key_iam_member", name):
            g = self.m.resource("security", "google_kms_crypto_key_iam_member", name)
            g.set("crypto_key_id", Expr(key + ".id"))
            g.set("role", "roles/cloudkms.cryptoKeyEncrypterDecrypter")
            g.set("member", agent)
        self._wait_for(hs["block"], f"google_kms_crypto_key_iam_member.{name}")
        self.effect(rel, f"encrypted with {self.label(dst)}")

    def _pubsub_agent(self) -> str:
        """Google's own Pub/Sub account. A new project does not have it until something asks for it."""
        if not self.m.has("google_project_service_identity", "pubsub"):
            agent = self.m.resource("security", "google_project_service_identity", "pubsub")
            agent.set("provider", self._beta())
            agent.set("project", Expr("var.project_id"))
            agent.set("service", "pubsub.googleapis.com")
            self._needs(agent, "pubsub.googleapis.com")
        return "google_project_service_identity.pubsub"

    def wire_alias(self, rel: Relation, src: Component, dst: Component) -> None:
        self.h[src.id]["aliases"].append((rel, dst))  # Load balancers get their address at the end.

    def _record(self, zone: Component, rel: Relation, dst: Component) -> None:
        hz, hd = self.h[zone.id], self.h[dst.id]
        if dst.kind == "compute.vm":
            nic = hd["instance"] + ".network_interface[0]"
            value = nic + (".access_config[0].nat_ip" if hd["public"] else ".network_ip")
        elif dst.kind == "edge.api_gateway":
            return self.unwired(rel, "API Gateway needs a load balancer in front for its own domain, which drawform does not generate")
        elif address := self.h[hd["lb"].id].get("address"):
            value = address + ".address"
        else:
            return self.unwired(rel, f"{self.label(dst)} has no address to point at")
        found = self.record_name(rel, zone, dst)
        if found is None:
            return
        name, full = found
        if dst.kind == "compute.vm" and not hd["public"]:
            self.warn("not-public", f'"{self.label(dst)}" has no public IP, so its DNS record holds the private address and only works inside the network', dst)
        rec = self.m.resource("edge", "google_dns_record_set", f"{zone.name}_{dst.name}")
        rec.set("name", Expr(hz["zone"] + ".dns_name") if not name else name + "." if full else Expr(f'"{name}.${{{hz["zone"]}.dns_name}}"'))
        rec.set("managed_zone", Expr(hz["zone"] + ".name"))
        rec.set("type", "A")
        rec.set("ttl", 300)
        rec.set("rrdatas", [Expr(value)])
        self.effect(rel, "Cloud DNS A record")

    # ----------------------------------------------------------------- finish

    def finish(self) -> None:
        for c in self.of("edge.load_balancer", "edge.cdn"):
            if "pools" in self.h[c.id]:
                self._build_lb(c)
        for c in self.of("edge.dns"):
            for rel, dst in self.h[c.id].pop("aliases", []):  # Shapes for the same zone share the list.
                self._record(c, rel, dst)
        for c in self.of("messaging.queue"):
            self._finish_queue(c)
        for c in self.of("edge.api_gateway"):
            self._build_api(c)
        for c in self.of("compute.container_service", "compute.function"):
            if c.id not in self.skipped:
                self._expose(c)
        for c in self.of("compute.vm", "compute.autoscaling"):
            h = self.h[c.id]
            if not c.props.get("absorbed_by") and not h["public"] and "nat" not in self.h[h["net"]]:
                self.warn("no-egress", f'"{self.label(c)}" has no public IP and its network has no Cloud NAT, so it can reach Google APIs but not the internet. Draw a NAT gateway if it needs to', c)
        self._project_notes()

    def _expose(self, c: Component) -> None:
        """Open a service or function to exactly the callers that were wired to it."""
        h = self.h[c.id]
        function, callers = c.kind == "compute.function", h["callers"]
        if callers & {"internet", "api"}:
            level = "ALLOW_ALL" if function else "INGRESS_TRAFFIC_ALL"
        elif "lb" in callers:
            level = "ALLOW_INTERNAL_AND_GCLB" if function else "INGRESS_TRAFFIC_INTERNAL_LOAD_BALANCER"
        else:
            level = None
        h["front"].set("ingress_settings" if function else "ingress", level)
        if callers & {"internet", "lb"}:
            self._run_role(c, f"{c.name}_public", "allUsers")
            self.info("public-invoker", f'"{self.label(c)}" allows unauthenticated calls because users or a load balancer reach it. Organisation policies may block allUsers', c)
        if function and not h["env"]:
            h["front"].body = [i for i in h["front"].body if not (isinstance(i, Attr) and i.name == "environment_variables")]

    def _project_notes(self) -> None:
        self.info("project-setup", "Before the first apply, enable two APIs that Terraform itself needs: gcloud services enable cloudresourcemanager.googleapis.com serviceusage.googleapis.com")
        if any(self.h[c.id].get("event") for c in self.of("compute.function")):
            self.info("eventarc-setup", "The first event trigger in a project can fail while Google creates its Eventarc account. Run terraform apply again after a few minutes")
