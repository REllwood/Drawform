"""AWS generator (hashicorp/aws).

Defaults favour safe, working infrastructure: private networking, encryption
at rest, no public buckets, IMDSv2, managed database passwords held in Secrets
Manager, and least-privilege IAM built from the diagram's connectors.
"""

from __future__ import annotations

import re
from typing import Any, Optional

from .. import cidr as cidrlib
from ..hcl import Attr, Block, Expr, jsonencode, template
from ..ir import Component, Relation
from ..naming import kebab, snake
from .base import BaseGenerator
from .stubs import function_stub

AWS_VERSION = "~> 6.0"
ARCHIVE_VERSION = "~> 2.4"
DB_PORTS = {"postgres": 5432, "mysql": 3306, "mariadb": 3306, "sqlserver": 1433, "aurora-postgresql": 5432, "aurora-mysql": 3306}
RUNTIMES = {
    "python": "python3.12",
    "python3": "python3.12",
    "node": "nodejs22.x",
    "nodejs": "nodejs22.x",
    "javascript": "nodejs22.x",
    "typescript": "nodejs22.x",
    "java": "java21",
    "dotnet": "dotnet8",
    "go": "provided.al2023",
    "rust": "provided.al2023",
}


def _arm(size: str) -> bool:
    """Graviton sizes have a "g" after the generation digit: t4g, m7gd, c7gn."""
    parts = size.split(".")
    family = parts[1] if parts[0] in ("db", "cache") and len(parts) > 2 else parts[0]
    m = re.match(r"^[a-z]+\d+([a-z-]*)$", family)
    return bool(m) and "g" in m.group(1)


class AwsGenerator(BaseGenerator):
    cloud = "aws"

    # ------------------------------------------------------------------ setup

    def setup(self) -> None:
        m = self.m
        m.require("aws", "hashicorp/aws", self.settings.provider_versions.get("aws", AWS_VERSION))
        regions = sorted({c.props["region"] for c in self.comps if c.props.get("region")})
        region = self.settings.region or (regions[0] if regions else "us-east-1")
        if len(regions) > 1 and not self.settings.region:
            self.warn("multiple-regions", f"The diagram shows several AWS regions ({', '.join(regions)}). Everything is generated in {region}")
        m.variable("region", "string", "AWS region to deploy into.", region)
        m.variable("name_prefix", "string", "Prefix for resource names.", self.settings.name_prefix,
                   validation=("can(regex(\"^[a-z][a-z0-9-]{1,20}$\", var.name_prefix))", "Use 2 to 21 lowercase letters, digits or hyphens, starting with a letter."))
        m.variable("deletion_protection", "bool", "Protect databases from accidental deletion.", True)
        m.variable("tags", "map(string)", "Tags added to every resource.", {})
        provider = Block("provider", ["aws"])
        provider.set("region", Expr("var.region"))
        dt = provider.block("default_tags")
        dt.set("tags", Expr('merge({ Project = var.name_prefix, ManagedBy = "terraform" }, var.tags)'))
        m.provider_blocks.append(provider)
        self.vpc_alloc = cidrlib.vpc_ranges(
            cidrlib.parse(c.props.get("cidr")) for c in self.of("network.vpc")
        )
        self.policies: dict[str, list[dict[str, Any]]] = {}
        self.principal_roles: dict[str, Expr] = {}
        self.bucket_policies: dict[str, list[dict[str, Any]]] = {}
        self.bucket_notifications: dict[str, list[tuple[Component, Relation]]] = {}
        self.queue_policies: dict[str, list[dict[str, Any]]] = {}
        self.lb_targets: dict[str, list[dict[str, Any]]] = {}
        self.implicit_vpc: Optional[Component] = None
        self.key_services: dict[str, set[str]] = {}

    def _azs(self) -> Expr:
        block, new = self.m.data("network", "aws_availability_zones", "available")
        if new:
            block.set("state", "available")
        return Expr("data.aws_availability_zones.available.names")

    # ---------------------------------------------------------------- network

    def build_network_vpc(self, c: Component) -> None:
        net = cidrlib.parse(c.props.get("cidr")) or self.vpc_alloc.next()
        vpc = self.m.resource("network", "aws_vpc", c.name, c)
        vpc.set("cidr_block", str(net))
        vpc.set("enable_dns_support", True)
        vpc.set("enable_dns_hostnames", True)
        vpc.set("tags", {"Name": self.res_name(c)})
        self.h[c.id].update(
            vpc=f"aws_vpc.{c.name}",
            net=net,
            alloc=cidrlib.Allocator(net, max(net.prefixlen + 4, 24) if net.prefixlen <= 20 else net.prefixlen + 2),
            az_counter={True: 0, False: 0},
            subnets=[],
        )
        for sub in self.arch.children(c, ["network.subnet"]):
            explicit = cidrlib.parse(sub.props.get("cidr"))
            if explicit:
                self.h[c.id]["alloc"].reserve(explicit)
        for sub in self.arch.descendants(c, ["network.subnet"]):
            explicit = cidrlib.parse(sub.props.get("cidr"))
            if explicit:
                self.h[c.id]["alloc"].reserve(explicit)

    def _vpc_of(self, c: Component) -> Optional[Component]:
        vpc = self.arch.ancestor(c, ["network.vpc"])
        if vpc is not None:
            return vpc
        vpcs = self.of("network.vpc")
        if self.implicit_vpc is not None:
            vpcs = vpcs + [self.implicit_vpc]
        if len(vpcs) == 1:
            return vpcs[0]
        if len(vpcs) > 1:
            self.warn("ambiguous-vpc", f'"{self.label(c)}" is not inside a VPC and the diagram has several, so it was placed in "{self.label(vpcs[0])}"', c)
            return vpcs[0]
        return self._implicit_vpc(c)

    def _implicit_vpc(self, reason: Component, with_subnets: bool = True) -> Component:
        if self.implicit_vpc is None:
            vpc = Component(id="__aws_vpc__", kind="network.vpc", label="main", cloud="aws", name="main")
            while self.m.has("aws_vpc", vpc.name) or any(c.name == vpc.name for c in self.comps):
                vpc.name += "_vpc"
            self.implicit_vpc = vpc
            self.build_network_vpc(vpc)
            if not with_subnets:
                self.info("implicit-network", f'"{self.label(reason)}" is not inside a VPC and none is drawn, so a VPC was added', reason)
                return vpc
            self.info("implicit-network", f'"{self.label(reason)}" needs a VPC and none is drawn, so a VPC with public and private subnets in two availability zones was added', reason)
            for public in (True, False):
                for i in range(2):
                    self._add_subnet(vpc, public, f"{'public' if public else 'private'}_{chr(97 + i)}", None)
        return self.implicit_vpc

    def _add_subnet(self, vpc: Component, public: bool, name: str, c: Optional[Component], az: Optional[Any] = None, net=None) -> dict[str, Any]:
        hv = self.h[vpc.id]
        net = net or hv["alloc"].next()
        if az is None:
            az = hv["az_counter"][public]
            hv["az_counter"][public] += 1
        sn = self.m.resource("network", "aws_subnet", name, c)
        sn.set("vpc_id", Expr(hv["vpc"] + ".id"))
        sn.set("cidr_block", str(net))
        if isinstance(az, int):
            sn.set("availability_zone", Expr(f"{self._azs().text}[{az}]"))
        else:
            sn.set("availability_zone", az)
        if public:
            sn.set("map_public_ip_on_launch", False)
        label = (c.label if c else None) or name.replace("_", " ")
        sn.set("tags", {"Name": template(Expr("var.name_prefix"), "-" + kebab(label)), "Tier": "public" if public else "private"})
        info = {"subnet": f"aws_subnet.{sn.labels[1]}", "public": public, "az": az, "vpc": vpc.id, "component": c}
        hv["subnets"].append(info)
        if public:
            self._igw(vpc)
            self._public_route(vpc, info)
        return info

    def build_network_subnet(self, c: Component) -> None:
        vpc = self.arch.ancestor(c, ["network.vpc"])
        if vpc is None:
            vpc = self._vpc_of(c) if (self.of("network.vpc") or self.implicit_vpc) else self._implicit_vpc(c, with_subnets=False)
        public = c.flag("public", False) or c.props.get("role") == "public"
        az: Any = None
        if c.props.get("zone"):
            az = c.props["zone"]
        elif c.props.get("zone_of"):
            zone_comp = self.arch.get(c.props["zone_of"])
            az = self._zone_index(zone_comp, vpc)
        self.h[c.id] = self._add_subnet(vpc, public, c.name, c, az=az, net=cidrlib.parse(c.props.get("cidr")))

    def _zone_index(self, zone: Optional[Component], vpc: Component) -> int:
        if zone is None:
            return 0
        text = (zone.label or "").strip().lower()
        letter = text[-1:] if text else ""
        if letter in "abcdef" and letter and (len(text) == 1 or not text[-2].isalpha()):
            return "abcdef".index(letter)
        if letter.isdigit() and 1 <= int(letter) <= 6:
            return int(letter) - 1
        zones = [z for z in self.of("scope.zone") if vpc.id in z.containers or not z.containers]
        zones.sort(key=lambda z: z.order)
        return zones.index(zone) if zone in zones else 0

    def _igw(self, vpc: Component) -> str:
        hv = self.h[vpc.id]
        if "igw" not in hv:
            drawn = next((g for g in self.of("network.internet_gateway") if self._vpc_of_quiet(g) is vpc), None)
            name = drawn.name if drawn else vpc.name
            igw = self.m.resource("network", "aws_internet_gateway", name, drawn)
            igw.set("vpc_id", Expr(hv["vpc"] + ".id"))
            igw.set("tags", {"Name": template(Expr("var.name_prefix"), "-" + kebab(vpc.label or vpc.name) + "-igw")})
            hv["igw"] = f"aws_internet_gateway.{igw.labels[1]}"
            if drawn:
                self.h[drawn.id]["done"] = True
            rt = self.m.resource("network", "aws_route_table", f"{vpc.name}_public")
            rt.set("vpc_id", Expr(hv["vpc"] + ".id"))
            r = rt.block("route")
            r.set("cidr_block", "0.0.0.0/0")
            r.set("gateway_id", Expr(hv["igw"] + ".id"))
            rt.set("tags", {"Name": template(Expr("var.name_prefix"), "-" + kebab(vpc.label or vpc.name) + "-public")})
            hv["public_rt"] = f"aws_route_table.{rt.labels[1]}"
        return hv["igw"]

    def _vpc_of_quiet(self, c: Component) -> Optional[Component]:
        vpc = self.arch.ancestor(c, ["network.vpc"])
        if vpc is not None:
            return vpc
        vpcs = self.of("network.vpc") or ([self.implicit_vpc] if self.implicit_vpc else [])
        return vpcs[0] if len(vpcs) == 1 else None

    def _public_route(self, vpc: Component, info: dict[str, Any]) -> None:
        hv = self.h[vpc.id]
        name = info["subnet"].split(".", 1)[1]
        assoc = self.m.resource("network", "aws_route_table_association", name)
        assoc.set("subnet_id", Expr(info["subnet"] + ".id"))
        assoc.set("route_table_id", Expr(hv["public_rt"] + ".id"))

    def build_network_internet_gateway(self, c: Component) -> None:
        if self.h[c.id].get("done"):
            return
        vpc = self._vpc_of(c)
        self._igw(vpc)
        self.m.addresses[c.id].append(self.h[vpc.id]["igw"])

    def build_network_nat_gateway(self, c: Component) -> None:
        vpc = self._vpc_of(c)
        hv = self.h[vpc.id]
        subnet = self.arch.ancestor(c, ["network.subnet"])
        sub_info = self.h[subnet.id] if subnet is not None and self.h[subnet.id].get("public") else None
        if sub_info is None:
            publics = [s for s in hv["subnets"] if s["public"]]
            if not publics:
                sub_info = self._add_subnet(vpc, True, f"{c.name}_public", None)
                self.info("implicit-subnet", f'"{self.label(c)}" needs a public subnet, so one was added', c)
            else:
                sub_info = publics[0]
        eip = self.m.resource("network", "aws_eip", c.name, c)
        eip.set("domain", "vpc")
        eip.set("tags", {"Name": self.res_name(c)})
        nat = self.m.resource("network", "aws_nat_gateway", c.name, c)
        nat.set("allocation_id", Expr(f"aws_eip.{eip.labels[1]}.id"))
        nat.set("subnet_id", Expr(sub_info["subnet"] + ".id"))
        nat.set("tags", {"Name": self.res_name(c)})
        nat.set("depends_on", [Expr(self._igw(vpc))])
        hv.setdefault("nats", []).append({"nat": f"aws_nat_gateway.{nat.labels[1]}", "az": sub_info["az"]})

    def _private_routes(self) -> None:
        vpcs = self.of("network.vpc") + ([self.implicit_vpc] if self.implicit_vpc else [])
        for vpc in vpcs:
            hv = self.h[vpc.id]
            nats = hv.get("nats", [])
            privates = [s for s in hv["subnets"] if not s["public"]]
            if not privates:
                continue
            if not nats:
                needs = [c for c in self.comps if c.kind in ("compute.container_service", "compute.kubernetes", "compute.autoscaling") and self._vpc_of_quiet(c) is vpc]
                for c in needs:
                    self.warn(
                        "no-egress",
                        f'"{self.label(c)}" runs in private subnets with no NAT gateway, so it cannot pull images or reach AWS APIs. Draw a NAT gateway or add VPC endpoints',
                        c,
                    )
                continue
            tables: dict[str, str] = {}
            for nat in nats:
                rt = self.m.resource("network", "aws_route_table", f"{nat['nat'].split('.', 1)[1]}_private")
                rt.set("vpc_id", Expr(hv["vpc"] + ".id"))
                r = rt.block("route")
                r.set("cidr_block", "0.0.0.0/0")
                r.set("nat_gateway_id", Expr(nat["nat"] + ".id"))
                rt.set("tags", {"Name": template(Expr("var.name_prefix"), "-" + kebab(nat["nat"].split(".", 1)[1]) + "-private")})
                tables[str(nat["az"])] = f"aws_route_table.{rt.labels[1]}"
            default = next(iter(tables.values()))
            for s in privates:
                table = tables.get(str(s["az"]), default)
                assoc = self.m.resource("network", "aws_route_table_association", s["subnet"].split(".", 1)[1])
                assoc.set("subnet_id", Expr(s["subnet"] + ".id"))
                assoc.set("route_table_id", Expr(table + ".id"))

    def build_network_security_group(self, c: Component) -> None:
        vpc = self._vpc_of(c)
        self.h[c.id]["sg"] = self._sg(c.name, c, vpc, c)

    def _sg(self, name: str, c: Component, vpc: Component, owner: Optional[Component]) -> str:
        sg = self.m.resource("network", "aws_security_group", name, owner)
        sg.set("name", template(Expr("var.name_prefix"), "-" + kebab(c.label or c.name)))
        sg.set("description", f"Traffic rules for {self.label(c)}"[:255])
        sg.set("vpc_id", Expr(self.h[vpc.id]["vpc"] + ".id"))
        sg.set("tags", {"Name": self.res_name(c)})
        addr = f"aws_security_group.{sg.labels[1]}"
        eg = self.m.resource("network", "aws_vpc_security_group_egress_rule", f"{sg.labels[1]}_all")
        eg.set("security_group_id", Expr(addr + ".id"))
        eg.set("description", "All outbound traffic")
        eg.set("ip_protocol", "-1")
        eg.set("cidr_ipv4", "0.0.0.0/0")
        return addr

    def sg_of(self, c: Component) -> str:
        drawn = self.arch.ancestor(c, ["network.security_group"])
        if drawn is not None and drawn.cloud == "aws":
            return self.h[drawn.id]["sg"]
        if "own_sg" not in self.h[c.id]:
            self.h[c.id]["own_sg"] = self._sg(c.name, c, self._vpc_of(c), c)
        return self.h[c.id]["own_sg"]

    def allow(self, target: Component, port: int, source_sg: Optional[str] = None, cidr: Optional[str] = None, why: str = "") -> str:
        dst = self.h[target.id].get("ingress_sg") or self.sg_of(target)
        src_name = source_sg.split(".", 1)[1] if source_sg else ("internet" if cidr == "0.0.0.0/0" else "vpc")
        name = f"{dst.split('.', 1)[1]}_from_{src_name}_{port}"
        if self.m.has("aws_vpc_security_group_ingress_rule", name):
            return f"aws_vpc_security_group_ingress_rule.{name}"
        rule = self.m.resource("network", "aws_vpc_security_group_ingress_rule", name)
        rule.set("security_group_id", Expr(dst + ".id"))
        rule.set("description", why[:255] or f"Port {port}")
        rule.set("ip_protocol", "tcp")
        rule.set("from_port", port)
        rule.set("to_port", port)
        if source_sg:
            rule.set("referenced_security_group_id", Expr(source_sg + ".id"))
        else:
            rule.set("cidr_ipv4", cidr or "0.0.0.0/0")
        return f"aws_vpc_security_group_ingress_rule.{name}"

    def subnet_of(self, c: Component, public: Optional[bool] = None) -> dict[str, Any]:
        sub = self.arch.ancestor(c, ["network.subnet"])
        if sub is not None and sub.cloud == "aws" and "subnet" in self.h[sub.id]:
            return self.h[sub.id]
        vpc = self._vpc_of(c)
        subnets = self.h[vpc.id]["subnets"]
        want_public = bool(public)
        for s in subnets:
            if s["public"] == want_public:
                return s
        if subnets and public is None:
            return subnets[0]
        info = self._add_subnet(vpc, want_public, f"{vpc.name}_{'public' if want_public else 'private'}_{chr(97 + len(subnets))}", None)
        self.info("implicit-subnet", f'"{self.label(c)}" needs a {"public" if want_public else "private"} subnet, so one was added', c)
        return info

    def subnet_set(self, c: Component, public: bool, members: Optional[list[Component]] = None) -> list[Expr]:
        """Subnets for a resource that must span two availability zones."""
        vpc = self._vpc_of(c)
        chosen: list[dict[str, Any]] = []
        for member in members or [c]:
            sub = self.arch.ancestor(member, ["network.subnet"])
            if sub is not None and "subnet" in self.h[sub.id] and self.h[sub.id] not in chosen:
                chosen.append(self.h[sub.id])
        same_kind = [s for s in self.h[vpc.id]["subnets"] if s["public"] == public]
        if chosen:
            # Prefer siblings of the drawn subnet: "Data subnet A" pairs with "Data subnet B".
            stems = {_stem(s) for s in chosen}
            same_kind = [s for _, s in sorted(enumerate(same_kind), key=lambda p: (_stem(p[1]) not in stems, p[0]))]
        else:
            chosen = list(same_kind)
        azs = {str(s["az"]) for s in chosen}
        for s in same_kind:
            if len(azs) >= 2:
                break
            if str(s["az"]) not in azs:
                chosen.append(s)
                azs.add(str(s["az"]))
        if len(azs) < 2:
            used = {s["az"] for s in chosen if isinstance(s["az"], int)}
            next_az = next(i for i in range(6) if i not in used)
            info = self._add_subnet(vpc, public, f"{c.name}_{'public' if public else 'private'}_secondary", None, az=next_az)
            chosen.append(info)
            self.warn(
                "added-subnet",
                f'"{self.label(c)}" must span two availability zones but the diagram shows one, so a second {"public" if public else "private"} subnet was added',
                c,
            )
        return [Expr(s["subnet"] + ".id") for s in chosen]

    # --------------------------------------------------------------- security

    def build_security_kms(self, c: Component) -> None:
        key = self.m.resource("security", "aws_kms_key", c.name, c)
        key.set("description", f"{self.label(c)} ({self.settings.name_prefix})")
        key.set("enable_key_rotation", True)
        key.set("deletion_window_in_days", 30)
        alias = self.m.resource("security", "aws_kms_alias", c.name, c)
        alias.set("name", template("alias/", Expr("var.name_prefix"), "-" + kebab(c.label or c.name)))
        alias.set("target_key_id", Expr(f"aws_kms_key.{key.labels[1]}.key_id"))
        self.h[c.id].update(arn=Expr(f"aws_kms_key.{key.labels[1]}.arn"), block=key)

    def build_security_secret(self, c: Component) -> None:
        s = self.m.resource("security", "aws_secretsmanager_secret", c.name, c)
        s.set("name", template(Expr("var.name_prefix"), "/" + kebab(c.label or c.name)))
        s.set("description", f"{self.label(c)}. Set the value outside Terraform.")
        s.set("recovery_window_in_days", 7)
        self.h[c.id].update(arn=Expr(f"aws_secretsmanager_secret.{s.labels[1]}.arn"), block=s, kms_attr="kms_key_id")
        self.m.output(f"{c.name}_secret_arn", Expr(f"aws_secretsmanager_secret.{s.labels[1]}.arn"), f"ARN of the {self.label(c)} secret.")

    # ------------------------------------------------------------------- data

    def build_storage_object(self, c: Component) -> None:
        b = self.m.resource("data", "aws_s3_bucket", c.name, c)
        b.set("bucket_prefix", template(Expr("var.name_prefix"), "-" + kebab(c.label or c.name, max_len=30) + "-"))
        b.set("force_destroy", False)
        addr = f"aws_s3_bucket.{b.labels[1]}"
        pab = self.m.resource("data", "aws_s3_bucket_public_access_block", c.name, c)
        self.h[c.id]["pab"] = f"aws_s3_bucket_public_access_block.{pab.labels[1]}"
        pab.set("bucket", Expr(addr + ".id"))
        for attr in ("block_public_acls", "block_public_policy", "ignore_public_acls", "restrict_public_buckets"):
            pab.set(attr, True)
        own = self.m.resource("data", "aws_s3_bucket_ownership_controls", c.name, c)
        own.set("bucket", Expr(addr + ".id"))
        own.block("rule").set("object_ownership", "BucketOwnerEnforced")
        ver = self.m.resource("data", "aws_s3_bucket_versioning", c.name, c)
        ver.set("bucket", Expr(addr + ".id"))
        ver.block("versioning_configuration").set("status", "Enabled")
        enc = self.m.resource("data", "aws_s3_bucket_server_side_encryption_configuration", c.name, c)
        enc.set("bucket", Expr(addr + ".id"))
        rule = enc.block("rule")
        default = rule.block("apply_server_side_encryption_by_default")
        default.set("sse_algorithm", "AES256")
        self.h[c.id].update(bucket=addr, arn=Expr(addr + ".arn"), sse=default, sse_rule=rule)
        self.m.output(f"{c.name}_bucket", Expr(addr + ".id"), f"Name of the {self.label(c)} bucket.")

    def build_database_nosql(self, c: Component) -> None:
        t = self.m.resource("data", "aws_dynamodb_table", c.name, c)
        t.set("name", self.res_name(c))
        t.set("billing_mode", "PAY_PER_REQUEST")
        hash_key = c.props.get("hash_key") or "pk"
        t.set("hash_key", hash_key)
        t.set("deletion_protection_enabled", Expr("var.deletion_protection"))
        a = t.block("attribute")
        a.set("name", hash_key)
        a.set("type", "S")
        t.block("point_in_time_recovery").set("enabled", True)
        sse = t.block("server_side_encryption")
        sse.set("enabled", True)
        addr = f"aws_dynamodb_table.{t.labels[1]}"
        self.h[c.id].update(arn=Expr(addr + ".arn"), table=addr, sse=sse)
        self.m.output(f"{c.name}_table", Expr(addr + ".name"), f"Name of the {self.label(c)} table.")

    def build_messaging_topic(self, c: Component) -> None:
        fifo = c.flag("fifo")
        t = self.m.resource("messaging", "aws_sns_topic", c.name, c)
        t.set("name", template(Expr("var.name_prefix"), "-" + kebab(c.label or c.name) + (".fifo" if fifo else "")))
        if fifo:
            t.set("fifo_topic", True)
        t.set("kms_master_key_id", "alias/aws/sns")
        addr = f"aws_sns_topic.{t.labels[1]}"
        self.h[c.id].update(arn=Expr(addr + ".arn"), topic=addr, block=t, kms_attr="kms_master_key_id")
        self.m.output(f"{c.name}_topic_arn", Expr(addr + ".arn"), f"ARN of the {self.label(c)} topic.")

    def build_messaging_queue(self, c: Component) -> None:
        fifo = c.flag("fifo")
        q = self.m.resource("messaging", "aws_sqs_queue", c.name, c)
        q.set("name", template(Expr("var.name_prefix"), "-" + kebab(c.label or c.name) + (".fifo" if fifo else "")))
        if fifo:
            q.set("fifo_queue", True)
        q.set("message_retention_seconds", 345600)
        q.set("visibility_timeout_seconds", 30)
        q.set("sqs_managed_sse_enabled", True)
        addr = f"aws_sqs_queue.{q.labels[1]}"
        self.h[c.id].update(arn=Expr(addr + ".arn"), queue=addr, block=q, kms_attr="kms_master_key_id")
        self.m.output(f"{c.name}_queue_url", Expr(addr + ".url"), f"URL of the {self.label(c)} queue.")

    def build_devops_container_registry(self, c: Component) -> None:
        r = self.m.resource("compute", "aws_ecr_repository", c.name, c)
        r.set("name", self.res_name(c))
        r.set("image_tag_mutability", "MUTABLE")
        r.set("force_delete", False)
        r.block("image_scanning_configuration").set("scan_on_push", True)
        r.block("encryption_configuration").set("encryption_type", "AES256")
        addr = f"aws_ecr_repository.{r.labels[1]}"
        self.h[c.id].update(repo=addr, arn=Expr(addr + ".arn"), url=Expr(addr + ".repository_url"))
        self.m.output(f"{c.name}_repository_url", Expr(addr + ".repository_url"), f"URL of the {self.label(c)} repository.")

    def _engine(self, c: Component) -> str:
        engine = (c.props.get("engine") or "postgres").lower()
        if engine in ("postgresql", "pg"):
            engine = "postgres"
        if engine in ("mssql", "sql server"):
            engine = "sqlserver"
        return engine

    def build_database_sql(self, c: Component) -> None:
        engine = self._engine(c)
        if engine not in DB_PORTS and not (c.variant == "aurora" or engine.startswith("aurora")):
            return self.skip(c, "unsupported-engine", f'"{self.label(c)}" uses engine "{engine}", which RDS does not offer here. Set shape data engine to postgres, mysql, mariadb or sqlserver')
        vpc = self._vpc_of(c)
        subnets = self.subnet_set(c, public=False)
        sg = self.sg_of(c)
        group = self.m.resource("data", "aws_db_subnet_group", c.name, c)
        group.set("name", self.res_name(c))
        group.set("subnet_ids", subnets)
        multi_az = c.flag("multi_az")
        if c.variant == "aurora" or engine.startswith("aurora"):
            engine = "aurora-mysql" if engine in ("mysql", "aurora-mysql") else "aurora-postgresql"
            cl = self.m.resource("data", "aws_rds_cluster", c.name, c)
            cl.set("cluster_identifier", self.res_name(c))
            cl.set("engine", engine)
            cl.set("engine_version", c.props.get("engine_version"))
            cl.set("database_name", snake(c.label or c.name, fallback="app")[:60])
            cl.set("master_username", "dbadmin")
            cl.set("manage_master_user_password", True)
            cl.set("db_subnet_group_name", Expr(f"aws_db_subnet_group.{group.labels[1]}.name"))
            cl.set("vpc_security_group_ids", [Expr(sg + ".id")])
            cl.set("storage_encrypted", True)
            cl.set("backup_retention_period", 7)
            cl.set("deletion_protection", Expr("var.deletion_protection"))
            cl.set("skip_final_snapshot", False)
            cl.set("final_snapshot_identifier", template(Expr("var.name_prefix"), "-" + kebab(c.label or c.name) + "-final"))
            caddr = f"aws_rds_cluster.{cl.labels[1]}"
            inst = self.m.resource("data", "aws_rds_cluster_instance", c.name, c)
            inst.set("count", 2 if multi_az else 1)
            inst.set("identifier", Expr(f'"${{var.name_prefix}}-{kebab(c.label or c.name)}-${{count.index}}"'))
            inst.set("cluster_identifier", Expr(caddr + ".id"))
            inst.set("instance_class", c.props.get("size") or "db.t4g.medium")
            inst.set("engine", Expr(caddr + ".engine"))
            inst.set("engine_version", Expr(caddr + ".engine_version"))
            self.h[c.id].update(endpoint=Expr(caddr + ".endpoint"), port=DB_PORTS[engine], block=cl, kms_attr="kms_key_id",
                                secret=Expr(caddr + ".master_user_secret[0].secret_arn"))
            self.m.output(f"{c.name}_endpoint", Expr(caddr + ".endpoint"), f"Writer endpoint of {self.label(c)}.")
            return
        if engine not in DB_PORTS:
            return self.skip(c, "unsupported-engine", f'"{self.label(c)}" uses engine "{engine}", which RDS does not offer here. Set shape data engine to postgres, mysql, mariadb or sqlserver')
        db = self.m.resource("data", "aws_db_instance", c.name, c)
        db.set("identifier", self.res_name(c))
        rds_engine = "sqlserver-ex" if engine == "sqlserver" else engine
        db.set("engine", rds_engine)
        db.set("engine_version", c.props.get("engine_version"))
        default_class = "db.t3.small" if engine == "sqlserver" else "db.t4g.micro"
        db.set("instance_class", c.props.get("size") or default_class)
        db.set("allocated_storage", c.int_prop("storage_gb", 20))
        db.set("storage_type", "gp3")
        db.set("storage_encrypted", True)
        if engine != "sqlserver":
            db.set("db_name", snake(c.label or c.name, fallback="app")[:60])
        else:
            db.set("license_model", "license-included")
        db.set("username", "dbadmin")
        db.set("manage_master_user_password", True)
        db.set("db_subnet_group_name", Expr(f"aws_db_subnet_group.{group.labels[1]}.name"))
        db.set("vpc_security_group_ids", [Expr(sg + ".id")])
        db.set("publicly_accessible", False)
        db.set("multi_az", multi_az if engine != "sqlserver" else False)
        db.set("backup_retention_period", 7)
        db.set("deletion_protection", Expr("var.deletion_protection"))
        db.set("skip_final_snapshot", False)
        db.set("final_snapshot_identifier", template(Expr("var.name_prefix"), "-" + kebab(c.label or c.name) + "-final"))
        addr = f"aws_db_instance.{db.labels[1]}"
        self.h[c.id].update(endpoint=Expr(addr + ".address"), port=DB_PORTS[engine], block=db, kms_attr="kms_key_id",
                            secret=Expr(addr + ".master_user_secret[0].secret_arn"))
        self.m.output(f"{c.name}_endpoint", Expr(addr + ".address"), f"Hostname of {self.label(c)}.")
        _ = vpc

    def build_database_cache(self, c: Component) -> None:
        subnets = self.subnet_set(c, public=False)
        sg = self.sg_of(c)
        group = self.m.resource("data", "aws_elasticache_subnet_group", c.name, c)
        group.set("name", self.res_name(c))
        group.set("subnet_ids", subnets)
        multi = c.flag("multi_az")
        rg = self.m.resource("data", "aws_elasticache_replication_group", c.name, c)
        rg.set("replication_group_id", self.res_name(c, max_len=30))
        rg.set("description", f"{self.label(c)}")
        rg.set("engine", "redis")
        rg.set("node_type", c.props.get("size") or "cache.t4g.micro")
        rg.set("num_cache_clusters", 2 if multi else 1)
        rg.set("automatic_failover_enabled", multi)
        rg.set("multi_az_enabled", multi)
        rg.set("port", 6379)
        rg.set("subnet_group_name", Expr(f"aws_elasticache_subnet_group.{group.labels[1]}.name"))
        rg.set("security_group_ids", [Expr(sg + ".id")])
        rg.set("at_rest_encryption_enabled", True)
        rg.set("transit_encryption_enabled", True)
        addr = f"aws_elasticache_replication_group.{rg.labels[1]}"
        self.h[c.id].update(endpoint=Expr(addr + ".primary_endpoint_address"), port=6379, block=rg)
        self.m.output(f"{c.name}_endpoint", Expr(addr + ".primary_endpoint_address"), f"Primary endpoint of {self.label(c)}.")

    # ---------------------------------------------------------------- compute

    def _ami(self, size: str) -> Expr:
        arch = "arm64" if _arm(size) else "x86_64"
        name = f"al2023_{arch}"
        block, new = self.m.data("compute", "aws_ami", name)
        if new:
            block.set("most_recent", True)
            block.set("owners", ["amazon"])
            f1 = block.block("filter")
            f1.set("name", "name")
            f1.set("values", [f"al2023-ami-2023.*-{arch}"])
            f2 = block.block("filter")
            f2.set("name", "architecture")
            f2.set("values", [arch])
        return Expr(f"data.aws_ami.{name}.id")

    def _role(self, c: Component, service: str, suffix: str = "", managed: tuple[str, ...] = ()) -> str:
        role, _ = self._role_with_attachments(c, service, suffix, managed)
        return role

    def _role_with_attachments(self, c: Component, service: str, suffix: str = "", managed: tuple[str, ...] = ()) -> tuple[str, list[Expr]]:
        name = c.name + (f"_{suffix}" if suffix else "")
        role = self.m.resource("iam", "aws_iam_role", name, c)
        role.set("name_prefix", template(Expr("substr(var.name_prefix, 0, 12)"), "-" + kebab(c.label or c.name, max_len=16) + "-"))
        role.set(
            "assume_role_policy",
            jsonencode(
                {
                    "Version": "2012-10-17",
                    "Statement": [
                        {"Effect": "Allow", "Principal": {"Service": service}, "Action": "sts:AssumeRole"}
                    ],
                }
            ),
        )
        addr = f"aws_iam_role.{role.labels[1]}"
        attachments = []
        for policy in managed:
            short = snake(re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", policy.rsplit("/", 1)[-1]))
            att = self.m.resource("iam", "aws_iam_role_policy_attachment", f"{role.labels[1]}_{short}")
            att.set("role", Expr(addr + ".name"))
            att.set("policy_arn", Expr(f'"arn:${{data.aws_partition.current.partition}}:iam::aws:policy/{policy}"'))
            attachments.append(Expr(f"aws_iam_role_policy_attachment.{att.labels[1]}"))
            self._partition()
        return addr, attachments

    def _partition(self) -> None:
        self.m.data("iam", "aws_partition", "current")

    def _instance_role(self, c: Component) -> tuple[str, str]:
        role = self._role(c, "ec2.amazonaws.com", managed=("AmazonSSMManagedInstanceCore",))
        prof = self.m.resource("iam", "aws_iam_instance_profile", c.name, c)
        prof.set("name_prefix", template(Expr("substr(var.name_prefix, 0, 12)"), "-" + kebab(c.label or c.name, max_len=16) + "-"))
        prof.set("role", Expr(role + ".name"))
        self.principal_roles[c.id] = Expr(role + ".name")
        return role, f"aws_iam_instance_profile.{prof.labels[1]}"

    def _public_ingress(self, c: Component) -> bool:
        return any(r.verb == "ingress" and r.target == c.id for r in self.relations)

    def build_compute_vm(self, c: Component) -> None:
        if c.props.get("absorbed_by"):
            return
        size = c.props.get("size") or "t3.micro"
        public = self._public_ingress(c)
        subnet = self.subnet_of(c, public=True if public else None)
        _, profile = self._instance_role(c)
        sg = self.sg_of(c)
        vm = self.m.resource("compute", "aws_instance", c.name, c)
        image = c.props.get("image")
        vm.set("ami", image if image and image.startswith("ami-") else self._ami(size))
        vm.set("instance_type", size)
        vm.set("subnet_id", Expr(subnet["subnet"] + ".id"))
        vm.set("vpc_security_group_ids", [Expr(sg + ".id")])
        vm.set("iam_instance_profile", Expr(profile + ".name"))
        if public and subnet["public"]:
            vm.set("associate_public_ip_address", True)
        elif public:
            self.warn("not-public", f'"{self.label(c)}" receives traffic from users but sits in a private subnet, so it gets no public IP', c)
        vm.block("metadata_options").set("http_tokens", "required")
        root = vm.block("root_block_device")
        root.set("volume_type", "gp3")
        root.set("encrypted", True)
        vm.set("tags", {"Name": self.res_name(c)})
        addr = f"aws_instance.{vm.labels[1]}"
        self.h[c.id].update(instance=addr, port=c.int_prop("port", 80), sg=sg)
        self.m.output(f"{c.name}_private_ip", Expr(addr + ".private_ip"), f"Private IP of {self.label(c)}.")

    def build_compute_autoscaling(self, c: Component) -> None:
        members = [m for m in self.of("compute.vm") if m.props.get("absorbed_by") == c.id]
        template_src = members[0] if members else c
        size = template_src.props.get("size") or c.props.get("size") or "t3.micro"
        _, profile = self._instance_role(c)
        sg = self.sg_of(c)
        lt = self.m.resource("compute", "aws_launch_template", c.name, c)
        lt.set("name_prefix", template(Expr("var.name_prefix"), "-" + kebab(c.label or c.name, max_len=30) + "-"))
        image = template_src.props.get("image")
        lt.set("image_id", image if image and image.startswith("ami-") else self._ami(size))
        lt.set("instance_type", size)
        lt.set("vpc_security_group_ids", [Expr(sg + ".id")])
        lt.block("iam_instance_profile").set("name", Expr(profile + ".name"))
        lt.block("metadata_options").set("http_tokens", "required")
        bdm = lt.block("block_device_mappings")
        bdm.set("device_name", "/dev/xvda")
        ebs = bdm.block("ebs")
        ebs.set("volume_size", c.int_prop("storage_gb", 20))
        ebs.set("volume_type", "gp3")
        ebs.set("encrypted", True)
        ts = lt.block("tag_specifications")
        ts.set("resource_type", "instance")
        ts.set("tags", {"Name": self.res_name(c)})
        subnets = self.subnet_set(c, public=False, members=members or [c]) if True else []
        n = max(len(members), 1)
        min_size = c.int_prop("min", n)
        max_size = max(c.int_prop("max", max(n * 2, 2)), min_size)
        asg = self.m.resource("compute", "aws_autoscaling_group", c.name, c)
        asg.set("name_prefix", template(Expr("var.name_prefix"), "-" + kebab(c.label or c.name, max_len=30) + "-"))
        asg.set("min_size", min_size)
        asg.set("max_size", max_size)
        asg.set("desired_capacity", c.int_prop("count", min_size))
        asg.set("vpc_zone_identifier", subnets)
        asg.set("health_check_type", "EC2")
        ltb = asg.block("launch_template")
        ltb.set("id", Expr(f"aws_launch_template.{lt.labels[1]}.id"))
        ltb.set("version", "$Latest")
        tag = asg.block("tag")
        tag.set("key", "Name")
        tag.set("value", self.res_name(c))
        tag.set("propagate_at_launch", True)
        port = template_src.int_prop("port", c.int_prop("port", 80))
        self.h[c.id].update(asg=asg, port=port, sg=sg)
        for m in members:
            self.h[m.id].update(self.h[c.id])

    def build_compute_kubernetes(self, c: Component) -> None:
        subnets = self.subnet_set(c, public=False)
        cluster_role, cluster_atts = self._role_with_attachments(c, "eks.amazonaws.com", "cluster", ("AmazonEKSClusterPolicy",))
        node_role, node_atts = self._role_with_attachments(c, "ec2.amazonaws.com", "nodes", ("AmazonEKSWorkerNodePolicy", "AmazonEKS_CNI_Policy", "AmazonEC2ContainerRegistryReadOnly"))
        self.principal_roles[c.id] = Expr(node_role + ".name")
        cl = self.m.resource("compute", "aws_eks_cluster", c.name, c)
        cl.set("name", self.res_name(c))
        cl.set("role_arn", Expr(cluster_role + ".arn"))
        cl.set("version", c.props.get("version"))
        vc = cl.block("vpc_config")
        vc.set("subnet_ids", subnets)
        vc.set("endpoint_private_access", True)
        vc.set("endpoint_public_access", True)
        ac = cl.block("access_config")
        ac.set("authentication_mode", "API")
        ac.set("bootstrap_cluster_creator_admin_permissions", True)
        cl.set("depends_on", cluster_atts)
        caddr = f"aws_eks_cluster.{cl.labels[1]}"
        ng = self.m.resource("compute", "aws_eks_node_group", c.name, c)
        ng.set("cluster_name", Expr(caddr + ".name"))
        ng.set("node_group_name", "default")
        ng.set("node_role_arn", Expr(node_role + ".arn"))
        ng.set("subnet_ids", subnets)
        ng.set("instance_types", [c.props.get("size") or "t3.medium"])
        count = c.int_prop("count", 2)
        sc = ng.block("scaling_config")
        sc.set("desired_size", count)
        sc.set("min_size", c.int_prop("min", min(count, 1)))
        sc.set("max_size", max(c.int_prop("max", count * 2), count))
        ng.block("update_config").set("max_unavailable", 1)
        ng.set("depends_on", node_atts)
        self.h[c.id].update(sg=f"{caddr}.vpc_config[0].cluster_security_group_id", sg_is_attr=True, port=c.int_prop("port", 443))
        self.m.output(f"{c.name}_cluster_name", Expr(caddr + ".name"), f"Name of the {self.label(c)} cluster.")

    def _ecs_cluster(self) -> str:
        if not self.m.has("aws_ecs_cluster", "main"):
            cl = self.m.resource("compute", "aws_ecs_cluster", "main")
            cl.set("name", template(Expr("var.name_prefix"), "-cluster"))
            s = cl.block("setting")
            s.set("name", "containerInsights")
            s.set("value", "enabled")
        return "aws_ecs_cluster.main"

    def build_compute_container_service(self, c: Component) -> None:
        cluster = self._ecs_cluster()
        public = self._public_ingress(c)
        subnet = self.subnet_of(c, public=True if public else False)
        sg = self.sg_of(c)
        exec_role = self._role(c, "ecs-tasks.amazonaws.com", "execution", ("service-role/AmazonECSTaskExecutionRolePolicy",))
        task_role = self._role(c, "ecs-tasks.amazonaws.com", "task")
        self.principal_roles[c.id] = Expr(task_role + ".name")
        log = self.m.resource("compute", "aws_cloudwatch_log_group", c.name, c)
        log.set("name", template("/ecs/", Expr("var.name_prefix"), "-" + kebab(c.label or c.name)))
        log.set("retention_in_days", 30)
        image = c.props.get("image")
        port = c.int_prop("port", 80)
        container: dict[str, Any] = {
            "name": kebab(c.label or c.name),
            "image": image or "public.ecr.aws/nginx/nginx:stable",
            "essential": True,
            "portMappings": [{"containerPort": port, "protocol": "tcp"}],
            "logConfiguration": {
                "logDriver": "awslogs",
                "options": {
                    "awslogs-group": Expr(f"aws_cloudwatch_log_group.{log.labels[1]}.name"),
                    "awslogs-region": Expr("var.region"),
                    "awslogs-stream-prefix": "ecs",
                },
            },
            "environment": [],
        }
        if not image:
            self.info("placeholder-image", f'"{self.label(c)}" runs a placeholder nginx image. Set shape data image=... or connect it to a container registry', c)
        td = self.m.resource("compute", "aws_ecs_task_definition", c.name, c)
        td.set("family", template(Expr("var.name_prefix"), "-" + kebab(c.label or c.name)))
        td.set("requires_compatibilities", ["FARGATE"])
        td.set("network_mode", "awsvpc")
        td.set("cpu", c.props.get("cpu") or "256")
        td.set("memory", c.props.get("memory") or "512")
        td.set("execution_role_arn", Expr(exec_role + ".arn"))
        td.set("task_role_arn", Expr(task_role + ".arn"))
        rp = td.block("runtime_platform")
        rp.set("operating_system_family", "LINUX")
        rp.set("cpu_architecture", "X86_64")
        svc = self.m.resource("compute", "aws_ecs_service", c.name, c)
        svc.set("name", self.res_name(c))
        svc.set("cluster", Expr(cluster + ".id"))
        svc.set("task_definition", Expr(f"aws_ecs_task_definition.{td.labels[1]}.arn"))
        svc.set("desired_count", c.int_prop("count", 2))
        svc.set("launch_type", "FARGATE")
        nc = svc.block("network_configuration")
        member_subnets = [Expr(subnet["subnet"] + ".id")]
        nc.set("subnets", member_subnets)
        nc.set("security_groups", [Expr(sg + ".id")])
        nc.set("assign_public_ip", bool(subnet["public"]))
        self.h[c.id].update(container=container, task_def=td, service=svc, port=port, sg=sg, exec_role=exec_role)

    def build_compute_function(self, c: Component) -> None:
        runtime_key = (c.props.get("runtime") or "python").lower()
        runtime = RUNTIMES.get(runtime_key, runtime_key)
        language = "python" if runtime.startswith("python") else "node" if runtime.startswith("nodejs") else None
        sub = self.arch.ancestor(c, ["network.subnet"])
        in_vpc = sub is not None and sub.cloud == "aws"
        managed = ["service-role/AWSLambdaBasicExecutionRole"]
        if in_vpc:
            managed.append("service-role/AWSLambdaVPCAccessExecutionRole")
        role = self._role(c, "lambda.amazonaws.com", managed=tuple(managed))
        self.principal_roles[c.id] = Expr(role + ".name")
        fname = template(Expr("var.name_prefix"), "-" + kebab(c.label or c.name, max_len=40))
        log = self.m.resource("compute", "aws_cloudwatch_log_group", c.name, c)
        log.set("name", template("/aws/lambda/", Expr("var.name_prefix"), "-" + kebab(c.label or c.name, max_len=40)))
        log.set("retention_in_days", 30)
        fn = self.m.resource("compute", "aws_lambda_function", c.name, c)
        fn.set("function_name", fname)
        fn.set("role", Expr(role + ".arn"))
        fn.set("runtime", runtime)
        if language:
            self.m.require("archive", "hashicorp/archive", self.settings.provider_versions.get("archive", ARCHIVE_VERSION))
            stub_dir = f"functions/{c.name}"
            for path, body in function_stub("aws", language, self.label(c)).items():
                self.m.extra_files[f"{stub_dir}/{path}"] = body
            arc, _ = self.m.data("compute", "archive_file", c.name)
            arc.set("type", "zip")
            arc.set("source_dir", Expr(f'"${{path.module}}/{stub_dir}"'))
            arc.set("output_path", Expr(f'"${{path.module}}/.build/{c.name}.zip"'))
            fn.set("handler", c.props.get("handler") or ("main.handler" if language == "python" else "index.handler"))
            fn.set("filename", Expr(f"data.archive_file.{c.name}.output_path"))
            fn.set("source_code_hash", Expr(f"data.archive_file.{c.name}.output_base64sha256"))
            self.info("function-stub", f'"{self.label(c)}" deploys a starter handler from {stub_dir}. Replace it with your code', c)
        else:
            var = self.m.variable(f"{c.name}_package", "string", f"Path to the deployment package (zip) for {self.label(c)}.", has_default=False)
            fn.set("handler", c.props.get("handler") or "bootstrap")
            fn.set("filename", var)
        fn.set("architectures", ["arm64"])
        fn.set("memory_size", c.int_prop("memory", 256))
        fn.set("timeout", 30)
        env = fn.block("environment")
        env_vars: dict[str, Any] = {}
        env.set("variables", env_vars)
        if in_vpc:
            sg = self.sg_of(c)
            vc = fn.block("vpc_config")
            vc.set("subnet_ids", [Expr(self.h[sub.id]["subnet"] + ".id")])
            vc.set("security_group_ids", [Expr(sg + ".id")])
            self.h[c.id]["sg"] = sg
        fn.set("depends_on", [Expr(f"aws_cloudwatch_log_group.{log.labels[1]}")])
        addr = f"aws_lambda_function.{fn.labels[1]}"
        self.h[c.id].update(function=addr, env=env_vars, env_block=env, fn_block=fn, in_vpc=in_vpc)
        self.m.output(f"{c.name}_function_name", Expr(addr + ".function_name"), f"Name of the {self.label(c)} function.")

    # ------------------------------------------------------------------- edge

    def build_edge_load_balancer(self, c: Component) -> None:
        network = c.variant == "network"
        if c.props.get("public"):
            public = c.flag("public")
        else:
            public = any(r.target == c.id and r.verb in ("ingress", "origin", "alias") for r in self.relations)
        subnets = self.subnet_set(c, public=public)
        sg = self.sg_of(c)
        lb = self.m.resource("edge", "aws_lb", c.name, c)
        lb.set("name", Expr(f'trimsuffix(substr("${{var.name_prefix}}-{kebab(c.label or c.name, max_len=24)}", 0, 32), "-")'))
        lb.set("load_balancer_type", "network" if network else "application")
        lb.set("internal", not public)
        lb.set("security_groups", [Expr(sg + ".id")])
        lb.set("subnets", subnets)
        if not network:
            lb.set("drop_invalid_header_fields", True)
        addr = f"aws_lb.{lb.labels[1]}"
        vpc = self._vpc_of(c)
        https = (
            any(r.props.get("protocol") == "https" for r in self.relations if r.target == c.id)
            or c.props.get("port") == "443"
            or c.props.get("protocol") == "https"
        )
        cdn_only = public and not c.props.get("public") and all(
            r.verb == "origin" for r in self.relations if r.target == c.id and r.verb in ("ingress", "origin", "alias")
        )
        mode = "cdn" if cdn_only and not network else "public" if public else "vpc"
        self.h[c.id].update(lb=addr, sg=sg, public=public, network=network, vpc=vpc, https=https and not network, mode=mode, link_sgs=[])
        self.lb_targets[c.id] = []
        self.m.output(f"{c.name}_dns_name", Expr(addr + ".dns_name"), f"DNS name of {self.label(c)}.")

    def build_edge_api_gateway(self, c: Component) -> None:
        api = self.m.resource("edge", "aws_apigatewayv2_api", c.name, c)
        api.set("name", self.res_name(c))
        api.set("protocol_type", "HTTP")
        addr = f"aws_apigatewayv2_api.{api.labels[1]}"
        stage = self.m.resource("edge", "aws_apigatewayv2_stage", c.name, c)
        stage.set("api_id", Expr(addr + ".id"))
        stage.set("name", "$default")
        stage.set("auto_deploy", True)
        self.h[c.id].update(api=addr, routes=set())
        self.m.output(f"{c.name}_url", Expr(addr + ".api_endpoint"), f"Invoke URL of {self.label(c)}.")

    def build_edge_cdn(self, c: Component) -> None:
        origins = [r for r in self.relations if r.source == c.id and r.verb == "origin"]
        if not origins:
            self.error("cdn-without-origin", f'"{self.label(c)}" has no origin. Connect it to a bucket or load balancer', c)
            return
        d = self.m.resource("edge", "aws_cloudfront_distribution", c.name, c)
        d.set("enabled", True)
        d.set("comment", f"{self.label(c)}"[:128])
        d.set("price_class", "PriceClass_100")
        d.set("is_ipv6_enabled", True)
        self.h[c.id].update(dist=d, addr=f"aws_cloudfront_distribution.{d.labels[1]}", origins=[], behaviours=[])
        self.m.output(f"{c.name}_domain_name", Expr(f"aws_cloudfront_distribution.{d.labels[1]}.domain_name"), f"Domain name of {self.label(c)}.")

    def build_edge_dns(self, c: Component) -> None:
        domain = c.props.get("domain") or _domain_in(c.label)
        z = self.m.resource("edge", "aws_route53_zone", c.name, c)
        if domain:
            z.set("name", domain)
        else:
            z.set("name", self.m.variable(f"{c.name}_domain", "string", f"Domain name for the {self.label(c)} hosted zone.", has_default=False))
        addr = f"aws_route53_zone.{z.labels[1]}"
        self.h[c.id].update(zone=addr, records=0)
        self.m.output(f"{c.name}_name_servers", Expr(addr + ".name_servers"), f"Name servers for {self.label(c)}.")

    # -------------------------------------------------------------- relations

    def _principal(self, c: Component) -> Optional[Expr]:
        return self.principal_roles.get(c.id)

    def _statement(self, principal: Component, actions: list[str], resources: list[Any], sid: str) -> None:
        self.policies.setdefault(principal.id, []).append(
            {"Sid": sid[:64], "Effect": "Allow", "Action": actions, "Resource": resources}
        )

    def _env(self, c: Component, key: str, value: Any) -> None:
        h = self.h[c.id]
        if "env" in h:
            h["env"][key] = value
        elif "container" in h:
            h["container"]["environment"].append({"name": key, "value": value})

    def wire_uses(self, rel: Relation, src: Component, dst: Component) -> None:
        access = rel.props.get("access", "readwrite")
        read, write = access in ("read", "readwrite"), access in ("write", "readwrite")
        hd = self.h[dst.id]
        sid = snake(f"{dst.name}_{access}").replace("_", " ").title().replace(" ", "")
        if self._principal(src) is None:
            self.unwired(rel, f'"{self.label(src)}" has no IAM role to grant')
            return
        if dst.kind == "storage.object":
            actions = (["s3:GetObject"] if read else []) + (["s3:PutObject", "s3:DeleteObject"] if write else [])
            self._statement(src, actions, [Expr(f"\"${{{hd['bucket']}.arn}}/*\"")], sid + "Objects")
            self._statement(src, ["s3:ListBucket"], [Expr(hd["bucket"] + ".arn")], sid + "List")
            self._env(src, self.env_name(dst, "BUCKET"), Expr(hd["bucket"] + ".id"))
        elif dst.kind == "database.nosql":
            actions = (["dynamodb:GetItem", "dynamodb:BatchGetItem", "dynamodb:Query", "dynamodb:Scan", "dynamodb:ConditionCheckItem"] if read else []) + (
                ["dynamodb:PutItem", "dynamodb:UpdateItem", "dynamodb:DeleteItem", "dynamodb:BatchWriteItem"] if write else [])
            self._statement(src, actions, [Expr(hd["table"] + ".arn"), Expr(f"\"${{{hd['table']}.arn}}/index/*\"")], sid)
            self._env(src, self.env_name(dst, "TABLE"), Expr(hd["table"] + ".name"))
        elif dst.kind == "messaging.queue":
            actions = (["sqs:ReceiveMessage", "sqs:DeleteMessage", "sqs:ChangeMessageVisibility"] if read else []) + (["sqs:SendMessage"] if write else [])
            self._statement(src, actions + ["sqs:GetQueueAttributes", "sqs:GetQueueUrl"], [Expr(hd["queue"] + ".arn")], sid)
            self._env(src, self.env_name(dst, "QUEUE_URL"), Expr(hd["queue"] + ".url"))
        elif dst.kind == "messaging.topic":
            self._statement(src, ["sns:Publish"], [Expr(hd["topic"] + ".arn")], sid)
            self._env(src, self.env_name(dst, "TOPIC_ARN"), Expr(hd["topic"] + ".arn"))
        elif dst.kind == "security.secret":
            self._statement(src, ["secretsmanager:GetSecretValue", "secretsmanager:DescribeSecret"], [hd["arn"]], sid)
            self._env(src, self.env_name(dst, "SECRET_ARN"), hd["arn"])
        elif dst.kind == "security.kms":
            self._statement(src, ["kms:Decrypt", "kms:Encrypt", "kms:GenerateDataKey*", "kms:DescribeKey"], [hd["arn"]], sid)
        else:
            self.unwired(rel, f"no access rule for {dst.kind}")
            return
        key = hd.get("cmk")
        if key is not None:
            self._statement(src, ["kms:Decrypt", "kms:GenerateDataKey*"], [key], sid + "Key")
        self.effect(rel, f"IAM: {self.label(src)} may {access} {self.label(dst)}")

    def wire_connects(self, rel: Relation, src: Component, dst: Component) -> None:
        port = int(rel.props.get("port") or self.h[dst.id].get("port") or 0)
        if src.kind == "compute.function" and not self.h[src.id].get("in_vpc"):
            self.warn(
                "unreachable",
                f'"{self.label(src)}" connects to "{self.label(dst)}" but is not drawn inside a subnet, so it cannot reach the private endpoint. Draw the function inside a private subnet',
                src,
            )
            self.unwired(rel, "the function is not in the VPC")
            return
        src_sg = self.h[src.id].get("sg") or self.sg_of(src)
        if self.h[src.id].get("sg_is_attr"):
            rule = self.m.resource("network", "aws_vpc_security_group_ingress_rule", f"{dst.name}_from_{src.name}_{port}")
            rule.set("security_group_id", Expr(self.sg_of(dst) + ".id"))
            rule.set("description", f"{self.label(src)} to {self.label(dst)}")
            rule.set("ip_protocol", "tcp")
            rule.set("from_port", port)
            rule.set("to_port", port)
            rule.set("referenced_security_group_id", Expr(src_sg))
        else:
            self.allow(dst, port, source_sg=src_sg, why=f"{self.label(src)} to {self.label(dst)}")
        endpoint = self.h[dst.id].get("endpoint")
        if endpoint is not None:
            self._env(src, self.env_name(dst, "HOST"), endpoint)
        secret = self.h[dst.id].get("secret")
        if secret is not None and self._principal(src) is not None:
            self._statement(src, ["secretsmanager:GetSecretValue"], [secret], snake(f"{dst.name}_credentials").replace("_", " ").title().replace(" ", ""))
            self._env(src, self.env_name(dst, "SECRET_ARN"), secret)
        self.effect(rel, f"security group: {self.label(src)} may reach {self.label(dst)} on port {port}")

    def wire_pulls(self, rel: Relation, src: Component, dst: Component) -> None:
        h = self.h[src.id]
        if "container" in h and dst.kind == "devops.container_registry":
            if not src.props.get("image"):
                h["container"]["image"] = Expr(f'"${{{self.h[dst.id]["repo"]}.repository_url}}:latest"')
            self.effect(rel, "task pulls its image from the repository (execution role has ECR read access)")
        elif src.kind == "compute.kubernetes":
            self.effect(rel, "EKS nodes can pull from ECR (AmazonEC2ContainerRegistryReadOnly)")
        elif self._principal(src) is not None:
            self._statement(src, ["ecr:GetAuthorizationToken"], ["*"], "EcrAuth")
            self._statement(src, ["ecr:BatchGetImage", "ecr:GetDownloadUrlForLayer", "ecr:BatchCheckLayerAvailability"], [self.h[dst.id]["arn"]], snake(dst.name + "_pull").title().replace("_", ""))
            self.effect(rel, f"IAM: {self.label(src)} may pull images")
        else:
            self.unwired(rel, "no principal to grant")

    def wire_ingress(self, rel: Relation, src: Component, dst: Component) -> None:
        if dst.kind in ("compute.vm", "compute.autoscaling", "compute.container_service"):
            port = int(rel.props.get("port") or self.h[dst.id].get("port") or 80)
            self.allow(dst, port, cidr="0.0.0.0/0", why=f"{self.label(src)} to {self.label(dst)}")
            self.effect(rel, f"security group open to the internet on port {port}")
        elif dst.kind == "compute.function":
            url = self.m.resource("compute", "aws_lambda_function_url", dst.name, dst)
            url.set("function_name", Expr(self.h[dst.id]["function"] + ".function_name"))
            url.set("authorization_type", "AWS_IAM")
            self.m.output(f"{dst.name}_url", Expr(f"aws_lambda_function_url.{url.labels[1]}.function_url"), f"Function URL of {self.label(dst)}.")
            self.warn("iam-auth", f'"{self.label(dst)}" gets a function URL that requires IAM auth. Put an API gateway in front for public access', dst)
            self.effect(rel, "Lambda function URL (IAM auth)")
        else:
            self.effect(rel, "public entry point")

    def _target_group(self, lb: Component, target: Component, ttype: str, port: int, rel: Relation) -> str:
        hl = self.h[lb.id]
        tg = self.m.resource("edge", "aws_lb_target_group", f"{lb.name}_{target.name}", target)
        tg.set("name", Expr(f'trimsuffix(substr("${{var.name_prefix}}-{kebab(lb.label or lb.name, max_len=12)}-{kebab(target.label or target.name, max_len=16)}", 0, 32), "-")'))
        tg.set("target_type", ttype)
        if ttype != "lambda":
            tg.set("port", port)
            tg.set("protocol", "TCP" if hl["network"] else "HTTP")
            tg.set("vpc_id", Expr(self.h[hl["vpc"].id]["vpc"] + ".id"))
            hc = tg.block("health_check")
            if hl["network"]:
                hc.set("protocol", "TCP")
            else:
                hc.set("path", target.props.get("health_path") or "/")
                hc.set("matcher", "200-399")
        addr = f"aws_lb_target_group.{tg.labels[1]}"
        self.lb_targets[lb.id].append({"tg": addr, "path": rel.props.get("path"), "port": port, "target": target})
        return addr

    def wire_routes(self, rel: Relation, src: Component, dst: Component) -> None:
        if src.kind == "edge.api_gateway":
            return self._api_route(rel, src, dst)
        hl = self.h[src.id]
        port = int(rel.props.get("port") or self.h[dst.id].get("port") or 80)
        if dst.kind == "compute.vm":
            tg = self._target_group(src, dst, "instance", port, rel)
            att = self.m.resource("edge", "aws_lb_target_group_attachment", f"{src.name}_{dst.name}")
            att.set("target_group_arn", Expr(tg + ".arn"))
            att.set("target_id", Expr(self.h[dst.id]["instance"] + ".id"))
            att.set("port", port)
        elif dst.kind == "compute.autoscaling":
            tg = self._target_group(src, dst, "instance", port, rel)
            asg: Block = self.h[dst.id]["asg"]
            existing = next((a for a in asg.body if getattr(a, "name", None) == "target_group_arns"), None)
            if existing is None:
                asg.set("target_group_arns", [Expr(tg + ".arn")])
            else:
                existing.value.append(Expr(tg + ".arn"))
            for item in asg.body:
                if getattr(item, "name", None) == "health_check_type":
                    item.value = "ELB"
        elif dst.kind == "compute.container_service":
            tg = self._target_group(src, dst, "ip", port, rel)
            svc: Block = self.h[dst.id]["service"]
            lbb = svc.block("load_balancer")
            lbb.set("target_group_arn", Expr(tg + ".arn"))
            lbb.set("container_name", self.h[dst.id]["container"]["name"])
            lbb.set("container_port", port)
            self.h[src.id].setdefault("ecs_services", []).append(svc)
        elif dst.kind == "compute.function":
            if hl["network"]:
                return self.unwired(rel, "a network load balancer cannot target a Lambda function")
            tg = self._target_group(src, dst, "lambda", port, rel)
            perm = self.m.resource("edge", "aws_lambda_permission", f"{src.name}_{dst.name}")
            perm.set("statement_id", "AllowExecutionFromALB")
            perm.set("action", "lambda:InvokeFunction")
            perm.set("function_name", Expr(self.h[dst.id]["function"] + ".function_name"))
            perm.set("principal", "elasticloadbalancing.amazonaws.com")
            perm.set("source_arn", Expr(tg + ".arn"))
            att = self.m.resource("edge", "aws_lb_target_group_attachment", f"{src.name}_{dst.name}")
            att.set("target_group_arn", Expr(tg + ".arn"))
            att.set("target_id", Expr(self.h[dst.id]["function"] + ".arn"))
            att.set("depends_on", [Expr(f"aws_lambda_permission.{perm.labels[1]}")])
            self.effect(rel, "Lambda target group with invoke permission")
            return
        else:
            return self.unwired(rel, f"a load balancer cannot route to {dst.kind} on AWS")
        if dst.kind != "compute.function":
            self.allow(dst, port, source_sg=hl["sg"], why=f"{self.label(src)} to {self.label(dst)}")
        self.effect(rel, f"target group on port {port}")

    def _api_route(self, rel: Relation, api: Component, dst: Component) -> None:
        ha = self.h[api.id]
        path = rel.props.get("path")
        if path:
            p = path.rstrip("*").rstrip("/") or ""
            route_key = f"ANY {p}/{{proxy+}}" if path.endswith("*") else f"ANY {path}"
        elif "$default" not in ha["routes"]:
            route_key = "$default"
        else:
            route_key = f"ANY /{kebab(dst.label or dst.name)}/{{proxy+}}"
            self.warn("route-path", f'"{self.label(api)}" routes to several targets without paths, so "{self.label(dst)}" got {route_key}. Put the path on the connector label', api)
        if route_key in ha["routes"]:
            return self.unwired(rel, f"route {route_key} is already used")
        ha["routes"].add(route_key)
        integ = self.m.resource("edge", "aws_apigatewayv2_integration", f"{api.name}_{dst.name}")
        integ.set("api_id", Expr(ha["api"] + ".id"))
        if dst.kind == "compute.function":
            integ.set("integration_type", "AWS_PROXY")
            integ.set("integration_uri", Expr(self.h[dst.id]["function"] + ".invoke_arn"))
            integ.set("payload_format_version", "2.0")
            perm = self.m.resource("edge", "aws_lambda_permission", f"{api.name}_{dst.name}")
            perm.set("statement_id", "AllowExecutionFromAPIGateway")
            perm.set("action", "lambda:InvokeFunction")
            perm.set("function_name", Expr(self.h[dst.id]["function"] + ".function_name"))
            perm.set("principal", "apigateway.amazonaws.com")
            perm.set("source_arn", Expr(f'"${{{ha["api"]}.execution_arn}}/*/*"'))
        elif dst.kind == "edge.load_balancer":
            hl = self.h[dst.id]
            listener = hl.get("listener_addr")
            if listener is None:
                hl["listener_addr"] = listener = f"aws_lb_listener.{dst.name}_http"
            integ.set("integration_type", "HTTP_PROXY")
            integ.set("integration_method", "ANY")
            if hl["public"]:
                integ.set("integration_uri", Expr(f'"http://${{{hl["lb"]}.dns_name}}"'))
            else:
                link = self._vpc_link(api, dst)
                integ.set("connection_type", "VPC_LINK")
                integ.set("connection_id", Expr(link + ".id"))
                integ.set("integration_uri", Expr(listener + ".arn"))
        else:
            self.m.sections["edge"].remove(integ)
            return self.unwired(rel, "HTTP APIs reach containers through a load balancer. Route the API to a load balancer in front of the service")
        route = self.m.resource("edge", "aws_apigatewayv2_route", f"{api.name}_{dst.name}")
        route.set("api_id", Expr(ha["api"] + ".id"))
        route.set("route_key", route_key)
        route.set("target", Expr(f'"integrations/${{aws_apigatewayv2_integration.{integ.labels[1]}.id}}"'))
        self.effect(rel, f"API route {route_key}")

    def _vpc_link(self, api: Component, lb: Component) -> str:
        ha = self.h[api.id]
        if "vpc_link" in ha:
            return ha["vpc_link"]
        vpc = self._vpc_of(lb)
        sg = self._sg(f"{api.name}_vpc_link", api, vpc, None)
        link = self.m.resource("edge", "aws_apigatewayv2_vpc_link", api.name, api)
        link.set("name", self.res_name(api))
        link.set("subnet_ids", self.subnet_set(lb, public=False))
        link.set("security_group_ids", [Expr(sg + ".id")])
        ha["vpc_link"] = f"aws_apigatewayv2_vpc_link.{link.labels[1]}"
        self.h[lb.id]["link_sgs"].append((sg, api))
        return ha["vpc_link"]

    def wire_triggers(self, rel: Relation, src: Component, dst: Component) -> None:
        fn = self.h[dst.id].get("function")
        if src.kind == "messaging.queue":
            esm = self.m.resource("messaging", "aws_lambda_event_source_mapping", f"{src.name}_{dst.name}")
            esm.set("event_source_arn", Expr(self.h[src.id]["queue"] + ".arn"))
            esm.set("function_name", Expr(fn + ".arn"))
            esm.set("batch_size", 10)
            self._statement(dst, ["sqs:ReceiveMessage", "sqs:DeleteMessage", "sqs:GetQueueAttributes", "sqs:ChangeMessageVisibility"],
                            [Expr(self.h[src.id]["queue"] + ".arn")], snake(src.name + "_consume").title().replace("_", ""))
            for item in self.h[src.id]["block"].body:
                if getattr(item, "name", None) == "visibility_timeout_seconds":
                    item.value = 180
            if self.h[src.id].get("cmk") is not None:
                self._statement(dst, ["kms:Decrypt"], [self.h[src.id]["cmk"]], snake(src.name + "_key").title().replace("_", ""))
            self.effect(rel, "event source mapping, visibility timeout raised to 180s")
        elif src.kind == "messaging.topic":
            perm = self.m.resource("messaging", "aws_lambda_permission", f"{src.name}_{dst.name}")
            perm.set("statement_id", "AllowExecutionFromSNS")
            perm.set("action", "lambda:InvokeFunction")
            perm.set("function_name", Expr(fn + ".function_name"))
            perm.set("principal", "sns.amazonaws.com")
            perm.set("source_arn", Expr(self.h[src.id]["topic"] + ".arn"))
            sub = self.m.resource("messaging", "aws_sns_topic_subscription", f"{src.name}_{dst.name}")
            sub.set("topic_arn", Expr(self.h[src.id]["topic"] + ".arn"))
            sub.set("protocol", "lambda")
            sub.set("endpoint", Expr(fn + ".arn"))
            self.effect(rel, "SNS subscription with invoke permission")
        elif src.kind == "storage.object":
            perm = self.m.resource("data", "aws_lambda_permission", f"{src.name}_{dst.name}")
            perm.set("statement_id", "AllowExecutionFromS3")
            perm.set("action", "lambda:InvokeFunction")
            perm.set("function_name", Expr(fn + ".function_name"))
            perm.set("principal", "s3.amazonaws.com")
            perm.set("source_arn", Expr(self.h[src.id]["bucket"] + ".arn"))
            self.bucket_notifications.setdefault(src.id, []).append((dst, rel))
            self.h[f"perm:{src.id}:{dst.id}"]["addr"] = f"aws_lambda_permission.{perm.labels[1]}"
            self._statement(dst, ["s3:GetObject"], [Expr(f"\"${{{self.h[src.id]['bucket']}.arn}}/*\"")], snake(src.name + "_read").title().replace("_", ""))
            self.effect(rel, "S3 event notification on object created")

    def wire_subscribes(self, rel: Relation, src: Component, dst: Component) -> None:
        sub = self.m.resource("messaging", "aws_sns_topic_subscription", f"{src.name}_{dst.name}")
        sub.set("topic_arn", Expr(self.h[src.id]["topic"] + ".arn"))
        sub.set("protocol", "sqs")
        sub.set("endpoint", Expr(self.h[dst.id]["queue"] + ".arn"))
        sub.set("raw_message_delivery", True)
        if self.h[dst.id].get("cmk_comp"):
            # SNS must be able to use the queue's customer managed key.
            self.key_services.setdefault(self.h[dst.id]["cmk_comp"], set()).add("sns.amazonaws.com")
        self.queue_policies.setdefault(dst.id, []).append(
            {
                "Sid": snake(f"{src.name}_send").title().replace("_", ""),
                "Effect": "Allow",
                "Principal": {"Service": "sns.amazonaws.com"},
                "Action": "sqs:SendMessage",
                "Resource": Expr(self.h[dst.id]["queue"] + ".arn"),
                "Condition": {"ArnEquals": {"aws:SourceArn": Expr(self.h[src.id]["topic"] + ".arn")}},
            }
        )
        self.effect(rel, "SNS to SQS subscription and queue policy")

    def wire_encrypts(self, rel: Relation, src: Component, dst: Component) -> None:
        key = self.h[dst.id]["arn"]
        hs = self.h[src.id]
        if src.kind == "storage.object":
            sse: Block = hs["sse"]
            sse.body = [i for i in sse.body if getattr(i, "name", None) != "sse_algorithm"]
            sse.set("sse_algorithm", "aws:kms")
            sse.set("kms_master_key_id", key)
            hs["sse_rule"].set("bucket_key_enabled", True)
        elif src.kind == "database.nosql":
            hs["sse"].set("kms_key_arn", key)
        elif src.kind == "messaging.queue":
            blk: Block = hs["block"]
            blk.body = [i for i in blk.body if getattr(i, "name", None) != "sqs_managed_sse_enabled"]
            blk.set("kms_master_key_id", Expr(f"aws_kms_key.{dst.name}.id"))
        elif src.kind == "messaging.topic":
            blk = hs["block"]
            blk.body = [i for i in blk.body if getattr(i, "name", None) != "kms_master_key_id"]
            blk.set("kms_master_key_id", Expr(f"aws_kms_key.{dst.name}.id"))
        elif src.kind in ("database.sql", "security.secret"):
            hs["block"].set("kms_key_id", key)
        else:
            return self.unwired(rel, f"{src.kind} cannot use a customer managed key here")
        hs["cmk"] = key
        hs["cmk_comp"] = dst.id
        self.effect(rel, f"encrypted with {self.label(dst)}")

    def wire_origin(self, rel: Relation, src: Component, dst: Component) -> None:
        hc = self.h[src.id]
        if "dist" not in hc:
            return
        d: Block = hc["dist"]
        origin_id = dst.name
        o = Block("origin")
        if dst.kind == "storage.object":
            oac = self.m.resource("edge", "aws_cloudfront_origin_access_control", f"{src.name}_{dst.name}")
            oac.set("name", Expr(f'substr("${{var.name_prefix}}-{kebab(dst.label or dst.name)}", 0, 64)'))
            oac.set("origin_access_control_origin_type", "s3")
            oac.set("signing_behavior", "always")
            oac.set("signing_protocol", "sigv4")
            o.set("domain_name", Expr(self.h[dst.id]["bucket"] + ".bucket_regional_domain_name"))
            o.set("origin_id", origin_id)
            o.set("origin_access_control_id", Expr(f"aws_cloudfront_origin_access_control.{oac.labels[1]}.id"))
            self.bucket_policies.setdefault(dst.id, []).append(
                {
                    "Sid": "AllowCloudFront" + snake(src.name).title().replace("_", ""),
                    "Effect": "Allow",
                    "Principal": {"Service": "cloudfront.amazonaws.com"},
                    "Action": "s3:GetObject",
                    "Resource": Expr(f"\"${{{self.h[dst.id]['bucket']}.arn}}/*\""),
                    "Condition": {"StringEquals": {"AWS:SourceArn": Expr(hc["addr"] + ".arn")}},
                }
            )
            cache = self._managed_policy("aws_cloudfront_cache_policy", "caching_optimized", "Managed-CachingOptimized")
            kind = "s3"
            if not any(getattr(i, "name", None) == "default_root_object" for i in d.body):
                d.set("default_root_object", "index.html")
        elif dst.kind == "edge.load_balancer":
            hl = self.h[dst.id]
            if not hl["public"]:
                return self.unwired(rel, "CloudFront needs a public (internet-facing) load balancer")
            o.set("domain_name", Expr(hl["lb"] + ".dns_name"))
            o.set("origin_id", origin_id)
            coc = o.block("custom_origin_config")
            coc.set("http_port", 80)
            coc.set("https_port", 443)
            coc.set("origin_protocol_policy", "https-only" if hl["https"] else "http-only")
            coc.set("origin_ssl_protocols", ["TLSv1.2"])
            cache = self._managed_policy("aws_cloudfront_cache_policy", "caching_disabled", "Managed-CachingDisabled")
            kind = "lb"
        else:
            return self.unwired(rel, f"CloudFront origin {dst.kind} is not supported")
        hc["origins"].append(o)
        hc["behaviours"].append({"origin": origin_id, "path": rel.props.get("path"), "cache": cache, "kind": kind})
        self.effect(rel, f"CloudFront origin {origin_id}")

    def _managed_policy(self, dtype: str, name: str, policy_name: str) -> Expr:
        block, new = self.m.data("edge", dtype, name)
        if new:
            block.set("name", policy_name)
        return Expr(f"data.{dtype}.{name}.id")

    def wire_alias(self, rel: Relation, src: Component, dst: Component) -> None:
        hz = self.h[src.id]
        domain_name = _domain_in(rel.label)
        record_name = Expr(f"{hz['zone']}.name") if hz["records"] == 0 and not domain_name else None
        if record_name is None:
            record_name = domain_name or Expr(f'"{kebab(dst.label or dst.name)}.${{{hz["zone"]}.name}}"')
        hz["records"] += 1
        rec = self.m.resource("edge", "aws_route53_record", f"{src.name}_{dst.name}")
        rec.set("zone_id", Expr(hz["zone"] + ".zone_id"))
        rec.set("name", record_name)
        rec.set("type", "A")
        if dst.kind == "edge.load_balancer":
            al = rec.block("alias")
            al.set("name", Expr(self.h[dst.id]["lb"] + ".dns_name"))
            al.set("zone_id", Expr(self.h[dst.id]["lb"] + ".zone_id"))
            al.set("evaluate_target_health", True)
        elif dst.kind == "edge.cdn" and "addr" in self.h[dst.id]:
            al = rec.block("alias")
            al.set("name", Expr(self.h[dst.id]["addr"] + ".domain_name"))
            al.set("zone_id", Expr(self.h[dst.id]["addr"] + ".hosted_zone_id"))
            al.set("evaluate_target_health", False)
            self.warn("cdn-domain", f'"{self.label(dst)}" needs an ACM certificate and an alias for this domain before CloudFront serves it', dst)
        elif dst.kind == "compute.vm" and "instance" in self.h[dst.id]:
            rec.set("ttl", 300)
            public = self._public_ingress(dst)
            rec.set("records", [Expr(self.h[dst.id]["instance"] + (".public_ip" if public else ".private_ip"))])
        else:
            self.m.sections["edge"].remove(rec)
            return self.unwired(rel, f"DNS records for {dst.kind} need a custom domain setup that is not generated")
        self.effect(rel, "Route 53 A record")

    # ----------------------------------------------------------------- finish

    def finish(self) -> None:
        self._private_routes()
        for key_id, services in sorted(self.key_services.items()):
            key: Block = self.h[key_id]["block"]
            self._partition()
            ident, new = self.m.data("iam", "aws_caller_identity", "current")
            statements: list[dict[str, Any]] = [
                {
                    "Sid": "AccountAdministration",
                    "Effect": "Allow",
                    "Principal": {"AWS": Expr('"arn:${data.aws_partition.current.partition}:iam::${data.aws_caller_identity.current.account_id}:root"')},
                    "Action": "kms:*",
                    "Resource": "*",
                }
            ]
            for service in sorted(services):
                statements.append(
                    {
                        "Sid": "Allow" + snake(service.split(".")[0]).title().replace("_", ""),
                        "Effect": "Allow",
                        "Principal": {"Service": service},
                        "Action": ["kms:GenerateDataKey*", "kms:Decrypt"],
                        "Resource": "*",
                    }
                )
            key.set("policy", jsonencode({"Version": "2012-10-17", "Statement": statements}))
            _ = (ident, new)
        self._finish_load_balancers()
        self._finish_cdn()
        for cid, statements in self.policies.items():
            c = self.arch.get(cid)
            role = self.principal_roles.get(cid)
            if c is None or role is None:
                continue
            pol = self.m.resource("iam", "aws_iam_role_policy", f"{c.name}_access", c)
            pol.set("name", "access")
            pol.set("role", role)
            pol.set("policy", jsonencode({"Version": "2012-10-17", "Statement": _merge_statements(statements)}))
        for cid, statements in self.bucket_policies.items():
            c = self.arch.get(cid)
            bp = self.m.resource("data", "aws_s3_bucket_policy", c.name, c)
            bp.set("bucket", Expr(self.h[cid]["bucket"] + ".id"))
            bp.set("policy", jsonencode({"Version": "2012-10-17", "Statement": statements}))
            bp.set("depends_on", [Expr(self.h[cid]["pab"])])
        for cid, statements in self.queue_policies.items():
            c = self.arch.get(cid)
            qp = self.m.resource("messaging", "aws_sqs_queue_policy", c.name, c)
            qp.set("queue_url", Expr(self.h[cid]["queue"] + ".id"))
            qp.set("policy", jsonencode({"Version": "2012-10-17", "Statement": statements}))
        for cid, targets in self.bucket_notifications.items():
            c = self.arch.get(cid)
            n = self.m.resource("data", "aws_s3_bucket_notification", c.name, c)
            n.set("bucket", Expr(self.h[cid]["bucket"] + ".id"))
            deps = []
            for fn_comp, _rel in targets:
                lf = n.block("lambda_function")
                lf.set("lambda_function_arn", Expr(self.h[fn_comp.id]["function"] + ".arn"))
                lf.set("events", ["s3:ObjectCreated:*"])
                deps.append(Expr(self.h[f"perm:{cid}:{fn_comp.id}"]["addr"]))
            n.set("depends_on", deps)
        for c in self.of("compute.container_service"):
            h = self.h[c.id]
            if "container" not in h:
                continue
            td: Block = h["task_def"]
            container = dict(h["container"])
            if not container["environment"]:
                container.pop("environment")
            td.body.insert(1, Attr("container_definitions", jsonencode([container])))
            svc: Block = h["service"]
            if any(isinstance(b, Block) and b.type == "load_balancer" for b in svc.body):
                svc.set("health_check_grace_period_seconds", 60)
        for c in self.of("compute.function"):
            h = self.h[c.id]
            if "env" in h and not h["env"]:
                h["fn_block"].body.remove(h["env_block"])

    def _finish_load_balancers(self) -> None:
        for c in self.of("edge.load_balancer"):
            hl = self.h.get(c.id)
            if not hl or "lb" not in hl:
                continue
            targets = self.lb_targets.get(c.id, [])
            if not targets:
                self.warn("lb-without-targets", f'"{self.label(c)}" has no targets, so no listener was generated', c)
                continue
            defaults = [t for t in targets if not t["path"]] or [targets[0]]
            ruled = [t for t in targets if t["path"] and t not in defaults]
            network = hl["network"]
            ports = [(443, "HTTPS")] if hl["https"] else []
            ports.append((80, "HTTP") if not network else (defaults[0]["port"], "TCP"))
            self._lb_ingress(c, [p for p, _ in ports])
            for port, proto in ports:
                suffix = proto.lower()
                ls = self.m.resource("edge", "aws_lb_listener", f"{c.name}_{suffix}", c)
                ls.set("load_balancer_arn", Expr(hl["lb"] + ".arn"))
                ls.set("port", port)
                ls.set("protocol", proto)
                if proto == "HTTPS":
                    ls.set("ssl_policy", "ELBSecurityPolicy-TLS13-1-2-2021-06")
                    ls.set("certificate_arn", self.m.variable(f"{c.name}_certificate_arn", "string", f"ACM certificate ARN for {self.label(c)}.", has_default=False))
                da = ls.block("default_action")
                if proto == "HTTP" and hl["https"]:
                    da.set("type", "redirect")
                    rd = da.block("redirect")
                    rd.set("port", "443")
                    rd.set("protocol", "HTTPS")
                    rd.set("status_code", "HTTP_301")
                    continue
                da.set("type", "forward")
                if len(defaults) == 1:
                    da.set("target_group_arn", Expr(defaults[0]["tg"] + ".arn"))
                else:
                    fw = da.block("forward")
                    for t in defaults:
                        tgb = fw.block("target_group")
                        tgb.set("arn", Expr(t["tg"] + ".arn"))
                        tgb.set("weight", 1)
                listener_addr = f"aws_lb_listener.{ls.labels[1]}"
                hl.setdefault("listeners", []).append(listener_addr)
                for i, t in enumerate(ruled):
                    if network:
                        break
                    rule = self.m.resource("edge", "aws_lb_listener_rule", f"{c.name}_{suffix}_{t['target'].name}")
                    rule.set("listener_arn", Expr(listener_addr + ".arn"))
                    rule.set("priority", 100 + i)
                    act = rule.block("action")
                    act.set("type", "forward")
                    act.set("target_group_arn", Expr(t["tg"] + ".arn"))
                    cond = rule.block("condition")
                    cond.block("path_pattern").set("values", [t["path"]])
            for svc in hl.get("ecs_services", []):
                svc.set("depends_on", [Expr(addr) for addr in hl.get("listeners", [])])
            if hl.get("listener_addr") and hl.get("listeners") and hl["listener_addr"] not in hl["listeners"]:
                # The API gateway VPC link integrates with the first forwarding listener.
                for block in self.m.sections["edge"]:
                    if isinstance(block, Block) and block.labels and block.labels[0] == "aws_apigatewayv2_integration":
                        for item in block.body:
                            if getattr(item, "name", None) == "integration_uri" and isinstance(item.value, Expr) and item.value.text == hl["listener_addr"] + ".arn":
                                item.value = Expr(hl["listeners"][0] + ".arn")

    def _lb_ingress(self, c: Component, ports: list[int]) -> None:
        """Security group rules for a load balancer, on the ports it listens on."""
        hl = self.h[c.id]
        sg = hl["sg"]
        name = sg.split(".", 1)[1]
        for port in ports:
            if hl["mode"] == "cdn":
                pl, new = self.m.data("network", "aws_ec2_managed_prefix_list", "cloudfront")
                if new:
                    pl.set("name", "com.amazonaws.global.cloudfront.origin-facing")
                rule = self.m.resource("network", "aws_vpc_security_group_ingress_rule", f"{name}_from_cloudfront_{port}")
                rule.set("security_group_id", Expr(sg + ".id"))
                rule.set("description", "CloudFront origin-facing servers only")
                rule.set("ip_protocol", "tcp")
                rule.set("from_port", port)
                rule.set("to_port", port)
                rule.set("prefix_list_id", Expr("data.aws_ec2_managed_prefix_list.cloudfront.id"))
            elif hl["mode"] == "public":
                self.allow(c, port, cidr="0.0.0.0/0", why="Public traffic")
            else:
                rule = self.m.resource("network", "aws_vpc_security_group_ingress_rule", f"{name}_from_vpc_{port}")
                rule.set("security_group_id", Expr(sg + ".id"))
                rule.set("description", "Traffic from inside the VPC")
                rule.set("ip_protocol", "tcp")
                rule.set("from_port", port)
                rule.set("to_port", port)
                rule.set("cidr_ipv4", Expr(self.h[hl["vpc"].id]["vpc"] + ".cidr_block"))
            for link_sg, api in hl["link_sgs"]:
                self.allow(c, port, source_sg=link_sg, why=f"{self.label(api)} VPC link")
        if hl["mode"] == "cdn":
            self.info("cdn-only", f'"{self.label(c)}" is only reached through CloudFront, so its security group accepts only CloudFront origin traffic', c)

    def _finish_cdn(self) -> None:
        for c in self.of("edge.cdn"):
            hc = self.h.get(c.id)
            if not hc or "dist" not in hc:
                continue
            d: Block = hc["dist"]
            if not hc["origins"]:
                self.error("cdn-without-origin", f'"{self.label(c)}" has no origin that could be generated', c)
                self.m.sections["edge"].remove(d)
                continue
            for o in hc["origins"]:
                d.add(o)
            behaviours = hc["behaviours"]
            default = next((b for b in behaviours if not b["path"]), behaviours[0])
            dcb = d.block("default_cache_behavior")
            _behaviour(dcb, default, self)
            for b in behaviours:
                if b is default:
                    continue
                ocb = d.block("ordered_cache_behavior")
                ocb.set("path_pattern", b["path"] or f"/{b['origin']}/*")
                _behaviour(ocb, b, self)
            geo = d.block("restrictions").block("geo_restriction")
            geo.set("restriction_type", "none")
            d.block("viewer_certificate").set("cloudfront_default_certificate", True)


def _behaviour(block: Block, b: dict[str, Any], gen: AwsGenerator) -> None:
    block.set("target_origin_id", b["origin"])
    block.set("viewer_protocol_policy", "redirect-to-https")
    if b["kind"] == "lb":
        block.set("allowed_methods", ["DELETE", "GET", "HEAD", "OPTIONS", "PATCH", "POST", "PUT"])
        block.set("origin_request_policy_id", gen._managed_policy("aws_cloudfront_origin_request_policy", "all_viewer", "Managed-AllViewer"))
    else:
        block.set("allowed_methods", ["GET", "HEAD"])
    block.set("cached_methods", ["GET", "HEAD"])
    block.set("cache_policy_id", b["cache"])
    block.set("compress", True)


def _stem(subnet: dict[str, Any]) -> str:
    c = subnet.get("component")
    label = (c.label if c is not None else subnet["subnet"].split(".", 1)[1]).lower()
    return re.sub(r"[\s_-]*(?:az)?[\s_-]*(?:[a-f]|\d)$", "", label).strip()


def _merge_statements(statements: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    seen: dict[str, dict[str, Any]] = {}
    for st in statements:
        sid = st["Sid"]
        if sid in seen:
            for a in st["Action"]:
                if a not in seen[sid]["Action"]:
                    seen[sid]["Action"].append(a)
            continue
        copy = {"Sid": sid, "Effect": st["Effect"], "Action": list(st["Action"]), "Resource": st["Resource"]}
        seen[sid] = copy
        out.append(copy)
    return out


def _domain_in(text: str) -> Optional[str]:
    m = re.search(r"\b((?:[a-z0-9-]+\.)+[a-z]{2,})\b", (text or "").lower())
    if not m:
        return None
    candidate = m.group(1)
    if re.fullmatch(r"[a-z]+\d*\.(?:nano|micro|small|medium|large|xlarge|\d+xlarge|metal)", candidate):
        return None
    return candidate
