"""Google Cloud generator (hashicorp/google).

Defaults: custom-mode VPCs, required APIs enabled up front, uniform bucket
access with public access prevention, Cloud SQL with IAM database users and
no passwords where the engine allows it, one service account per workload,
and IAM bindings built from the diagram's connectors.
"""

from __future__ import annotations

import re
from typing import Any, Optional

from .. import cidr as cidrlib
from ..hcl import Block, Expr, jsonencode, template
from ..ir import Component, Relation
from ..naming import kebab, snake
from .base import BaseGenerator
from .stubs import function_stub

GOOGLE_VERSION = "~> 8.0"
ARCHIVE_VERSION = "~> 2.4"
RANDOM_VERSION = "~> 3.6"
SQL_VERSIONS = {"postgres": "POSTGRES_16", "mysql": "MYSQL_8_0", "sqlserver": "SQLSERVER_2022_EXPRESS"}
SQL_PORTS = {"postgres": 5432, "mysql": 3306, "sqlserver": 1433}
RUNTIMES = {"python": "python312", "python3": "python312", "node": "nodejs22", "nodejs": "nodejs22",
            "javascript": "nodejs22", "typescript": "nodejs22", "go": "go123", "java": "java21"}
HEALTH_CHECK_RANGES = ["35.191.0.0/16", "130.211.0.0/22"]


def _sa_id(text: str) -> str:
    base = kebab(text, fallback="workload", max_len=20)
    if len(base) < 4:
        base = f"{base}-sa"
    return base


class GcpGenerator(BaseGenerator):
    cloud = "gcp"

    # ------------------------------------------------------------------ setup

    def setup(self) -> None:
        m = self.m
        m.require("google", "hashicorp/google", self.settings.provider_versions.get("google", GOOGLE_VERSION))
        regions = sorted({c.props["region"] for c in self.comps if c.props.get("region")})
        region = self.settings.region or (regions[0] if regions else "us-central1")
        if len(regions) > 1 and not self.settings.region:
            self.warn("multiple-regions", f"The diagram shows several Google Cloud regions ({', '.join(regions)}). Everything is generated in {region}")
        m.variable("project_id", "string", "Google Cloud project to deploy into.", has_default=False)
        m.variable("region", "string", "Google Cloud region to deploy into.", region)
        m.variable("name_prefix", "string", "Prefix for resource names.", self.settings.name_prefix,
                   validation=("can(regex(\"^[a-z][a-z0-9-]{1,20}$\", var.name_prefix))", "Use 2 to 21 lowercase letters, digits or hyphens, starting with a letter."))
        m.variable("deletion_protection", "bool", "Protect databases and clusters from accidental deletion.", True)
        m.variable("labels", "map(string)", "Labels added to every resource that supports them.", {})
        provider = Block("provider", ["google"])
        provider.set("project", Expr("var.project_id"))
        provider.set("region", Expr("var.region"))
        provider.set("default_labels", Expr('merge({ project = var.name_prefix, managed-by = "terraform" }, var.labels)'))
        m.provider_blocks.append(provider)
        self.net_alloc = cidrlib.vpc_ranges(cidrlib.parse(c.props.get("cidr")) for c in self.of("network.vpc"))
        self.implicit_net: Optional[Component] = None
        self.lb_backends: dict[str, list[dict[str, Any]]] = {}
        self.bindings: list[tuple[str, Component, Component]] = []

    def api(self, service: str) -> Expr:
        name = snake(service.split(".", 1)[0])
        if not self.m.has("google_project_service", name):
            b = self.m.resource("apis", "google_project_service", name)
            b.set("service", service)
            b.set("disable_on_destroy", False)
        return Expr(f"google_project_service.{name}")

    def _needs(self, block: Block, *services: str) -> None:
        block.set("depends_on", [self.api(s) for s in services])

    def _random_suffix(self) -> Expr:
        if not self.m.has("random_id", "suffix"):
            self.m.require("random", "hashicorp/random", self.settings.provider_versions.get("random", RANDOM_VERSION))
            r = self.m.resource("data", "random_id", "suffix")
            r.set("byte_length", 3)
        return Expr("random_id.suffix.hex")

    def _project(self) -> Expr:
        block, new = self.m.data("iam", "google_project", "current")
        if new:
            block.set("project_id", Expr("var.project_id"))
        return Expr("data.google_project.current.number")

    # ---------------------------------------------------------------- network

    def build_network_vpc(self, c: Component) -> None:
        net = cidrlib.parse(c.props.get("cidr")) or self.net_alloc.next()
        n = self.m.resource("network", "google_compute_network", c.name, c)
        n.set("name", self.res_name(c))
        n.set("auto_create_subnetworks", False)
        n.set("routing_mode", "REGIONAL")
        self._needs(n, "compute.googleapis.com")
        alloc = cidrlib.Allocator(net, 24 if net.prefixlen <= 22 else net.prefixlen + 2)
        for sub in self.arch.descendants(c, ["network.subnet"]):
            explicit = cidrlib.parse(sub.props.get("cidr"))
            if explicit:
                alloc.reserve(explicit)
        self.h[c.id].update(network=f"google_compute_network.{n.labels[1]}", alloc=alloc, subnets=[])

    def _net_of(self, c: Component, create: bool = True) -> Optional[Component]:
        net = self.arch.ancestor(c, ["network.vpc"])
        if net is not None and net.cloud == "gcp":
            return net
        nets = self.of("network.vpc") + ([self.implicit_net] if self.implicit_net else [])
        if len(nets) >= 1:
            if len(nets) > 1:
                self.warn("ambiguous-vpc", f'"{self.label(c)}" is not inside a VPC network and the diagram has several, so it uses "{self.label(nets[0])}"', c)
            return nets[0]
        if not create:
            return None
        self.implicit_net = Component(id="__gcp_net__", kind="network.vpc", label="main", cloud="gcp", name="main")
        while any(x.name == self.implicit_net.name for x in self.comps):
            self.implicit_net.name += "_network"
        self.build_network_vpc(self.implicit_net)
        self.info("implicit-network", f'"{self.label(c)}" needs a VPC network and none is drawn, so one was added', c)
        return self.implicit_net

    def _add_subnet(self, net: Component, name: str, c: Optional[Component], cidr=None) -> dict[str, Any]:
        hn = self.h[net.id]
        rng = cidr or hn["alloc"].next()
        s = self.m.resource("network", "google_compute_subnetwork", name, c)
        s.set("name", template(Expr("var.name_prefix"), "-" + kebab((c.label if c else None) or name)))
        s.set("ip_cidr_range", str(rng))
        s.set("region", Expr("var.region"))
        s.set("network", Expr(hn["network"] + ".id"))
        s.set("private_ip_google_access", True)
        info = {"subnet": f"google_compute_subnetwork.{s.labels[1]}", "network": hn["network"], "net": net.id}
        hn["subnets"].append(info)
        return info

    def build_network_subnet(self, c: Component) -> None:
        net = self._net_of(c)
        self.h[c.id] = self._add_subnet(net, c.name, c, cidrlib.parse(c.props.get("cidr")))

    def subnet_of(self, c: Component) -> dict[str, Any]:
        sub = self.arch.ancestor(c, ["network.subnet"])
        if sub is not None and sub.cloud == "gcp" and "subnet" in self.h[sub.id]:
            return self.h[sub.id]
        net = self._net_of(c)
        hn = self.h[net.id]
        if hn["subnets"]:
            return hn["subnets"][0]
        return self._add_subnet(net, f"{net.name}_{'default'}", None)

    def build_network_security_group(self, c: Component) -> None:
        self.h[c.id]["tag"] = kebab(c.label or c.name)
        self.info("firewall-tag", f'"{self.label(c)}" becomes the network tag "{self.h[c.id]["tag"]}" on the instances inside it', c)

    def tag_of(self, c: Component) -> str:
        drawn = self.arch.ancestor(c, ["network.security_group"])
        if drawn is not None and drawn.cloud == "gcp":
            return self.h[drawn.id]["tag"]
        return kebab(c.label or c.name)

    def firewall(self, name: str, net_expr: str, port: int, target_tag: str, source_tags: Optional[list[str]] = None,
                 source_ranges: Optional[list[str]] = None, why: str = "") -> None:
        if self.m.has("google_compute_firewall", name):
            return
        fw = self.m.resource("network", "google_compute_firewall", name)
        fw.set("name", Expr(f'"${{var.name_prefix}}-{kebab(name, max_len=40)}"'))
        fw.set("network", Expr(net_expr + ".id"))
        fw.set("description", why[:2048] or None)
        fw.set("direction", "INGRESS")
        allow = fw.block("allow")
        allow.set("protocol", "tcp")
        allow.set("ports", [str(port)])
        if source_tags:
            fw.set("source_tags", source_tags)
        if source_ranges:
            fw.set("source_ranges", source_ranges)
        fw.set("target_tags", [target_tag])

    def build_network_nat_gateway(self, c: Component) -> None:
        net = self._net_of(c)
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
            addr.set("name", template(Expr("var.name_prefix"), "-" + kebab(net.label or net.name) + "-psa"))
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
        key.set("name", kebab(c.label or c.name))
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
        b.set("name", Expr(f'"${{var.name_prefix}}-{kebab(c.label or c.name, max_len=30)}-${{{self._random_suffix().text}}}"'))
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
        t = self.m.resource("messaging", "google_pubsub_topic", c.name, c)
        t.set("name", self.res_name(c))
        self._needs(t, "pubsub.googleapis.com")
        taddr = f"google_pubsub_topic.{t.labels[1]}"
        self.h[c.id].update(topic=taddr, block=t, sub_topic=taddr)
        self.info("queue-as-pubsub", f'"{self.label(c)}" becomes a Pub/Sub topic with a pull subscription, the Google Cloud equivalent of a queue', c)

    def build_devops_container_registry(self, c: Component) -> None:
        r = self.m.resource("compute", "google_artifact_registry_repository", c.name, c)
        r.set("location", Expr("var.region"))
        r.set("repository_id", self.res_name(c))
        r.set("format", "DOCKER")
        r.set("description", self.label(c))
        self._needs(r, "artifactregistry.googleapis.com")
        addr = f"google_artifact_registry_repository.{r.labels[1]}"
        self.h[c.id].update(repo=addr)
        self.m.output(f"{c.name}_repository", Expr(f'"${{var.region}}-docker.pkg.dev/${{var.project_id}}/${{{addr}.repository_id}}"'), f"Docker repository path of {self.label(c)}.")

    def _engine(self, c: Component) -> str:
        e = (c.props.get("engine") or "postgres").lower()
        return {"postgresql": "postgres", "pg": "postgres", "mssql": "sqlserver", "sql server": "sqlserver"}.get(e, e)

    def build_database_sql(self, c: Component) -> None:
        engine = self._engine(c)
        if engine not in SQL_VERSIONS:
            return self.skip(c, "unsupported-engine", f'"{self.label(c)}" uses {engine}, which Cloud SQL does not offer. Set shape data engine to postgres, mysql or sqlserver')
        inst = self.m.resource("data", "google_sql_database_instance", c.name, c)
        inst.set("name", self.res_name(c))
        inst.set("database_version", c.props.get("engine_version") or SQL_VERSIONS[engine])
        inst.set("region", Expr("var.region"))
        inst.set("deletion_protection", Expr("var.deletion_protection"))
        if engine == "sqlserver":
            self.m.require("random", "hashicorp/random", self.settings.provider_versions.get("random", RANDOM_VERSION))
            pw = self.m.resource("data", "random_password", c.name, c)
            pw.set("length", 32)
            pw.set("special", True)
            inst.set("root_password", Expr(f"random_password.{pw.labels[1]}.result"))
            self.warn("password-in-state", f'"{self.label(c)}": SQL Server needs a root password, so one is generated and kept in Terraform state. Protect the state file', c)
        s = inst.block("settings")
        s.set("tier", c.props.get("size") or "db-custom-1-3840")
        s.set("edition", "ENTERPRISE")
        s.set("availability_type", "REGIONAL" if c.flag("multi_az") else "ZONAL")
        s.set("disk_type", "PD_SSD")
        s.set("disk_size", c.int_prop("storage_gb", 20))
        s.set("disk_autoresize", True)
        s.set("deletion_protection_enabled", Expr("var.deletion_protection"))
        bc = s.block("backup_configuration")
        bc.set("enabled", True)
        if engine == "postgres":
            bc.set("point_in_time_recovery_enabled", True)
        elif engine == "mysql":
            bc.set("binary_log_enabled", True)
        ip = s.block("ip_configuration")
        net = self._net_of(c, create=False) if (self.arch.ancestor(c, ["network.vpc", "network.subnet"]) or self.of("network.vpc")) else None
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
        db.set("name", snake(c.label or c.name, fallback="app"))
        db.set("instance", Expr(addr + ".name"))
        self.h[c.id].update(instance=addr, engine=engine, port=SQL_PORTS[engine], private=net is not None)
        self.m.output(f"{c.name}_connection_name", Expr(addr + ".connection_name"), f"Connection name of {self.label(c)}.")

    def build_database_cache(self, c: Component) -> None:
        net = self._net_of(c)
        r = self.m.resource("data", "google_redis_instance", c.name, c)
        r.set("name", self.res_name(c))
        r.set("tier", "STANDARD_HA" if c.flag("multi_az") else "BASIC")
        r.set("memory_size_gb", c.int_prop("storage_gb", 1))
        r.set("region", Expr("var.region"))
        r.set("redis_version", "REDIS_7_2")
        r.set("authorized_network", Expr(self.h[net.id]["network"] + ".id"))
        r.set("connect_mode", "DIRECT_PEERING")
        r.set("transit_encryption_mode", "SERVER_AUTHENTICATION")
        self._needs(r, "redis.googleapis.com")
        addr = f"google_redis_instance.{r.labels[1]}"
        self.h[c.id].update(redis=addr, port=6378)
        self.m.output(f"{c.name}_host", Expr(addr + ".host"), f"Host of {self.label(c)}.")

    # ---------------------------------------------------------------- compute

    def _sa(self, c: Component, suffix: str = "") -> str:
        name = c.name + (f"_{suffix}" if suffix else "")
        sa = self.m.resource("iam", "google_service_account", name, c)
        sa_id = _sa_id((c.label or c.name) + (f" {suffix}" if suffix else ""))
        sa.set("account_id", Expr(f'trimsuffix(substr("${{var.name_prefix}}-{sa_id}", 0, 30), "-")'))
        sa.set("display_name", f"{self.label(c)}{' ' + suffix if suffix else ''}"[:100])
        self._needs(sa, "iam.googleapis.com")
        addr = f"google_service_account.{sa.labels[1]}"
        self.h[c.id].setdefault("sa", addr)
        return addr

    def _member(self, c: Component) -> Optional[Expr]:
        sa = self.h[c.id].get("sa")
        return Expr(f'"serviceAccount:${{{sa}.email}}"') if sa else None

    def _public_ingress(self, c: Component) -> bool:
        return any(r.verb == "ingress" and r.target == c.id for r in self.relations)

    def _zone(self, c: Component) -> Any:
        if c.props.get("zone"):
            return c.props["zone"]
        zone_comp = self.arch.get(c.props.get("zone_of")) if c.props.get("zone_of") else None
        letter = "a"
        if zone_comp is not None:
            text = (zone_comp.label or "").strip().lower()
            if text[-1:] in "abcdef" and text[-1:]:
                letter = text[-1]
            elif text[-1:].isdigit() and 1 <= int(text[-1]) <= 6:
                letter = "abcdef"[int(text[-1]) - 1]
        return Expr(f'"${{var.region}}-{letter}"')

    def build_compute_vm(self, c: Component) -> None:
        if c.props.get("absorbed_by"):
            return
        sub = self.subnet_of(c)
        sa = self._sa(c)
        tag = self.tag_of(c)
        public = self._public_ingress(c)
        vm = self.m.resource("compute", "google_compute_instance", c.name, c)
        vm.set("name", self.res_name(c))
        vm.set("machine_type", c.props.get("size") or "e2-small")
        vm.set("zone", self._zone(c))
        vm.set("tags", [tag])
        bd = vm.block("boot_disk")
        ip = bd.block("initialize_params")
        ip.set("image", c.props.get("image") or "debian-cloud/debian-12")
        ip.set("size", c.int_prop("storage_gb", 20))
        ni = vm.block("network_interface")
        ni.set("subnetwork", Expr(sub["subnet"] + ".id"))
        if public:
            ni.block("access_config")
        sab = vm.block("service_account")
        sab.set("email", Expr(sa + ".email"))
        sab.set("scopes", ["cloud-platform"])
        sh = vm.block("shielded_instance_config")
        sh.set("enable_secure_boot", True)
        vm.set("metadata", {"enable-oslogin": "TRUE"})
        self._needs(vm, "compute.googleapis.com")
        addr = f"google_compute_instance.{vm.labels[1]}"
        self.h[c.id].update(instance=addr, tag=tag, network=sub["network"], port=c.int_prop("port", 80), public=public)
        self.m.output(f"{c.name}_internal_ip", Expr(addr + ".network_interface[0].network_ip"), f"Internal IP of {self.label(c)}.")

    def build_compute_autoscaling(self, c: Component) -> None:
        members = [m for m in self.of("compute.vm") if m.props.get("absorbed_by") == c.id]
        src = members[0] if members else c
        sub = self.subnet_of(src)
        sa = self._sa(c)
        tag = self.tag_of(c)
        port = src.int_prop("port", c.int_prop("port", 80))
        it = self.m.resource("compute", "google_compute_instance_template", c.name, c)
        it.set("name_prefix", template(Expr("var.name_prefix"), "-" + kebab(c.label or c.name, max_len=20) + "-"))
        it.set("machine_type", src.props.get("size") or c.props.get("size") or "e2-small")
        it.set("tags", [tag])
        d = it.block("disk")
        d.set("source_image", src.props.get("image") or "debian-cloud/debian-12")
        d.set("auto_delete", True)
        d.set("boot", True)
        d.set("disk_size_gb", c.int_prop("storage_gb", 20))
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
        mig.set("base_instance_name", kebab(c.label or c.name, max_len=20))
        mig.set("region", Expr("var.region"))
        v = mig.block("version")
        v.set("instance_template", Expr(f"google_compute_instance_template.{it.labels[1]}.self_link_unique"))
        np = mig.block("named_port")
        np.set("name", "http")
        np.set("port", port)
        n = max(len(members), 1)
        auto = self.m.resource("compute", "google_compute_region_autoscaler", c.name, c)
        auto.set("name", self.res_name(c))
        auto.set("region", Expr("var.region"))
        auto.set("target", Expr(f"google_compute_region_instance_group_manager.{mig.labels[1]}.id"))
        ap = auto.block("autoscaling_policy")
        min_r = c.int_prop("min", n)
        ap.set("min_replicas", min_r)
        ap.set("max_replicas", max(c.int_prop("max", max(2 * n, 2)), min_r))
        ap.set("cooldown_period", 60)
        ap.block("cpu_utilization").set("target", 0.6)
        addr = f"google_compute_region_instance_group_manager.{mig.labels[1]}"
        self.h[c.id].update(mig=addr, tag=tag, network=sub["network"], port=port)
        for m in members:
            self.h[m.id].update(self.h[c.id])

    def build_compute_kubernetes(self, c: Component) -> None:
        sub = self.subnet_of(c)
        sa = self._sa(c, "workload")
        standard = bool(c.props.get("size") or c.props.get("count"))
        cl = self.m.resource("compute", "google_container_cluster", c.name, c)
        cl.set("name", self.res_name(c))
        cl.set("location", Expr("var.region"))
        cl.set("network", Expr(sub["network"] + ".id"))
        cl.set("subnetwork", Expr(sub["subnet"] + ".id"))
        cl.set("deletion_protection", Expr("var.deletion_protection"))
        if standard:
            # Google provider 8.x: no default pool. The node pool below is managed separately.
            cl.set("initial_node_count", 0)
            wi = cl.block("workload_identity_config")
            wi.set("workload_pool", Expr('"${var.project_id}.svc.id.goog"'))
        else:
            cl.set("enable_autopilot", True)
        cl.block("ip_allocation_policy")
        cl.block("release_channel").set("channel", "REGULAR")
        self._needs(cl, "container.googleapis.com")
        caddr = f"google_container_cluster.{cl.labels[1]}"
        if standard:
            nsa = self._sa(c, "nodes")
            np = self.m.resource("compute", "google_container_node_pool", c.name, c)
            np.set("name", "default")
            np.set("cluster", Expr(caddr + ".id"))
            np.set("location", Expr("var.region"))
            np.set("node_count", c.int_prop("count", 1))
            nc = np.block("node_config")
            nc.set("machine_type", c.props.get("size") or "e2-standard-2")
            nc.set("service_account", Expr(nsa + ".email"))
            nc.set("oauth_scopes", ["https://www.googleapis.com/auth/cloud-platform"])
            nc.block("workload_metadata_config").set("mode", "GKE_METADATA")
            for role in ("roles/logging.logWriter", "roles/monitoring.metricWriter", "roles/artifactregistry.reader"):
                self._project_role(c, role, Expr(f'"serviceAccount:${{{nsa}.email}}"'), suffix="nodes")
        self.h[c.id]["sa"] = sa
        self.info("workload-identity", f'"{self.label(c)}": grants from connectors go to the {sa} service account. Bind it to a Kubernetes service account with Workload Identity', c)
        self.m.output(f"{c.name}_cluster_name", Expr(caddr + ".name"), f"Name of the {self.label(c)} cluster.")

    def build_compute_container_service(self, c: Component) -> None:
        sa = self._sa(c)
        svc = self.m.resource("compute", "google_cloud_run_v2_service", c.name, c)
        svc.set("name", self.res_name(c))
        svc.set("location", Expr("var.region"))
        svc.set("deletion_protection", False)
        lb_fronted = any(r.verb == "routes" and r.target == c.id for r in self.relations)
        public = self._public_ingress(c)
        svc.set("ingress", "INGRESS_TRAFFIC_ALL" if public else "INGRESS_TRAFFIC_INTERNAL_LOAD_BALANCER" if lb_fronted else "INGRESS_TRAFFIC_INTERNAL_ONLY")
        t = svc.block("template")
        t.set("service_account", Expr(sa + ".email"))
        sc = t.block("scaling")
        sc.set("min_instance_count", c.int_prop("min", 0))
        sc.set("max_instance_count", c.int_prop("max", 10))
        cont = t.block("containers")
        image = c.props.get("image")
        cont.set("image", image or "us-docker.pkg.dev/cloudrun/container/hello")
        if not image:
            self.info("placeholder-image", f'"{self.label(c)}" runs Google\'s sample "hello" image. Set shape data image=... to deploy your own', c)
        cont.block("ports").set("container_port", c.int_prop("port", 8080))
        res = cont.block("resources")
        res.set("limits", {"cpu": "1", "memory": c.props.get("memory") or "512Mi"})
        sub = self.arch.ancestor(c, ["network.subnet"])
        if sub is not None and sub.cloud == "gcp":
            va = t.block("vpc_access")
            ni = va.block("network_interfaces")
            ni.set("network", Expr(self.h[sub.id]["network"] + ".id"))
            ni.set("subnetwork", Expr(self.h[sub.id]["subnet"] + ".id"))
            va.set("egress", "PRIVATE_RANGES_ONLY")
        self._needs(svc, "run.googleapis.com")
        addr = f"google_cloud_run_v2_service.{svc.labels[1]}"
        self.h[c.id].update(run=addr, container=cont, template=t, in_vpc=sub is not None)
        if public or lb_fronted:
            inv = self.m.resource("iam", "google_cloud_run_v2_service_iam_member", f"{c.name}_public", c)
            inv.set("name", Expr(addr + ".name"))
            inv.set("location", Expr(addr + ".location"))
            inv.set("role", "roles/run.invoker")
            inv.set("member", "allUsers")
            self.info("public-invoker", f'"{self.label(c)}" allows unauthenticated calls because users or a load balancer reach it. Organisation policies may block allUsers', c)
        self.m.output(f"{c.name}_url", Expr(addr + ".uri"), f"URL of {self.label(c)}.")

    def _function_source_bucket(self) -> str:
        if not self.m.has("google_storage_bucket", "function_source"):
            b = self.m.resource("compute", "google_storage_bucket", "function_source")
            b.set("name", Expr(f'"${{var.name_prefix}}-fn-source-${{{self._random_suffix().text}}}"'))
            b.set("location", Expr("upper(var.region)"))
            b.set("uniform_bucket_level_access", True)
            b.set("public_access_prevention", "enforced")
        return "google_storage_bucket.function_source"

    def build_compute_function(self, c: Component) -> None:
        runtime_key = (c.props.get("runtime") or "python").lower()
        runtime = RUNTIMES.get(runtime_key, runtime_key)
        language = "python" if runtime.startswith("python") else "node" if runtime.startswith("nodejs") else None
        triggered = any(r.verb == "triggers" and r.target == c.id for r in self.relations)
        sa = self._sa(c)
        fn = self.m.resource("compute", "google_cloudfunctions2_function", c.name, c)
        fn.set("name", self.res_name(c))
        fn.set("location", Expr("var.region"))
        bc = fn.block("build_config")
        bc.set("runtime", runtime)
        bc.set("entry_point", c.props.get("handler") or "handler")
        storage = bc.block("source").block("storage_source")
        if language:
            self.m.require("archive", "hashicorp/archive", self.settings.provider_versions.get("archive", ARCHIVE_VERSION))
            stub_dir = f"functions/{c.name}"
            for path, body in function_stub("gcp", language, self.label(c), event=triggered).items():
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
        svc.set("max_instance_count", c.int_prop("max", 10))
        svc.set("available_memory", f"{c.int_prop('memory', 256)}M")
        svc.set("timeout_seconds", 60)
        svc.set("service_account_email", Expr(sa + ".email"))
        env: dict[str, Any] = {}
        svc.set("environment_variables", env)
        public = self._public_ingress(c) or any(r.verb == "routes" and r.target == c.id for r in self.relations)
        svc.set("ingress_settings", "ALLOW_ALL" if public else "ALLOW_INTERNAL_ONLY")
        self._needs(fn, "cloudfunctions.googleapis.com", "cloudbuild.googleapis.com", "run.googleapis.com", "artifactregistry.googleapis.com")
        addr = f"google_cloudfunctions2_function.{fn.labels[1]}"
        self.h[c.id].update(function=addr, fn_block=fn, env=env, service_config=svc)
        self.m.output(f"{c.name}_url", Expr(addr + ".url"), f"URL of {self.label(c)}.")

    # ------------------------------------------------------------------- edge

    def build_edge_load_balancer(self, c: Component) -> None:
        if c.props.get("public") and not c.flag("public"):
            self.warn("internal-lb", f'"{self.label(c)}" is drawn as internal, but drawform generates Google Cloud\'s global external Application Load Balancer. Restrict it with Cloud Armor or IAP, or set tf.* overrides', c)
        self.lb_backends[c.id] = []
        self.h[c.id].update(cdn=False)

    def build_edge_cdn(self, c: Component) -> None:
        origins = [r for r in self.relations if r.source == c.id and r.verb == "origin"]
        lbs = [self.arch.get(r.target) for r in origins if self.arch.get(r.target) and self.arch.get(r.target).kind == "edge.load_balancer"]
        for lb in lbs:
            self.h[lb.id]["cdn"] = True
            self.h[c.id].setdefault("merged_into", lb.id)
        if any(self.arch.get(r.target).kind == "storage.object" for r in origins):
            self.lb_backends[c.id] = []
            self.h[c.id]["cdn"] = True
        elif not lbs:
            self.error("cdn-without-origin", f'"{self.label(c)}" has no origin. Connect it to a bucket or load balancer', c)
        else:
            self.info("cdn-on-lb", f'"{self.label(c)}" is Cloud CDN switched on for the load balancer it points at', c)

    def build_edge_api_gateway(self, c: Component) -> None:
        self.m.require("google-beta", "hashicorp/google-beta", self.settings.provider_versions.get("google-beta", GOOGLE_VERSION))
        if not any(b.labels == ["google-beta"] for b in self.m.provider_blocks):
            p = Block("provider", ["google-beta"])
            p.set("project", Expr("var.project_id"))
            p.set("region", Expr("var.region"))
            self.m.provider_blocks.append(p)
        sa = self._sa(c)
        api = self.m.resource("edge", "google_api_gateway_api", c.name, c)
        api.set("provider", Expr("google-beta"))
        api.set("api_id", self.res_name(c))
        self._needs(api, "apigateway.googleapis.com", "servicemanagement.googleapis.com", "servicecontrol.googleapis.com")
        self.h[c.id].update(api=f"google_api_gateway_api.{api.labels[1]}", paths={}, sa=sa)

    def build_edge_dns(self, c: Component) -> None:
        domain = c.props.get("domain") or _domain_in(c.label)
        z = self.m.resource("edge", "google_dns_managed_zone", c.name, c)
        z.set("name", self.res_name(c))
        if domain:
            z.set("dns_name", domain.rstrip(".") + ".")
        else:
            var = self.m.variable(f"{c.name}_domain", "string", f"Domain name for the {self.label(c)} zone, without the trailing dot.", has_default=False)
            z.set("dns_name", Expr(f'"${{{var.text}}}."'))
        z.block("dnssec_config").set("state", "on")
        self._needs(z, "dns.googleapis.com")
        addr = f"google_dns_managed_zone.{z.labels[1]}"
        self.h[c.id].update(zone=addr, records=0)
        self.m.output(f"{c.name}_name_servers", Expr(addr + ".name_servers"), f"Name servers for {self.label(c)}.")

    # -------------------------------------------------------------- relations

    def _project_role(self, c: Component, role: str, member: Expr, suffix: str = "", condition: Optional[tuple[str, str]] = None) -> None:
        name = f"{c.name}{'_' + suffix if suffix else ''}_{snake(role.split('/')[-1])}"
        if self.m.has("google_project_iam_member", name):
            return
        b = self.m.resource("iam", "google_project_iam_member", name, c)
        b.set("project", Expr("var.project_id"))
        b.set("role", role)
        b.set("member", member)
        if condition:
            cond = b.block("condition")
            cond.set("title", condition[0])
            cond.set("expression", Expr(condition[1]))

    def _env(self, c: Component, key: str, value: Any) -> None:
        h = self.h[c.id]
        if "env" in h:
            h["env"][key] = value
        elif "container" in h:
            e = h["container"].block("env")
            e.set("name", key)
            e.set("value", value)

    def wire_uses(self, rel: Relation, src: Component, dst: Component) -> None:
        member = self._member(src)
        if member is None:
            return self.unwired(rel, f'"{self.label(src)}" has no service account')
        access = rel.props.get("access", "readwrite")
        hd = self.h[dst.id]
        nm = f"{src.name}_{dst.name}"
        if dst.kind == "storage.object":
            role = {"read": "roles/storage.objectViewer", "write": "roles/storage.objectCreator"}.get(access, "roles/storage.objectUser")
            b = self.m.resource("iam", "google_storage_bucket_iam_member", nm)
            b.set("bucket", Expr(hd["bucket"] + ".name"))
            self._env(src, self.env_name(dst, "BUCKET"), Expr(hd["bucket"] + ".name"))
        elif dst.kind == "messaging.topic" or (dst.kind == "messaging.queue" and access == "write" and "topic" in hd):
            role = "roles/pubsub.publisher"
            b = self.m.resource("iam", "google_pubsub_topic_iam_member", nm)
            b.set("topic", Expr(hd["topic"] + ".name"))
            self._env(src, self.env_name(dst, "TOPIC"), Expr(hd["topic"] + ".id"))
        elif dst.kind == "messaging.queue" and "tasks" in hd:
            role = "roles/cloudtasks.enqueuer"
            b = self.m.resource("iam", "google_cloud_tasks_queue_iam_member", nm)
            b.set("name", Expr(hd["tasks"] + ".name"))
            b.set("location", Expr(hd["tasks"] + ".location"))
            self._env(src, self.env_name(dst, "QUEUE"), Expr(hd["tasks"] + ".id"))
        elif dst.kind == "messaging.queue":
            if access in ("readwrite", "write"):
                pub = self.m.resource("iam", "google_pubsub_topic_iam_member", nm)
                pub.set("topic", Expr(hd["topic"] + ".name"))
                pub.set("role", "roles/pubsub.publisher")
                pub.set("member", member)
                self._env(src, self.env_name(dst, "TOPIC"), Expr(hd["topic"] + ".id"))
            if access in ("readwrite", "read"):
                hd.setdefault("readers", []).append((src, member))
                self._env(src, self.env_name(dst, "SUBSCRIPTION"), Expr(f"google_pubsub_subscription.{dst.name}.id"))
            self.effect(rel, f"Pub/Sub access ({access}) for {self.label(src)}")
            return
        elif dst.kind == "database.nosql":
            role = "roles/datastore.viewer" if access == "read" else "roles/datastore.user"
            self._project_role(
                src, role, member,
                condition=(f"{dst.name} only", f'"resource.name == \\"projects/${{var.project_id}}/databases/${{{hd["database"]}.name}}\\""'),
            )
            self._env(src, self.env_name(dst, "DATABASE"), Expr(hd["database"] + ".name"))
            self.effect(rel, f"IAM {role} on the {self.label(dst)} database")
            return
        elif dst.kind == "security.secret":
            role = "roles/secretmanager.secretAccessor"
            b = self.m.resource("iam", "google_secret_manager_secret_iam_member", nm)
            b.set("secret_id", Expr(hd["secret"] + ".id"))
            self._env(src, self.env_name(dst, "SECRET"), Expr(hd["secret"] + ".id"))
        elif dst.kind == "security.kms":
            role = "roles/cloudkms.cryptoKeyEncrypterDecrypter"
            b = self.m.resource("iam", "google_kms_crypto_key_iam_member", nm)
            b.set("crypto_key_id", Expr(hd["key"] + ".id"))
        else:
            return self.unwired(rel, f"no access rule for {dst.kind}")
        b.set("role", role)
        b.set("member", member)
        self.effect(rel, f"IAM {role} for {self.label(src)}")

    def wire_connects(self, rel: Relation, src: Component, dst: Component) -> None:
        member = self._member(src)
        hd = self.h[dst.id]
        if dst.kind == "database.sql":
            if member is None:
                return self.unwired(rel, "no service account to grant")
            self._project_role(src, "roles/cloudsql.client", member)
            self._project_role(src, "roles/cloudsql.instanceUser", member)
            self._env(src, self.env_name(dst, "CONNECTION_NAME"), Expr(hd["instance"] + ".connection_name"))
            if hd["engine"] in ("postgres", "mysql"):
                sa = self.h[src.id]["sa"]
                user = self.m.resource("data", "google_sql_user", f"{dst.name}_{src.name}")
                if hd["engine"] == "postgres":
                    user.set("name", Expr(f'trimsuffix({sa}.email, ".gserviceaccount.com")'))
                else:
                    user.set("name", Expr(f'split("@", {sa}.email)[0]'))
                user.set("instance", Expr(hd["instance"] + ".name"))
                user.set("type", "CLOUD_IAM_SERVICE_ACCOUNT")
            if src.kind == "compute.container_service" and "template" in self.h[src.id]:
                t: Block = self.h[src.id]["template"]
                vol = t.block("volumes")
                vol.set("name", "cloudsql")
                vol.block("cloud_sql_instance").set("instances", [Expr(hd["instance"] + ".connection_name")])
                vm = self.h[src.id]["container"].block("volume_mounts")
                vm.set("name", "cloudsql")
                vm.set("mount_path", "/cloudsql")
            self.effect(rel, "Cloud SQL client role and IAM database user")
        elif dst.kind == "database.cache":
            if src.kind in ("compute.function",) or (src.kind == "compute.container_service" and not self.h[src.id].get("in_vpc")):
                self.warn("unreachable", f'"{self.label(src)}" connects to "{self.label(dst)}", which is only reachable inside the VPC. Draw it inside a subnet so it gets VPC egress', src)
                return self.unwired(rel, "no VPC egress")
            self._env(src, self.env_name(dst, "HOST"), Expr(hd["redis"] + ".host"))
            self.effect(rel, "reaches Memorystore over the VPC")

    def wire_pulls(self, rel: Relation, src: Component, dst: Component) -> None:
        member = self._member(src)
        if member is None:
            return self.unwired(rel, "no service account to grant")
        b = self.m.resource("iam", "google_artifact_registry_repository_iam_member", f"{src.name}_{dst.name}")
        b.set("location", Expr(self.h[dst.id]["repo"] + ".location"))
        b.set("repository", Expr(self.h[dst.id]["repo"] + ".name"))
        b.set("role", "roles/artifactregistry.reader")
        b.set("member", member)
        self.effect(rel, "Artifact Registry reader")

    def wire_ingress(self, rel: Relation, src: Component, dst: Component) -> None:
        if dst.kind in ("compute.vm", "compute.autoscaling"):
            hd = self.h[dst.id]
            port = int(rel.props.get("port") or hd.get("port") or 80)
            self.firewall(f"allow_{dst.name}_{port}_internet", hd["network"], port, hd["tag"], source_ranges=["0.0.0.0/0"], why=f"{self.label(src)} to {self.label(dst)}")
            self.effect(rel, f"firewall open to the internet on port {port}")
        else:
            self.effect(rel, "public entry point")

    def _backend_for(self, owner: Component, dst: Component, rel: Relation) -> Optional[dict[str, Any]]:
        hd = self.h[dst.id]
        nm = f"{owner.name}_{dst.name}"
        if dst.kind == "storage.object":
            bb = self.m.resource("edge", "google_compute_backend_bucket", nm)
            bb.set("name", Expr(f'"${{var.name_prefix}}-{kebab(owner.label or owner.name, max_len=20)}-{kebab(dst.label or dst.name, max_len=20)}"'))
            bb.set("bucket_name", Expr(hd["bucket"] + ".name"))
            self._public_bucket(dst)
            return {"id": f"google_compute_backend_bucket.{bb.labels[1]}", "block": bb, "bucket": True, "path": rel.props.get("path")}
        bs = self.m.resource("edge", "google_compute_backend_service", nm)
        bs.set("name", Expr(f'"${{var.name_prefix}}-{kebab(owner.label or owner.name, max_len=20)}-{kebab(dst.label or dst.name, max_len=20)}"'))
        bs.set("load_balancing_scheme", "EXTERNAL_MANAGED")
        bs.set("protocol", "HTTP")
        if dst.kind in ("compute.vm", "compute.autoscaling"):
            port = int(rel.props.get("port") or hd.get("port") or 80)
            hc = self.m.resource("edge", "google_compute_health_check", nm)
            hc.set("name", Expr(f'"${{var.name_prefix}}-{kebab(dst.label or dst.name, max_len=30)}-hc"'))
            http = hc.block("http_health_check")
            http.set("port", port)
            http.set("request_path", dst.props.get("health_path") or "/")
            bs.set("port_name", "http")
            bs.set("health_checks", [Expr(f"google_compute_health_check.{hc.labels[1]}.id")])
            if dst.kind == "compute.vm":
                ig = self.m.resource("compute", "google_compute_instance_group", dst.name, dst)
                ig.set("name", self.res_name(dst))
                ig.set("zone", Expr(hd["instance"] + ".zone"))
                ig.set("instances", [Expr(hd["instance"] + ".self_link")])
                np = ig.block("named_port")
                np.set("name", "http")
                np.set("port", port)
                group = Expr(f"google_compute_instance_group.{ig.labels[1]}.self_link")
            else:
                group = Expr(hd["mig"] + ".instance_group")
            be = bs.block("backend")
            be.set("group", group)
            be.set("balancing_mode", "UTILIZATION")
            be.set("capacity_scaler", 1.0)
            self.firewall(f"allow_{dst.name}_{port}_health_checks", hd["network"], port, hd["tag"], source_ranges=HEALTH_CHECK_RANGES,
                          why="Google Cloud load balancer and health check ranges")
        elif dst.kind in ("compute.container_service", "compute.function"):
            neg = self.m.resource("edge", "google_compute_region_network_endpoint_group", nm)
            neg.set("name", Expr(f'"${{var.name_prefix}}-{kebab(dst.label or dst.name, max_len=30)}-neg"'))
            neg.set("network_endpoint_type", "SERVERLESS")
            neg.set("region", Expr("var.region"))
            if dst.kind == "compute.container_service":
                neg.block("cloud_run").set("service", Expr(hd["run"] + ".name"))
            else:
                neg.block("cloud_function").set("function", Expr(hd["function"] + ".name"))
                inv = self.m.resource("iam", "google_cloud_run_v2_service_iam_member", f"{dst.name}_public", dst)
                inv.set("name", Expr(hd["function"] + ".service_config[0].service"))
                inv.set("location", Expr("var.region"))
                inv.set("role", "roles/run.invoker")
                inv.set("member", "allUsers")
            bs.block("backend").set("group", Expr(f"google_compute_region_network_endpoint_group.{neg.labels[1]}.id"))
        else:
            self.m.sections["edge"].remove(bs)
            return None
        return {"id": f"google_compute_backend_service.{bs.labels[1]}", "block": bs, "bucket": False, "path": rel.props.get("path")}

    def _public_bucket(self, c: Component) -> None:
        hb = self.h[c.id]
        if hb.get("public"):
            return
        hb["public"] = True
        b: Block = hb["block"]
        for item in b.body:
            if getattr(item, "name", None) == "public_access_prevention":
                item.value = "inherited"
        m = self.m.resource("iam", "google_storage_bucket_iam_member", f"{c.name}_public_read")
        m.set("bucket", Expr(hb["bucket"] + ".name"))
        m.set("role", "roles/storage.objectViewer")
        m.set("member", "allUsers")
        self.warn("public-bucket", f'"{self.label(c)}" is served by a load balancer or CDN, so its objects become publicly readable', c)

    def wire_routes(self, rel: Relation, src: Component, dst: Component) -> None:
        if src.kind == "edge.api_gateway":
            return self._api_route(rel, src, dst)
        backend = self._backend_for(src, dst, rel)
        if backend is None:
            return self.unwired(rel, f"a load balancer cannot route to {dst.kind}")
        self.lb_backends[src.id].append(backend)
        self.effect(rel, f"load balancer backend {backend['id']}")

    def wire_origin(self, rel: Relation, src: Component, dst: Component) -> None:
        if dst.kind == "edge.load_balancer":
            self.effect(rel, f"Cloud CDN enabled on {self.label(dst)}")
            return
        if src.id not in self.lb_backends:
            return self.unwired(rel, "CDN has no load balancer to attach to")
        backend = self._backend_for(src, dst, rel)
        if backend is None:
            return self.unwired(rel, f"Cloud CDN cannot serve {dst.kind}")
        self.lb_backends[src.id].append(backend)
        self.effect(rel, "Cloud CDN backend bucket")

    def _api_route(self, rel: Relation, api: Component, dst: Component) -> None:
        ha = self.h[api.id]
        hd = self.h[dst.id]
        if dst.kind == "compute.container_service":
            address = Expr(hd["run"] + ".uri")
            run_name, location = Expr(hd["run"] + ".name"), Expr("var.region")
        elif dst.kind == "compute.function":
            address = Expr(hd["function"] + ".url")
            run_name, location = Expr(hd["function"] + ".service_config[0].service"), Expr("var.region")
        else:
            return self.unwired(rel, "API Gateway routes only to Cloud Run services and functions here")
        path = rel.props.get("path") or f"/{kebab(dst.label or dst.name)}"
        path = path.rstrip("*").rstrip("/") or "/"
        ha["paths"][path] = address
        inv = self.m.resource("iam", "google_cloud_run_v2_service_iam_member", f"{api.name}_{dst.name}")
        inv.set("name", run_name)
        inv.set("location", location)
        inv.set("role", "roles/run.invoker")
        inv.set("member", Expr(f'"serviceAccount:${{{ha["sa"]}.email}}"'))
        self.effect(rel, f"API path {path}")

    def wire_triggers(self, rel: Relation, src: Component, dst: Component) -> None:
        hd = self.h[dst.id]
        fn: Block = hd["fn_block"]
        if any(isinstance(b, Block) and b.type == "event_trigger" for b in fn.body):
            return self.unwired(rel, "a Cloud Function has one event trigger")
        member = self._member(dst)
        sa = hd.get("sa")
        if src.kind in ("messaging.topic", "messaging.queue") and "topic" in self.h[src.id]:
            et = fn.block("event_trigger")
            et.set("trigger_region", Expr("var.region"))
            et.set("event_type", "google.cloud.pubsub.topic.v1.messagePublished")
            et.set("pubsub_topic", Expr(self.h[src.id]["topic"] + ".id"))
            et.set("retry_policy", "RETRY_POLICY_RETRY")
            et.set("service_account_email", Expr(sa + ".email"))
            if src.kind == "messaging.queue":
                self.h[src.id]["consumed_by_function"] = True
        elif src.kind == "storage.object":
            et = fn.block("event_trigger")
            et.set("trigger_region", Expr("var.region"))
            et.set("event_type", "google.cloud.storage.object.v1.finalized")
            et.set("retry_policy", "RETRY_POLICY_RETRY")
            et.set("service_account_email", Expr(sa + ".email"))
            ef = et.block("event_filters")
            ef.set("attribute", "bucket")
            ef.set("value", Expr(self.h[src.id]["bucket"] + ".name"))
            gcs, new = self.m.data("iam", "google_storage_project_service_account", "gcs")
            if new:
                gcs.set("project", Expr("var.project_id"))
            if not self.m.has("google_project_iam_member", "gcs_pubsub_publisher"):
                pb = self.m.resource("iam", "google_project_iam_member", "gcs_pubsub_publisher")
                pb.set("project", Expr("var.project_id"))
                pb.set("role", "roles/pubsub.publisher")
                pb.set("member", Expr('"serviceAccount:${data.google_storage_project_service_account.gcs.email_address}"'))
            reader = self.m.resource("iam", "google_storage_bucket_iam_member", f"{dst.name}_{src.name}_events")
            reader.set("bucket", Expr(self.h[src.id]["bucket"] + ".name"))
            reader.set("role", "roles/storage.objectViewer")
            reader.set("member", member)
        else:
            return self.unwired(rel, f"{src.kind} cannot trigger a Cloud Function here")
        self._project_role(dst, "roles/eventarc.eventReceiver", member)
        inv = self.m.resource("iam", "google_cloud_run_v2_service_iam_member", f"{dst.name}_{src.name}_invoker")
        inv.set("name", Expr(hd["function"] + ".service_config[0].service"))
        inv.set("location", Expr("var.region"))
        inv.set("role", "roles/run.invoker")
        inv.set("member", member)
        fn.set("depends_on", [self.api(s) for s in ("cloudfunctions.googleapis.com", "cloudbuild.googleapis.com", "run.googleapis.com", "artifactregistry.googleapis.com", "eventarc.googleapis.com")])
        self.effect(rel, "Eventarc trigger")

    def wire_subscribes(self, rel: Relation, src: Component, dst: Component) -> None:
        if "topic" not in self.h[dst.id]:
            return self.unwired(rel, "Cloud Tasks queues cannot subscribe to a topic")
        self.h[dst.id]["sub_topic"] = self.h[src.id]["topic"]
        self.effect(rel, f"{self.label(dst)} subscription reads from {self.label(src)}")

    def wire_encrypts(self, rel: Relation, src: Component, dst: Component) -> None:
        key = Expr(self.h[dst.id]["key"] + ".id")
        number = self._project()
        if src.kind == "storage.object":
            self.h[src.id]["block"].block("encryption").set("default_kms_key_name", key)
            gcs, new = self.m.data("iam", "google_storage_project_service_account", "gcs")
            if new:
                gcs.set("project", Expr("var.project_id"))
            agent = Expr('"serviceAccount:${data.google_storage_project_service_account.gcs.email_address}"')
        elif src.kind in ("messaging.topic", "messaging.queue") and "topic" in self.h[src.id]:
            self.h[src.id]["block"].set("kms_key_name", key)
            agent = Expr(f'"serviceAccount:service-${{{number.text}}}@gcp-sa-pubsub.iam.gserviceaccount.com"')
        else:
            return self.unwired(rel, f"customer managed keys for {src.kind} are not generated for Google Cloud")
        name = f"{dst.name}_{src.name}_agent"
        g = self.m.resource("security", "google_kms_crypto_key_iam_member", name)
        g.set("crypto_key_id", key)
        g.set("role", "roles/cloudkms.cryptoKeyEncrypterDecrypter")
        g.set("member", agent)
        blk: Block = self.h[src.id]["block"]
        deps = next((i for i in blk.body if getattr(i, "name", None) == "depends_on"), None)
        if deps is not None:
            deps.value = list(deps.value) + [Expr(f"google_kms_crypto_key_iam_member.{g.labels[1]}")]
        else:
            blk.set("depends_on", [Expr(f"google_kms_crypto_key_iam_member.{g.labels[1]}")])
        self.effect(rel, f"encrypted with {self.label(dst)}")

    def wire_alias(self, rel: Relation, src: Component, dst: Component) -> None:
        hz = self.h[src.id]
        domain = _domain_in(rel.label)
        if dst.kind in ("edge.load_balancer", "edge.cdn") and "address" in self.h[dst.id]:
            value = Expr(self.h[dst.id]["address"] + ".address")
        elif dst.kind == "edge.cdn" and self.h[dst.id].get("merged_into"):
            value = Expr(self.h[self.h[dst.id]["merged_into"]].get("address", "") + ".address") if self.h[self.h[dst.id]["merged_into"]].get("address") else None
        elif dst.kind == "compute.vm" and self.h[dst.id].get("public"):
            value = Expr(self.h[dst.id]["instance"] + ".network_interface[0].access_config[0].nat_ip")
        else:
            value = None
        if value is None:
            hz.setdefault("pending", []).append((rel, dst))
            return
        self._record(src, dst, rel, value, domain)

    def _record(self, zone: Component, dst: Component, rel: Relation, value: Expr, domain: Optional[str]) -> None:
        hz = self.h[zone.id]
        rec = self.m.resource("edge", "google_dns_record_set", f"{zone.name}_{dst.name}")
        if domain:
            rec.set("name", domain.rstrip(".") + ".")
        elif hz["records"] == 0:
            rec.set("name", Expr(hz["zone"] + ".dns_name"))
        else:
            rec.set("name", Expr(f'"{kebab(dst.label or dst.name)}.${{{hz["zone"]}.dns_name}}"'))
        hz["records"] += 1
        rec.set("managed_zone", Expr(hz["zone"] + ".name"))
        rec.set("type", "A")
        rec.set("ttl", 300)
        rec.set("rrdatas", [value])
        self.effect(rel, "Cloud DNS A record")

    # ----------------------------------------------------------------- finish

    def finish(self) -> None:
        for c in self.of("edge.load_balancer", "edge.cdn"):
            if c.id in self.lb_backends:
                self._build_lb(c)
        for c in self.of("edge.dns"):
            for rel, dst in self.h[c.id].get("pending", []):
                target = dst
                if dst.kind == "edge.cdn" and self.h[dst.id].get("merged_into"):
                    target = self.arch.get(self.h[dst.id]["merged_into"])
                addr = self.h[target.id].get("address")
                if addr:
                    self._record(c, dst, rel, Expr(addr + ".address"), _domain_in(rel.label))
                else:
                    self.unwired(rel, f"{self.label(dst)} has no public address to point at")
        for c in self.of("messaging.queue"):
            h = self.h[c.id]
            if "topic" not in h or h.get("consumed_by_function") and not h.get("readers"):
                continue
            sub = self.m.resource("messaging", "google_pubsub_subscription", c.name, c)
            sub.set("name", self.res_name(c))
            sub.set("topic", Expr(h["sub_topic"] + ".id"))
            sub.set("ack_deadline_seconds", 60)
            sub.set("message_retention_duration", "604800s")
            sub.block("expiration_policy").set("ttl", "")
            for src, member in h.get("readers", []):
                b = self.m.resource("iam", "google_pubsub_subscription_iam_member", f"{src.name}_{c.name}_subscriber")
                b.set("subscription", Expr(f"google_pubsub_subscription.{sub.labels[1]}.name"))
                b.set("role", "roles/pubsub.subscriber")
                b.set("member", member)
        for c in self.of("edge.api_gateway"):
            self._build_api(c)
        for c in self.of("compute.function"):
            h = self.h[c.id]
            if "env" in h and not h["env"]:
                sc: Block = h["service_config"]
                sc.body = [i for i in sc.body if getattr(i, "name", None) != "environment_variables"]

    def _build_lb(self, c: Component) -> None:
        backends = self.lb_backends.get(c.id, [])
        if not backends:
            if c.kind == "edge.load_balancer":
                self.warn("lb-without-targets", f'"{self.label(c)}" has no backends, so no load balancer was generated', c)
            return
        cdn = self.h[c.id].get("cdn")
        for b in backends:
            blk: Block = b["block"]
            if cdn:
                blk.set("enable_cdn", True)
                if not b["bucket"]:
                    cp = blk.block("cdn_policy")
                    cp.set("cache_mode", "CACHE_ALL_STATIC")
                    cp.set("signed_url_cache_max_age_sec", 3600)
        addr = self.m.resource("edge", "google_compute_global_address", c.name, c)
        addr.set("name", self.res_name(c))
        defaults = [b for b in backends if not b["path"]] or [backends[0]]
        um = self.m.resource("edge", "google_compute_url_map", c.name, c)
        um.set("name", self.res_name(c))
        um.set("default_service", Expr(defaults[0]["id"] + ".id"))
        ruled = [b for b in backends if b["path"] and b is not defaults[0]]
        extra_defaults = [b for b in defaults[1:]]
        for b in extra_defaults:
            self.warn("lb-path", f'"{self.label(c)}" has several backends without a path on the connector. Only the first is the default, so add paths like /api/* to the others', c)
        if ruled:
            hr = um.block("host_rule")
            hr.set("hosts", ["*"])
            hr.set("path_matcher", "paths")
            pm = um.block("path_matcher")
            pm.set("name", "paths")
            pm.set("default_service", Expr(defaults[0]["id"] + ".id"))
            for b in ruled:
                pr = pm.block("path_rule")
                pr.set("paths", [b["path"]])
                pr.set("service", Expr(b["id"] + ".id"))
        proxy = self.m.resource("edge", "google_compute_target_http_proxy", c.name, c)
        proxy.set("name", self.res_name(c))
        proxy.set("url_map", Expr(f"google_compute_url_map.{um.labels[1]}.id"))
        fr = self.m.resource("edge", "google_compute_global_forwarding_rule", c.name, c)
        fr.set("name", self.res_name(c))
        fr.set("target", Expr(f"google_compute_target_http_proxy.{proxy.labels[1]}.id"))
        fr.set("port_range", "80")
        fr.set("ip_address", Expr(f"google_compute_global_address.{addr.labels[1]}.id"))
        fr.set("load_balancing_scheme", "EXTERNAL_MANAGED")
        fr.set("ip_protocol", "TCP")
        self.h[c.id]["address"] = f"google_compute_global_address.{addr.labels[1]}"
        self.info("http-only", f'"{self.label(c)}" listens on HTTP port 80. Add a managed certificate and HTTPS proxy for production', c)
        self.m.output(f"{c.name}_ip", Expr(f"google_compute_global_address.{addr.labels[1]}.address"), f"Public IP of {self.label(c)}.")

    def _build_api(self, c: Component) -> None:
        ha = self.h[c.id]
        if not ha.get("paths"):
            self.warn("api-without-routes", f'"{self.label(c)}" has no backends, so no API config was generated', c)
            return
        paths: dict[str, Any] = {}
        for path, address in sorted(ha["paths"].items()):
            op = snake(path, fallback="root")
            backend = {"address": address, "path_translation": "APPEND_PATH_TO_ADDRESS"}
            paths[path] = {
                "get": {"operationId": f"get_{op}", "x-google-backend": backend, "responses": {"200": {"description": "OK"}}},
                "post": {"operationId": f"post_{op}", "x-google-backend": backend, "responses": {"200": {"description": "OK"}}},
            }
        spec = {"swagger": "2.0", "info": {"title": self.label(c), "version": "1.0.0"}, "schemes": ["https"], "produces": ["application/json"], "paths": paths}
        cfg = self.m.resource("edge", "google_api_gateway_api_config", c.name, c)
        cfg.set("provider", Expr("google-beta"))
        cfg.set("api", Expr(ha["api"] + ".api_id"))
        cfg.set("api_config_id_prefix", template(Expr("var.name_prefix"), "-"))
        doc = cfg.block("openapi_documents").block("document")
        doc.set("path", "openapi.json")
        doc.set("contents", Expr("base64encode(jsonencode(local." + c.name + "_openapi))"))
        gc = cfg.block("gateway_config").block("backend_config")
        gc.set("google_service_account", Expr(ha["sa"] + ".email"))
        cfg.block("lifecycle").set("create_before_destroy", True)
        self.m.locals[f"{c.name}_openapi"] = spec
        gw = self.m.resource("edge", "google_api_gateway_gateway", c.name, c)
        gw.set("provider", Expr("google-beta"))
        gw.set("api_config", Expr(f"google_api_gateway_api_config.{cfg.labels[1]}.id"))
        gw.set("gateway_id", self.res_name(c))
        gw.set("region", Expr("var.region"))
        self.info("api-spec", f'"{self.label(c)}" gets an OpenAPI 2.0 spec with GET and POST on each path. Edit local.{c.name}_openapi to match your API', c)
        self.m.output(f"{c.name}_hostname", Expr(f"google_api_gateway_gateway.{gw.labels[1]}.default_hostname"), f"Hostname of {self.label(c)}.")


def _domain_in(text: str) -> Optional[str]:
    m = re.search(r"\b((?:[a-z0-9-]+\.)+[a-z]{2,})\b", (text or "").lower())
    if not m:
        return None
    candidate = m.group(1)
    if re.fullmatch(r"[a-z]+\d*\.(?:nano|micro|small|medium|large|xlarge|\d+xlarge|metal)", candidate):
        return None
    return candidate


_ = jsonencode
