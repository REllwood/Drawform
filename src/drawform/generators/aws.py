"""AWS generator (hashicorp/aws).

Defaults favour safe, working infrastructure: private networking, encryption
at rest, no public buckets, IMDSv2, managed database passwords held in Secrets
Manager, and least-privilege IAM built from the diagram's connectors.
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from typing import Any, Optional, Union

from ..catalog import KINDS
from ..hcl import Attr, Block, Expr, jsonencode, template
from ..ir import Component, Relation
from ..naming import clip, snake
from ..paths import read_path
from .base import BaseGenerator, database_name, scaling
from .stubs import function_stub, usable_name

AWS_VERSION = "~> 6.0"
ARCHIVE_VERSION = "~> 2.4"
DB_PORTS = {"postgres": 5432, "mysql": 3306, "mariadb": 3306, "sqlserver": 1433, "aurora-postgresql": 5432, "aurora-mysql": 3306}
# Lambda runtimes per language, the default first. No version means a custom runtime.
RUNTIMES = {
    "python": ("3.12", "3.10", "3.11", "3.13", "3.14"),
    "node": ("22", "20", "24"),
    "java": ("21", "11", "17", "25"),
    "dotnet": ("8", "10"),
    "ruby": ("3.4", "3.2", "3.3"),
    "go": (),
    "rust": (),
}


def _arm(size: str) -> bool:
    """Graviton sizes have a "g" after the generation digit: t4g, m7gd, c7gn."""
    parts = size.split(".")
    family = parts[1] if parts[0] in ("db", "cache") and len(parts) > 2 else parts[0]
    m = re.match(r"^[a-z]+\d+([a-z-]*)$", family)
    return bool(m) and "g" in m.group(1)


class AwsGenerator(BaseGenerator):
    cloud = "aws"
    PUBLIC_PORT_KINDS = (*BaseGenerator.PUBLIC_PORT_KINDS, "compute.container_service")
    main = {
        "network.vpc": ("aws_vpc",),
        "network.subnet": ("aws_subnet",),
        "network.security_group": ("aws_security_group",),
        "network.internet_gateway": ("aws_internet_gateway",),
        "network.nat_gateway": ("aws_nat_gateway",),
        "security.kms": ("aws_kms_key",),
        "security.secret": ("aws_secretsmanager_secret",),
        "storage.object": ("aws_s3_bucket",),
        "database.nosql": ("aws_dynamodb_table",),
        "database.sql": ("aws_db_instance", "aws_rds_cluster"),
        "database.cache": ("aws_elasticache_replication_group",),
        "messaging.topic": ("aws_sns_topic",),
        "messaging.queue": ("aws_sqs_queue",),
        "devops.container_registry": ("aws_ecr_repository",),
        "compute.vm": ("aws_instance",),
        "compute.autoscaling": ("aws_autoscaling_group",),
        "compute.kubernetes": ("aws_eks_cluster",),
        "compute.container_service": ("aws_ecs_service",),
        "compute.function": ("aws_lambda_function",),
        "edge.load_balancer": ("aws_lb",),
        "edge.api_gateway": ("aws_apigatewayv2_api",),
        "edge.cdn": ("aws_cloudfront_distribution",),
        "edge.dns": ("aws_route53_zone",),
    }

    # ------------------------------------------------------------------ setup

    def setup(self) -> None:
        m = self.m
        m.require("aws", "hashicorp/aws", self.settings.provider_versions.get("aws", AWS_VERSION))
        m.variable("region", "string", "AWS region to deploy into.", self.pick_region("us-east-1"))
        self.prefix_variable()
        m.variable("deletion_protection", "bool", "Protect databases from accidental deletion.", True)
        m.variable("tags", "map(string)", "Tags added to every resource.", {})
        provider = Block("provider", ["aws"])
        provider.set("region", Expr("var.region"))
        dt = provider.block("default_tags")
        dt.set("tags", Expr('merge({ Project = var.name_prefix, ManagedBy = "terraform" }, var.tags)'))
        m.provider_blocks.append(provider)
        self.plan_addresses(networks=(16, 28), subnets=(16, 28))
        self.policies: dict[str, list[dict[str, Any]]] = {}
        self.principal_roles: dict[str, Expr] = {}
        self.bucket_policies: dict[str, list[dict[str, Any]]] = {}
        self.bucket_notifications: dict[str, Component] = {}
        self.queue_policies: dict[str, list[dict[str, Any]]] = {}
        self.key_services: dict[str, dict[str, Optional[Expr]]] = {}

    def _azs(self) -> Expr:
        block, new = self.m.data("network", "aws_availability_zones", "available")
        if new:
            block.set("state", "available")
        return Expr("data.aws_availability_zones.available.names")

    # ---------------------------------------------------------------- network

    def build_network_vpc(self, c: Component) -> None:
        vpc = self.m.resource("network", "aws_vpc", c.name, c)
        vpc.set("cidr_block", str(self.nets[c.id]))
        vpc.set("enable_dns_support", True)
        vpc.set("enable_dns_hostnames", True)
        vpc.set("tags", {"Name": self.res_name(c)})
        self.h[c.id].update(vpc=f"aws_vpc.{c.name}", az_counter={True: 0, False: 0}, subnets=[])

    def _implicit_vpc(self, reason: Component, with_subnets: bool = True) -> Component:
        if self.implicit_vpc is None:
            vpc = self.new_network()
            self.build_network_vpc(vpc)
            if not with_subnets:
                self.info("implicit-network", f'"{self.label(reason)}" is not inside a VPC and none is drawn, so a VPC was added', reason)
                return vpc
            self.info("implicit-network", f'"{self.label(reason)}" needs a VPC and none is drawn, so a VPC with public and private subnets in two availability zones was added', reason)
            for public in (True, False):
                for i in range(2):
                    self._add_subnet(vpc, public, f"{'public' if public else 'private'}_{chr(97 + i)}", None)
        return self.implicit_vpc

    def _add_subnet(self, vpc: Component, public: bool, name: str, c: Optional[Component], az: Optional[int] = None) -> dict[str, Any]:
        """Add a subnet. `az` is an index into the region's availability zones."""
        hv = self.h[vpc.id]
        net = (self.nets.get(c.id) if c else None) or self.next_range(vpc)
        if az is None:
            az = hv["az_counter"][public] % 3
            hv["az_counter"][public] += 1
        sn = self.m.resource("network", "aws_subnet", name, c)
        sn.set("vpc_id", Expr(hv["vpc"] + ".id"))
        sn.set("cidr_block", str(net))
        zones = self._azs().text
        # Some regions offer only two or three zones, so later ones wrap around instead of failing.
        sn.set("availability_zone", Expr(f"{zones}[{az}]" if az < 2 else f"element({zones}, {az})"))
        if public:
            sn.set("map_public_ip_on_launch", False)
        sn.set("tags", {"Name": self.named(self.slug(c) if c else self.stem(sn)), "Tier": "public" if public else "private"})
        info = {"subnet": f"aws_subnet.{sn.labels[1]}", "public": public, "az": az, "vpc": vpc.id, "component": c}
        hv["subnets"].append(info)
        if public:
            self._igw(vpc)
            self._public_route(vpc, info)
        return info

    def build_network_subnet(self, c: Component) -> None:
        if not (self.within(c, "network.vpc") or self.of("network.vpc") or self.implicit_vpc):
            self._implicit_vpc(c, with_subnets=False)
        vpc = self._vpc_of(c)
        public = c.flag("public") or c.props.get("role") == "public"
        zone = self._zone_of(c, vpc)
        if zone is None:
            self.h["implicit"].setdefault("zoneless", []).append(c)
        self.h[c.id].update(self._add_subnet(vpc, public, c.name, c, az=zone))

    def _zone_of(self, c: Component, vpc: Component) -> Optional[int]:
        """The availability zone a subnet is drawn in or named after, as an index."""
        if letter := c.props.get("zone"):
            return ord(letter) - 97
        zone = self.arch.get(c.props.get("zone_of"))
        if zone is not None:
            zones = [z for z in self.of("scope.zone") if vpc.id in z.containers or not z.containers]
            return sorted(z.name for z in zones).index(zone.name) % 3 if zone in zones else 0
        # "App subnet b" and "Private 2" name their zone in the label.
        m = re.search(r"[\s_-](?:az)?([a-c]|[1-3])$", c.label.lower())
        return ("abc".find(m.group(1)) if m.group(1).isalpha() else int(m.group(1)) - 1) if m else None

    def _igw(self, vpc: Component) -> str:
        hv = self.h[vpc.id]
        if "igw" not in hv:
            gates = [g for g in self.of("network.internet_gateway") if (self.within(g, "network.vpc") or vpc) is vpc]
            drawn = gates[0] if gates else None
            igw = self.m.resource("network", "aws_internet_gateway", drawn.name if drawn else vpc.name, drawn)
            igw.set("vpc_id", Expr(hv["vpc"] + ".id"))
            igw.set("tags", {"Name": self.res_name(vpc, end="-igw")})
            hv["igw"] = f"aws_internet_gateway.{igw.labels[1]}"
            rt = self.m.resource("network", "aws_route_table", f"{vpc.name}_public")
            rt.set("vpc_id", Expr(hv["vpc"] + ".id"))
            r = rt.block("route")
            r.set("cidr_block", "0.0.0.0/0")
            r.set("gateway_id", Expr(hv["igw"] + ".id"))
            rt.set("tags", {"Name": self.res_name(vpc, end="-public")})
            hv["public_rt"] = f"aws_route_table.{rt.labels[1]}"
        return hv["igw"]

    def _public_route(self, vpc: Component, info: dict[str, Any]) -> None:
        hv = self.h[vpc.id]
        name = info["subnet"].split(".", 1)[1]
        assoc = self.m.resource("network", "aws_route_table_association", name)
        assoc.set("subnet_id", Expr(info["subnet"] + ".id"))
        assoc.set("route_table_id", Expr(hv["public_rt"] + ".id"))

    def build_network_internet_gateway(self, c: Component) -> None:
        address = self._igw(self._vpc_of(c))
        if address not in self.m.addresses[c.id]:
            first = next(g for g in self.of("network.internet_gateway") if address in self.m.addresses[g.id])
            self.m.addresses[c.id].append(address)
            self.info("igw-merged", f'"{self.label(c)}": a VPC has one internet gateway, so it is the same one as "{self.label(first)}"', c)

    def build_network_nat_gateway(self, c: Component) -> None:
        vpc = self._vpc_of(c)
        hv = self.h[vpc.id]
        subnet = self.within(c, "network.subnet")
        sub_info = self.h[subnet.id] if subnet is not None and self.h[subnet.id]["public"] else None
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
        hv.setdefault("nats", []).append({"nat": f"aws_nat_gateway.{nat.labels[1]}", "az": sub_info["az"], "component": c})

    def _private_routes(self) -> None:
        for vpc in self.of("network.vpc") + ([self.implicit_vpc] if self.implicit_vpc else []):
            hv = self.h[vpc.id]
            privates = [s for s in hv["subnets"] if not s["public"]]
            if not privates or not hv.get("nats"):
                continue
            tables: dict[int, str] = {}
            serving: dict[int, Component] = {}
            for nat in hv["nats"]:
                first = serving.setdefault(nat["az"], nat["component"])
                if first is not nat["component"]:
                    self.warn("unused-nat", f'"{self.label(nat["component"])}" is in the same availability zone as "{self.label(first)}", which already serves the private subnets there, so no traffic uses it', nat["component"])
                    continue
                nat_name = nat["nat"].split(".", 1)[1]
                rt = self.m.resource("network", "aws_route_table", f"{nat_name}_private")
                rt.set("vpc_id", Expr(hv["vpc"] + ".id"))
                r = rt.block("route")
                r.set("cidr_block", "0.0.0.0/0")
                r.set("nat_gateway_id", Expr(nat["nat"] + ".id"))
                rt.set("tags", {"Name": self.named(self.stem(rt).removesuffix("-private"), end="-private")})
                tables[nat["az"]] = f"aws_route_table.{rt.labels[1]}"
            default = next(iter(tables.values()))
            for s in privates:
                assoc = self.m.resource("network", "aws_route_table_association", s["subnet"].split(".", 1)[1])
                assoc.set("subnet_id", Expr(s["subnet"] + ".id"))
                assoc.set("route_table_id", Expr(tables.get(s["az"], default) + ".id"))

    def _check_ways_out(self) -> None:
        """Report workloads that need the internet or AWS APIs and cannot reach them."""
        for c in self.of("compute.container_service", "compute.kubernetes", "compute.autoscaling", "compute.vm", "compute.function"):
            h = self.h[c.id]
            if c.id in self.skipped or "placed" not in h or c.props.get("absorbed_by"):
                continue
            if c.kind == "compute.function" and c.id not in self.policies:
                continue
            if any(h.get("public_ip") if s["public"] else self.h[s["vpc"]].get("nats") for s in h["placed"]):
                continue
            needs = "pull images or reach AWS APIs" if c.kind in ("compute.container_service", "compute.kubernetes") else "reach AWS APIs or the internet"
            if all(s["public"] for s in h["placed"]):
                why = "is in a public subnet but gets no public IP address"
                fix = "Move it to a private subnet and draw a NAT gateway"
            else:
                why = "runs in private subnets with no NAT gateway"
                fix = "Draw a NAT gateway or add VPC endpoints"
            self.warn("no-egress", f'"{self.label(c)}" {why}, so it cannot {needs}. {fix}', c)

    def build_network_security_group(self, c: Component) -> None:
        vpc = self._vpc_of(c)
        self.h[c.id]["sg"] = self._sg(c.name, c, vpc, c)

    def _sg(self, name: str, c: Component, vpc: Component, owner: Optional[Component], end: str = "") -> str:
        sg = self.m.resource("network", "aws_security_group", name, owner)
        sg.set("name", self.res_name(c, end=end))
        sg.set("description", _plain(f"Traffic rules for {self.label(c)}"))
        sg.set("vpc_id", Expr(self.h[vpc.id]["vpc"] + ".id"))
        sg.set("tags", {"Name": self.res_name(c, end=end)})
        addr = f"aws_security_group.{sg.labels[1]}"
        eg = self.m.resource("network", "aws_vpc_security_group_egress_rule", f"{sg.labels[1]}_all")
        eg.set("security_group_id", Expr(addr + ".id"))
        eg.set("description", "All outbound traffic")
        eg.set("ip_protocol", "-1")
        eg.set("cidr_ipv4", "0.0.0.0/0")
        return addr

    def sg_of(self, c: Component) -> str:
        if "sg" not in self.h[c.id]:
            vpc = self._vpc_of(c)
            drawn = self.within(c, "network.security_group")
            # A group can only be used inside its own VPC.
            shared = drawn is not None and self._vpc_of(drawn) is vpc
            self.h[c.id]["sg"] = self.h[drawn.id]["sg"] if shared else self._sg(c.name, c, vpc, c)
        return self.h[c.id]["sg"]

    def allow(self, target: Component, port: int, source: Union[str, Component], why: str) -> None:
        """Open a port to a component, "internet", "cloudfront", the target's "vpc" or a security group address."""
        dst = self.sg_of(target)
        if isinstance(source, Component):
            source = self.sg_of(source)
        name = f"{dst.split('.')[1]}_from_{source.split('.')[1] if '.' in source else source}_{port}"
        if self.m.has("aws_vpc_security_group_ingress_rule", name):
            return
        rule = self.m.resource("network", "aws_vpc_security_group_ingress_rule", name)
        rule.set("security_group_id", Expr(dst + ".id"))
        rule.set("description", _plain(why))
        rule.set("ip_protocol", "tcp")
        rule.set("from_port", port)
        rule.set("to_port", port)
        if source == "internet":
            rule.set("cidr_ipv4", "0.0.0.0/0")
        elif source == "vpc":
            rule.set("cidr_ipv4", Expr(self.h[self._vpc_of(target).id]["vpc"] + ".cidr_block"))
        elif source == "cloudfront":
            pl, new = self.m.data("network", "aws_ec2_managed_prefix_list", "cloudfront")
            if new:
                pl.set("name", "com.amazonaws.global.cloudfront.origin-facing")
            rule.set("prefix_list_id", Expr("data.aws_ec2_managed_prefix_list.cloudfront.id"))
        else:
            rule.set("referenced_security_group_id", Expr(source if source.endswith("_security_group_id") else source + ".id"))

    def subnet_of(self, c: Component, public: Optional[bool] = None) -> dict[str, Any]:
        """The one subnet for a component. `public` is only a wish when a subnet is drawn."""
        sub = self.within(c, "network.subnet")
        if sub is not None:
            return self.h[sub.id]
        vpc = self._vpc_of(c)
        subnets = self.h[vpc.id]["subnets"]
        found = next((s for s in subnets if s["public"] == bool(public)), None) or (subnets[0] if subnets and public is None else None)
        if found is None:
            kind = "public" if public else "private"
            found = self._add_subnet(vpc, bool(public), f"{vpc.name}_{kind}_{chr(97 + len(subnets) % 26)}", None)
            self.info("implicit-subnet", f'"{self.label(c)}" needs a {kind} subnet, so one was added', c)
        else:
            self.placed(c, [found], subnets)
        return found

    def subnet_set(self, c: Component, public: bool, members: Optional[list[Component]] = None, uniform: bool = False) -> list[dict[str, Any]]:
        """Subnets for a resource that must span two availability zones.

        With `uniform`, all of them are public or all private, one in each zone,
        which is what load balancers and Kubernetes nodes need.
        """
        vpc = self._vpc_of(c)
        kind = "public" if public else "private"
        chosen: list[dict[str, Any]] = []
        rivals: list[dict[str, Any]] = []
        for member in members or [c]:
            sub = self.within(member, "network.subnet")
            if sub is not None and self.h[sub.id]["vpc"] == vpc.id and not any(s["subnet"] == self.h[sub.id]["subnet"] for s in chosen):
                chosen.append(self.h[sub.id])
        if uniform and any(s["public"] != public for s in chosen):
            self.warn("moved-subnet", f'"{self.label(c)}" is drawn in a {"private" if public else "public"} subnet, but it needs {kind} ones, so it was placed in {kind} subnets', c)
            chosen = [s for s in chosen if s["public"] == public]
        same_kind = [s for s in self.h[vpc.id]["subnets"] if s["public"] == public]
        if chosen:
            # Prefer siblings of the drawn subnet: "Data subnet A" pairs with "Data subnet B".
            stems = {_stem(s) for s in chosen}
            same_kind = [s for _, s in sorted(enumerate(same_kind), key=lambda p: (_stem(p[1]) not in stems, p[0]))]
        elif not uniform:
            chosen = list(same_kind)
        if uniform:
            chosen = list({s["az"]: s for s in reversed(chosen)}.values())[::-1]
        azs = {s["az"] for s in chosen}
        obvious = {_stem(s) for s in chosen}
        for s in same_kind:
            if len(azs) >= 2:
                break
            if s["az"] not in azs:
                chosen.append(s)
                azs.add(s["az"])
                if _stem(s) not in obvious:
                    rivals = same_kind
        self.placed(c, chosen, rivals)
        while len(azs) < 2:
            az = next(i for i in range(3) if i not in azs)
            chosen.append(self._add_subnet(vpc, public, f"{c.name}_{kind}_{'secondary' if azs else 'primary'}", None, az=az))
            azs.add(az)
            self.warn("added-subnet", f'"{self.label(c)}" must span two availability zones, so {"a second" if len(azs) > 1 else "a"} {kind} subnet was added', c)
        return chosen

    # --------------------------------------------------------------- security

    def build_security_kms(self, c: Component) -> None:
        key = self.m.resource("security", "aws_kms_key", c.name, c)
        key.set("description", clip(self.label(c), 1000))
        key.set("enable_key_rotation", True)
        key.set("deletion_window_in_days", 30)
        alias = self.m.resource("security", "aws_kms_alias", c.name, c)
        alias.set("name", template("alias/", Expr("var.name_prefix"), "-" + self.slug(c)))
        alias.set("target_key_id", Expr(f"aws_kms_key.{key.labels[1]}.key_id"))
        self.h[c.id].update(arn=Expr(f"aws_kms_key.{key.labels[1]}.arn"), block=key)

    def build_security_secret(self, c: Component) -> None:
        s = self.m.resource("security", "aws_secretsmanager_secret", c.name, c)
        s.set("name", template(Expr("var.name_prefix"), "/" + self.slug(c)))
        s.set("description", f"{clip(self.label(c), 1000)}. Set the value outside Terraform.")
        s.set("recovery_window_in_days", 7)
        self.h[c.id].update(arn=Expr(f"aws_secretsmanager_secret.{s.labels[1]}.arn"), block=s, kms_attr="kms_key_id")
        self.m.output(f"{c.name}_secret_arn", Expr(f"aws_secretsmanager_secret.{s.labels[1]}.arn"), f"ARN of the {self.label(c)} secret.")

    # ------------------------------------------------------------------- data

    def build_storage_object(self, c: Component) -> None:
        b = self.m.resource("data", "aws_s3_bucket", c.name, c)
        b.set("bucket_prefix", self.res_name(c, 37, end="-"))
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
        t.set("name", self.res_name(c, end=".fifo" if fifo else ""))
        if fifo:
            t.set("fifo_topic", True)
        t.set("kms_master_key_id", "alias/aws/sns")
        addr = f"aws_sns_topic.{t.labels[1]}"
        self.h[c.id].update(arn=Expr(addr + ".arn"), topic=addr, block=t, kms_attr="kms_master_key_id", fifo=fifo)
        self.m.output(f"{c.name}_topic_arn", Expr(addr + ".arn"), f"ARN of the {self.label(c)} topic.")

    def build_messaging_queue(self, c: Component) -> None:
        fifo = c.flag("fifo")
        q = self.m.resource("messaging", "aws_sqs_queue", c.name, c)
        q.set("name", self.res_name(c, 80, end=".fifo" if fifo else ""))
        if fifo:
            q.set("fifo_queue", True)
        q.set("message_retention_seconds", 345600)
        q.set("visibility_timeout_seconds", 30)
        q.set("sqs_managed_sse_enabled", True)
        addr = f"aws_sqs_queue.{q.labels[1]}"
        self.h[c.id].update(arn=Expr(addr + ".arn"), queue=addr, block=q, kms_attr="kms_master_key_id", fifo=fifo)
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

    def build_database_sql(self, c: Component) -> None:
        engine = self.engine_of(c)
        aurora = c.variant == "aurora" or engine.startswith("aurora")
        if aurora:
            engine = {"postgres": "aurora-postgresql", "mysql": "aurora-mysql"}.get(engine, engine)
        if engine not in DB_PORTS or aurora != engine.startswith("aurora"):
            offered = "postgres or mysql" if aurora else "postgres, mysql, mariadb or sqlserver"
            return self.skip(c, "unsupported-engine", f'"{self.label(c)}" uses engine "{engine}", which {"Aurora" if aurora else "RDS"} does not offer here. Set shape data engine to {offered}')
        subnets = self.subnet_set(c, public=False)
        sg = self.sg_of(c)
        group = self.m.resource("data", "aws_db_subnet_group", c.name, c)
        group.set("name", self.res_name(c))
        group.set("subnet_ids", _ids(subnets))
        multi_az = c.flag("multi_az")
        port = self.port_of(c, DB_PORTS[engine])
        custom_port = port if port != DB_PORTS[engine] else None
        if aurora:
            cl = self.m.resource("data", "aws_rds_cluster", c.name, c)
            cl.set("cluster_identifier", self.res_name(c, 61))
            cl.set("engine", engine)
            cl.set("engine_version", c.props.get("engine_version"))
            cl.set("database_name", database_name(c))
            cl.set("master_username", "dbadmin")
            cl.set("manage_master_user_password", True)
            cl.set("port", custom_port)
            cl.set("db_subnet_group_name", Expr(f"aws_db_subnet_group.{group.labels[1]}.name"))
            cl.set("vpc_security_group_ids", [Expr(sg + ".id")])
            cl.set("storage_encrypted", True)
            cl.set("backup_retention_period", 7)
            cl.set("deletion_protection", Expr("var.deletion_protection"))
            cl.set("skip_final_snapshot", False)
            cl.set("final_snapshot_identifier", self.res_name(c, end="-final"))
            caddr = f"aws_rds_cluster.{cl.labels[1]}"
            inst = self.m.resource("data", "aws_rds_cluster_instance", c.name, c)
            inst.set("count", 2 if multi_az else 1)
            inst.set("identifier", Expr(f'"${{{caddr}.cluster_identifier}}-${{count.index}}"'))
            inst.set("cluster_identifier", Expr(caddr + ".id"))
            inst.set("instance_class", self._size(c, "db.t4g.medium", "db."))
            inst.set("engine", Expr(caddr + ".engine"))
            inst.set("engine_version", Expr(caddr + ".engine_version"))
            self.h[c.id].update(endpoint=Expr(caddr + ".endpoint"), port=port, block=cl, kms_attr="kms_key_id",
                                secret=Expr(caddr + ".master_user_secret[0].secret_arn"))
            self.m.output(f"{c.name}_endpoint", Expr(caddr + ".endpoint"), f"Writer endpoint of {self.label(c)}.")
            return
        db = self.m.resource("data", "aws_db_instance", c.name, c)
        db.set("identifier", self.res_name(c, 63))
        db.set("engine", "sqlserver-ex" if engine == "sqlserver" else engine)
        db.set("engine_version", c.props.get("engine_version"))
        db.set("instance_class", self._size(c, "db.t3.small" if engine == "sqlserver" else "db.t4g.micro", "db."))
        db.set("allocated_storage", max(c.int_prop("storage_gb", 20), 20))
        db.set("storage_type", "gp3")
        db.set("storage_encrypted", True)
        if engine != "sqlserver":
            db.set("db_name", database_name(c))
        else:
            db.set("license_model", "license-included")
            if multi_az:
                self.warn("ignored-option", f'"{self.label(c)}": SQL Server Express runs in one availability zone, so multi_az was not applied', c)
        db.set("username", "dbadmin")
        db.set("manage_master_user_password", True)
        db.set("port", custom_port)
        db.set("db_subnet_group_name", Expr(f"aws_db_subnet_group.{group.labels[1]}.name"))
        db.set("vpc_security_group_ids", [Expr(sg + ".id")])
        db.set("publicly_accessible", False)
        db.set("multi_az", multi_az and engine != "sqlserver")
        db.set("backup_retention_period", 7)
        db.set("deletion_protection", Expr("var.deletion_protection"))
        db.set("skip_final_snapshot", False)
        db.set("final_snapshot_identifier", self.res_name(c, end="-final"))
        addr = f"aws_db_instance.{db.labels[1]}"
        self.h[c.id].update(endpoint=Expr(addr + ".address"), port=port, block=db, kms_attr="kms_key_id",
                            secret=Expr(addr + ".master_user_secret[0].secret_arn"))
        self.m.output(f"{c.name}_endpoint", Expr(addr + ".address"), f"Hostname of {self.label(c)}.")

    def build_database_cache(self, c: Component) -> None:
        engine = c.props.get("engine") or "redis"
        if engine not in ("redis", "valkey"):
            return self.skip(c, "unsupported-engine", f'"{self.label(c)}" uses {engine}, which is not generated for ElastiCache. Set shape data engine to redis or valkey')
        subnets = self.subnet_set(c, public=False)
        sg = self.sg_of(c)
        group = self.m.resource("data", "aws_elasticache_subnet_group", c.name, c)
        group.set("name", self.res_name(c))
        group.set("subnet_ids", _ids(subnets))
        multi = c.flag("multi_az")
        port = self.port_of(c, 6379)
        rg = self.m.resource("data", "aws_elasticache_replication_group", c.name, c)
        rg.set("replication_group_id", self.res_name(c, 40))
        rg.set("description", clip(self.label(c), 250))
        rg.set("engine", engine)
        rg.set("node_type", self._size(c, "cache.t4g.micro", "cache."))
        rg.set("num_cache_clusters", 2 if multi else 1)
        rg.set("automatic_failover_enabled", multi)
        rg.set("multi_az_enabled", multi)
        rg.set("port", port)
        rg.set("subnet_group_name", Expr(f"aws_elasticache_subnet_group.{group.labels[1]}.name"))
        rg.set("security_group_ids", [Expr(sg + ".id")])
        rg.set("at_rest_encryption_enabled", True)
        rg.set("transit_encryption_enabled", True)
        addr = f"aws_elasticache_replication_group.{rg.labels[1]}"
        self.h[c.id].update(endpoint=Expr(addr + ".primary_endpoint_address"), port=port, block=rg)
        self.m.output(f"{c.name}_endpoint", Expr(addr + ".primary_endpoint_address"), f"Primary endpoint of {self.label(c)}.")

    # ---------------------------------------------------------------- compute

    def _size(self, c: Component, default: str, family: str = "") -> str:
        """An instance type in the form this service wants: t3.micro, db.t3.micro or cache.t3.micro."""
        size = c.props.get("size")
        if not size:
            return default
        plain = re.sub(r"^(?:db|cache)\.", "", size.lower())
        if not re.fullmatch(r"[a-z]+[0-9][a-z0-9-]*\.(?:nano|micro|small|medium|large|\d*xlarge|metal[a-z0-9-]*)", plain):
            self.error("bad-shape-data", f'"{self.label(c)}": size "{size}" is not an AWS instance type, so {default} is used', c)
            return default
        return family + plain

    def _ami(self, c: Component, size: str) -> Any:
        image = c.props.get("image")
        if image and image.startswith("ami-"):
            return image
        if image:
            self.error("bad-shape-data", f'"{self.label(c)}": image "{image}" is not an AMI ID, so Amazon Linux 2023 is used', c)
        self.info("placeholder-image", f'"{self.label(c)}" starts plain Amazon Linux 2023 with nothing listening. Set shape data image=ami-... or install your software', c)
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
        # AWS allows 38 characters before the random part it adds.
        stem = f"{self.slug(c, 23 - len(suffix))}-{suffix}" if suffix else self.slug(c, 16)
        role.set("name_prefix", template(Expr("substr(var.name_prefix, 0, 12)"), f"-{stem}-"))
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
        prof.set("name_prefix", template(Expr("substr(var.name_prefix, 0, 12)"), "-" + self.slug(c, 16) + "-"))
        prof.set("role", Expr(role + ".name"))
        self.principal_roles[c.id] = Expr(role + ".name")
        return role, f"aws_iam_instance_profile.{prof.labels[1]}"

    def build_compute_vm(self, c: Component) -> None:
        if c.props.get("absorbed_by"):
            return
        size = self._size(c, "t3.micro")
        public = self._public_ingress(c)
        subnet = self.subnet_of(c, public=True if public else None)
        _, profile = self._instance_role(c)
        sg = self.sg_of(c)
        vm = self.m.resource("compute", "aws_instance", c.name, c)
        vm.set("ami", self._ami(c, size))
        vm.set("instance_type", size)
        vm.set("subnet_id", Expr(subnet["subnet"] + ".id"))
        vm.set("vpc_security_group_ids", [Expr(sg + ".id")])
        vm.set("iam_instance_profile", Expr(profile + ".name"))
        public_ip = public and subnet["public"]
        if public_ip:
            vm.set("associate_public_ip_address", True)
        vm.block("metadata_options").set("http_tokens", "required")
        root = vm.block("root_block_device")
        root.set("volume_type", "gp3")
        if "storage_gb" in c.given:
            root.set("volume_size", c.int_prop("storage_gb", 20))
        root.set("encrypted", True)
        vm.set("tags", {"Name": self.res_name(c)})
        # A newer AMI must not replace a running server.
        vm.block("lifecycle").set("ignore_changes", [Expr("ami")])
        addr = f"aws_instance.{vm.labels[1]}"
        self.h[c.id].update(instance=addr, port=self.port_of(c, 80), placed=[subnet], public_ip=public_ip)
        self.m.output(f"{c.name}_private_ip", Expr(addr + ".private_ip"), f"Private IP of {self.label(c)}.")

    def build_compute_autoscaling(self, c: Component) -> None:
        members = [m for m in self.of("compute.vm") if m.props.get("absorbed_by") == c.id]
        size = self._size(c, "t3.micro")
        _, profile = self._instance_role(c)
        sg = self.sg_of(c)
        lt = self.m.resource("compute", "aws_launch_template", c.name, c)
        lt.set("name_prefix", self.res_name(c, end="-"))
        lt.set("image_id", self._ami(c, size))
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
        subnets = self.subnet_set(c, public=False, members=members or [c])
        n = max(len(members), 1)
        low, desired, high = scaling(c, n, max(n * 2, 2))
        asg = self.m.resource("compute", "aws_autoscaling_group", c.name, c)
        asg.set("name_prefix", self.res_name(c, end="-"))
        asg.set("min_size", low)
        asg.set("max_size", high)
        asg.set("desired_capacity", desired)
        asg.set("vpc_zone_identifier", _ids(subnets))
        asg.set("health_check_type", "EC2")
        ltb = asg.block("launch_template")
        ltb.set("id", Expr(f"aws_launch_template.{lt.labels[1]}.id"))
        ltb.set("version", "$Latest")
        tag = asg.block("tag")
        tag.set("key", "Name")
        tag.set("value", self.res_name(c))
        tag.set("propagate_at_launch", True)
        self.h[c.id].update(asg=asg, port=self.port_of(c, 80), placed=subnets, own_image=bool(c.props.get("image")))
        for m in members:
            self.h[m.id].update(self.h[c.id])

    def build_compute_kubernetes(self, c: Component) -> None:
        subnets = self.subnet_set(c, public=False, uniform=True)
        cluster_role, cluster_atts = self._role_with_attachments(c, "eks.amazonaws.com", "cluster", ("AmazonEKSClusterPolicy",))
        node_role, node_atts = self._role_with_attachments(c, "ec2.amazonaws.com", "nodes", ("AmazonEKSWorkerNodePolicy", "AmazonEKS_CNI_Policy", "AmazonEC2ContainerRegistryReadOnly"))
        self.principal_roles[c.id] = Expr(node_role + ".name")
        cl = self.m.resource("compute", "aws_eks_cluster", c.name, c)
        cl.set("name", self.res_name(c))
        cl.set("role_arn", Expr(cluster_role + ".arn"))
        cl.set("version", c.props.get("version"))
        vc = cl.block("vpc_config")
        vc.set("subnet_ids", _ids(subnets))
        vc.set("endpoint_private_access", True)
        vc.set("endpoint_public_access", True)
        self.info("public-endpoint", f'"{self.label(c)}": the Kubernetes API is reachable from the internet and protected by IAM. Limit it with tf.vpc_config.public_access_cidrs', c)
        ac = cl.block("access_config")
        ac.set("authentication_mode", "API")
        ac.set("bootstrap_cluster_creator_admin_permissions", True)
        cl.set("depends_on", cluster_atts)
        caddr = f"aws_eks_cluster.{cl.labels[1]}"
        size = self._size(c, "t3.medium")
        ng = self.m.resource("compute", "aws_eks_node_group", c.name, c)
        ng.set("cluster_name", Expr(caddr + ".name"))
        ng.set("node_group_name", "default")
        ng.set("node_role_arn", Expr(node_role + ".arn"))
        ng.set("subnet_ids", _ids(subnets))
        ng.set("instance_types", [size])
        if _arm(size):
            ng.set("ami_type", "AL2023_ARM_64_STANDARD")
        low, desired, high = scaling(c, 1, 4, desired=2)
        sc = ng.block("scaling_config")
        sc.set("desired_size", desired)
        sc.set("min_size", low)
        sc.set("max_size", max(high, 1))
        ng.block("update_config").set("max_unavailable", 1)
        ng.set("depends_on", node_atts)
        self.h[c.id].update(sg=f"{caddr}.vpc_config[0].cluster_security_group_id", port=self.port_of(c, 443), placed=subnets)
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
        subnet = self.subnet_of(c, public=public)
        sg = self.sg_of(c)
        exec_role = self._role(c, "ecs-tasks.amazonaws.com", "execution", ("service-role/AmazonECSTaskExecutionRolePolicy",))
        task_role = self._role(c, "ecs-tasks.amazonaws.com", "task")
        self.principal_roles[c.id] = Expr(task_role + ".name")
        log = self.m.resource("compute", "aws_cloudwatch_log_group", c.name, c)
        log.set("name", template("/ecs/", Expr("var.name_prefix"), "-" + self.slug(c)))
        log.set("retention_in_days", 30)
        image = c.props.get("image")
        port = self.port_of(c, 80)
        ports = sorted({port} | self.connector_ports(c))
        container: dict[str, Any] = {
            "name": self.slug(c),
            "image": image or "public.ecr.aws/nginx/nginx:stable",
            "essential": True,
            "portMappings": [{"containerPort": p, "protocol": "tcp"} for p in ports],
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
        if not image and not any(r.verb == "pulls" and r.source == c.id for r in self.relations):
            if ports != [80]:
                # The placeholder must answer on the drawn ports, or health checks never pass.
                listen = " ".join(f"listen {p};" for p in ports)
                container["command"] = ["sh", "-c", f"echo 'server {{ {listen} root /usr/share/nginx/html; }}' > /etc/nginx/conf.d/default.conf && exec nginx -g 'daemon off;'"]
            self.info("placeholder-image", f'"{self.label(c)}" runs a placeholder nginx image. Set shape data image=... or connect it to a container registry', c)
        cpu, memory = _fargate(float(c.props.get("cpu") or 0.25), c.int_prop("memory", 512))
        if (memory != c.int_prop("memory", memory)) or cpu != float(c.props.get("cpu") or cpu / 1024) * 1024:
            self.info("rounded-size", f'"{self.label(c)}": Fargate does not offer that CPU and memory pair, so it gets {cpu / 1024:g} vCPU and {memory} MB', c)
        td = self.m.resource("compute", "aws_ecs_task_definition", c.name, c)
        td.set("family", self.res_name(c))
        td.set("requires_compatibilities", ["FARGATE"])
        td.set("network_mode", "awsvpc")
        td.set("cpu", str(cpu))
        td.set("memory", str(memory))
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
        nc.set("subnets", _ids([subnet]))
        nc.set("security_groups", [Expr(sg + ".id")])
        nc.set("assign_public_ip", subnet["public"])
        self.h[c.id].update(container=container, task_def=td, service=svc, port=port, exec_role=exec_role, placed=[subnet], public_ip=subnet["public"])

    def build_compute_function(self, c: Component) -> None:
        found = self.runtime_of(c, RUNTIMES)
        if found is None:
            return
        language, version = found
        runtime = "provided.al2023" if version is None else {"python": f"python{version}", "node": f"nodejs{version}.x"}.get(language, f"{language}{version}")
        sub = self.within(c, "network.subnet")
        managed = ["service-role/AWSLambdaBasicExecutionRole"]
        if sub is not None:
            managed.append("service-role/AWSLambdaVPCAccessExecutionRole")
        role = self._role(c, "lambda.amazonaws.com", managed=tuple(managed))
        self.principal_roles[c.id] = Expr(role + ".name")
        log = self.m.resource("compute", "aws_cloudwatch_log_group", c.name, c)
        log.set("name", template("/aws/lambda/", Expr("var.name_prefix"), "-" + self.slug(c, 40)))
        log.set("retention_in_days", 30)
        fn = self.m.resource("compute", "aws_lambda_function", c.name, c)
        fn.set("function_name", self.res_name(c, 64))
        fn.set("role", Expr(role + ".arn"))
        fn.set("runtime", runtime)
        handler = c.props.get("handler")
        if language in ("python", "node"):
            handler = self._handler(c, handler, "main.handler" if language == "python" else "index.handler")
            self.m.require("archive", "hashicorp/archive", self.settings.provider_versions.get("archive", ARCHIVE_VERSION))
            stub_dir = f"functions/{c.name}"
            for path, body in function_stub("aws", language, self.label(c), handler=handler).items():
                self.m.extra_files[f"{stub_dir}/{path}"] = body
            arc, _ = self.m.data("compute", "archive_file", c.name)
            arc.set("type", "zip")
            arc.set("source_dir", Expr(f'"${{path.module}}/{stub_dir}"'))
            arc.set("output_path", Expr(f'"${{path.module}}/.build/{c.name}.zip"'))
            fn.set("handler", handler)
            fn.set("filename", Expr(f"data.archive_file.{c.name}.output_path"))
            fn.set("source_code_hash", Expr(f"data.archive_file.{c.name}.output_base64sha256"))
            self.info("function-stub", f'"{self.label(c)}" deploys a starter handler from {stub_dir}. Replace it with your code', c)
        else:
            var = self.m.variable(f"{c.name}_package", "string", f"Path to the deployment package (zip) for {self.label(c)}.", has_default=False)
            if not handler:
                handler = "bootstrap" if version is None else self.m.variable(f"{c.name}_handler", "string", f"Handler of {self.label(c)}, in the form {language} expects.", has_default=False)
            fn.set("handler", handler)
            fn.set("filename", var)
            fn.set("source_code_hash", Expr(f"filebase64sha256({var.text})"))
        fn.set("architectures", ["arm64"])
        fn.set("memory_size", self.bounded(c, "memory", 256, 128, 10240))
        fn.set("timeout", 30)
        env = fn.block("environment")
        env_vars: dict[str, Any] = {}
        env.set("variables", env_vars)
        if sub is not None:
            vc = fn.block("vpc_config")
            vc.set("subnet_ids", _ids([self.h[sub.id]]))
            vc.set("security_group_ids", [Expr(self.sg_of(c) + ".id")])
            self.h[c.id]["placed"] = [self.h[sub.id]]
        fn.set("depends_on", [Expr(f"aws_cloudwatch_log_group.{log.labels[1]}")])
        addr = f"aws_lambda_function.{fn.labels[1]}"
        self.h[c.id].update(function=addr, env=env_vars, env_block=env, fn_block=fn, in_vpc=sub is not None)
        self.m.output(f"{c.name}_function_name", Expr(addr + ".function_name"), f"Name of the {self.label(c)} function.")

    def _handler(self, c: Component, handler: Optional[str], default: str) -> str:
        module, _, function = (handler or default).rpartition(".")
        if not usable_name(function) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", module):
            self.error("bad-shape-data", f'"{self.label(c)}": handler "{handler}" is not in the form file.function, so {default} is used', c)
            return default
        return handler or default

    # ------------------------------------------------------------------- edge

    def _cannot_route(self, lb: Component, dst: Component) -> Optional[str]:
        """Why a load balancer cannot send traffic to a component, or None."""
        if dst.id in self.skipped:
            return "one end was not generated"
        if dst.kind == "compute.function":
            return "a network load balancer cannot target a Lambda function" if self.h[lb.id]["network"] else None
        if dst.kind not in ("compute.vm", "compute.autoscaling", "compute.container_service"):
            return f"a load balancer cannot route to {KINDS[dst.kind].title} on AWS"
        return None if self._same_vpc(lb, dst) else "they are in different VPCs, and drawform does not generate peering"

    def _target_port(self, rel: Relation, dst: Component) -> int:
        return 0 if dst.kind == "compute.function" else int(rel.props.get("port") or self.h[dst.id]["port"])

    def _pool_key(self, rel: Relation, dst: Component) -> tuple[Any, ...]:
        """Targets with the same key share a target group. Servers drawn side by side do."""
        port = self._target_port(rel, dst)
        if dst.kind == "compute.vm":
            return ("vm", port, tuple(sorted(rel.paths)), dst.props.get("health_path") or "/")
        return (dst.id, port)

    def build_edge_load_balancer(self, c: Component) -> None:
        hl = self.h[c.id]
        network = hl["network"] = c.variant == "network"
        inbound = [r for r in self.relations if r.target == c.id]
        verbs = {r.verb for r in inbound}
        public = c.flag("public") if c.props.get("public") else bool(verbs & {"ingress", "origin", "alias"})
        vpc = self._vpc_of(c)
        subnets = self.subnet_set(c, public=public, uniform=True)
        sg = self.sg_of(c)
        lb = self.m.resource("edge", "aws_lb", c.name, c)
        lb.set("name", self.res_name(c, 32))
        lb.set("load_balancer_type", "network" if network else "application")
        lb.set("internal", not public)
        lb.set("security_groups", [Expr(sg + ".id")])
        lb.set("subnets", _ids(subnets))
        if not network:
            lb.set("drop_invalid_header_fields", True)
        addr = f"aws_lb.{lb.labels[1]}"
        routed = [(r, d) for r, d in ((r, self.arch.get(r.target)) for r in self.relations if r.source == c.id and r.verb == "routes") if not self._cannot_route(c, d)]
        # With users on both 80 and 443, port 80 redirects to HTTPS.
        port = c.int_prop("port", 0) or min((int(r.props["port"]) for r in inbound if r.verb == "ingress" and r.props.get("port")), key=lambda p: (p != 443 or network, p), default=0)
        encrypted = port == 443 or c.props.get("protocol") == "https" or any(r.props.get("protocol") == "https" for r in inbound)
        # The main listener serves the usual web port when one is drawn, else the lowest.
        target_ports = {self._target_port(r, d) for r, d in routed if not r.paths or network} - {0}
        main_port = min(target_ports, key=lambda p: (p != port, p not in (80, 443), p), default=0)
        front = port or (443 if encrypted else main_port if network and main_port else 80)
        scheme = "tcp" if network else "https" if encrypted else "http"
        if network and encrypted:
            self.info("tls-passthrough", f'"{self.label(c)}" is a network load balancer, so it passes TLS through. Its targets must hold the certificate', c)
        # Only CloudFront reaches it: no users, DNS record, API gateway or public flag.
        cdn_only = public and not network and not c.props.get("public") and verbs == {"origin"}
        hl.update(lb=addr, sg=sg, public=public, vpc=vpc, https=encrypted and not network, link_sgs=[], pools={}, paths={}, front=front, main_port=main_port,
                  open_to="cloudfront" if cdn_only else "internet" if public else "vpc", listener=f"aws_lb_listener.{c.name}_{scheme}" if routed else None,
                  shared=Counter(self._pool_key(r, d) for r, d in routed))
        self.m.output(f"{c.name}_dns_name", Expr(addr + ".dns_name"), f"DNS name of {self.label(c)}.")

    def _lb_host(self, lb: Component) -> Any:
        """The hostname other services use. HTTPS needs the name in its certificate."""
        hl = self.h[lb.id]
        if not hl["https"]:
            return Expr(hl["lb"] + ".dns_name")
        return self.m.variable(f"{lb.name}_domain", "string", f"Domain name in the certificate of {self.label(lb)}. Point its DNS record at the load balancer.", has_default=False)

    def build_edge_api_gateway(self, c: Component) -> None:
        api = self.m.resource("edge", "aws_apigatewayv2_api", c.name, c)
        api.set("name", self.res_name(c))
        api.set("protocol_type", "HTTP")
        addr = f"aws_apigatewayv2_api.{api.labels[1]}"
        stage = self.m.resource("edge", "aws_apigatewayv2_stage", c.name, c)
        stage.set("api_id", Expr(addr + ".id"))
        stage.set("name", "$default")
        stage.set("auto_deploy", True)
        self.h[c.id].update(api=addr, routes=set(), links={})
        self.m.output(f"{c.name}_url", Expr(addr + ".api_endpoint"), f"Invoke URL of {self.label(c)}.")

    def _cannot_serve(self, dst: Component) -> Optional[str]:
        """Why CloudFront cannot use a component as an origin, or None."""
        if dst.id in self.skipped:
            return "one end was not generated"
        if dst.kind == "storage.object":
            return None
        if dst.kind != "edge.load_balancer":
            return f"CloudFront reaches {KINDS[dst.kind].title} through a load balancer. Draw one in front of it"
        if not self.h[dst.id]["public"]:
            return "CloudFront needs a public (internet-facing) load balancer"
        return None if self.h[dst.id]["listener"] else "the load balancer has no targets"

    def build_edge_cdn(self, c: Component) -> None:
        origins = [self.arch.get(r.target) for r in self.relations if r.source == c.id and r.verb == "origin"]
        if all(self._cannot_serve(o) for o in origins):
            return self.skip(c, "cdn-without-origin", f'"{self.label(c)}" has no origin it can use, so it was not generated. Connect it to a bucket or a public load balancer')
        d = self.m.resource("edge", "aws_cloudfront_distribution", c.name, c)
        d.set("enabled", True)
        d.set("comment", clip(self.label(c), 128))
        d.set("price_class", "PriceClass_100")
        d.set("is_ipv6_enabled", True)
        self.h[c.id].update(dist=d, addr=f"aws_cloudfront_distribution.{d.labels[1]}", origins=[], behaviours=[])
        self.m.output(f"{c.name}_domain_name", Expr(f"aws_cloudfront_distribution.{d.labels[1]}.domain_name"), f"Domain name of {self.label(c)}.")

    def build_edge_dns(self, c: Component) -> None:
        domain = self.zone_domain(c)
        if self.merged_zone(c, domain):
            return
        z = self.m.resource("edge", "aws_route53_zone", c.name, c)
        z.set("name", domain or self.m.variable(f"{c.name}_domain", "string", f"Domain name for the {self.label(c)} hosted zone.", has_default=False))
        addr = f"aws_route53_zone.{z.labels[1]}"
        self.h[c.id].update(zone=addr)
        self.m.output(f"{c.name}_name_servers", Expr(addr + ".name_servers"), f"Name servers for {self.label(c)}.")

    # -------------------------------------------------------------- relations

    def _statement(self, principal: Component, actions: list[str], resources: list[Any], sid: str) -> None:
        self.policies.setdefault(principal.id, []).append({"Sid": sid, "Effect": "Allow", "Action": actions, "Resource": resources})

    def _invoke_permission(self, section: str, src: Component, fn: Component, service: str, source_arn: Expr) -> str:
        """Let a service call a function on behalf of one source."""
        perm = self.m.resource(section, "aws_lambda_permission", f"{src.name}_{fn.name}")
        perm.set("statement_id", f"allow-{self.slug(src, 80)}")
        perm.set("action", "lambda:InvokeFunction")
        perm.set("function_name", Expr(self.h[fn.id]["function"] + ".function_name"))
        perm.set("principal", service)
        perm.set("source_arn", source_arn)
        return f"aws_lambda_permission.{perm.labels[1]}"

    def _key_service(self, c: Component, service: str, condition: Optional[dict[str, Any]] = None) -> None:
        """Let an AWS service use the customer managed key of a component, when it has one."""
        if self.h[c.id].get("cmk_comp"):
            self.key_services.setdefault(self.h[c.id]["cmk_comp"], {})[service] = condition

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
        sid = f"{dst.name}_{access}"
        if dst.kind == "storage.object":
            actions = (["s3:GetObject"] if read else []) + (["s3:PutObject", "s3:DeleteObject"] if write else [])
            self._statement(src, actions, [Expr(f"\"${{{hd['bucket']}.arn}}/*\"")], sid + "_objects")
            self._statement(src, ["s3:ListBucket"], [Expr(hd["bucket"] + ".arn")], sid + "_list")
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
            if access != "write":
                why = "a topic pushes its messages to functions and queues. Put a queue between them, so there is something to read from"
                if access == "read":
                    return self.unwired(rel, why)
                self.warn("one-way", f'"{self.label(src)}" may publish to "{self.label(dst)}" but receives nothing from it, because {why}', src)
            self._statement(src, ["sns:Publish"], [Expr(hd["topic"] + ".arn")], sid)
            self._env(src, self.env_name(dst, "TOPIC_ARN"), Expr(hd["topic"] + ".arn"))
        elif dst.kind == "security.secret":
            actions = (["secretsmanager:GetSecretValue"] if access != "write" else []) + (["secretsmanager:PutSecretValue"] if access != "read" else [])
            self._statement(src, actions + ["secretsmanager:DescribeSecret"], [hd["arn"]], sid)
            self._env(src, self.env_name(dst, "SECRET_ARN"), hd["arn"])
        elif dst.kind == "security.kms":
            self._statement(src, ["kms:Decrypt", "kms:Encrypt", "kms:GenerateDataKey*", "kms:DescribeKey"], [hd["arn"]], sid)
        key = hd.get("cmk")
        if key is not None:
            self._statement(src, ["kms:Decrypt", "kms:GenerateDataKey*"], [key], sid + "_key")
        self.effect(rel, f"IAM: {self.label(src)} may {access} {self.label(dst)}")

    def wire_connects(self, rel: Relation, src: Component, dst: Component) -> None:
        port = self.h[dst.id]["port"]
        if src.kind == "compute.function" and not self.h[src.id]["in_vpc"]:
            self.warn(
                "unreachable",
                f'"{self.label(src)}" connects to "{self.label(dst)}" but is not drawn inside a subnet, so it cannot reach the private endpoint. Draw the function inside a private subnet',
                src,
            )
            return self.unwired(rel, "the function is not in the VPC")
        if not self._same_vpc(src, dst):
            return self.unwired(rel, "they are in different VPCs, and drawform does not generate peering")
        self.check_port(rel, src, dst, port)
        self.allow(dst, port, src, f"{self.label(src)} to {self.label(dst)}")
        self._env(src, self.env_name(dst, "HOST"), self.h[dst.id]["endpoint"])
        secret = self.h[dst.id].get("secret")
        if secret is not None:
            self._statement(src, ["secretsmanager:GetSecretValue"], [secret], f"{dst.name}_credentials")
            self._env(src, self.env_name(dst, "SECRET_ARN"), secret)
        self.effect(rel, f"security group: {self.label(src)} may reach {self.label(dst)} on port {port}")

    def wire_pulls(self, rel: Relation, src: Component, dst: Component) -> None:
        h = self.h[src.id]
        if src.kind == "compute.function":
            return self.unwired(rel, "functions are generated from a zip package, not a container image")
        if src.kind == "compute.container_service":
            if not src.props.get("image"):
                first = h.setdefault("registry", dst)
                if first is not dst:
                    return self.unwired(rel, f'the service already runs the image in "{self.label(first)}". Set shape data image=... to choose another')
                h["container"]["image"] = Expr(f'"${{{self.h[dst.id]["repo"]}.repository_url}}:latest"')
                self.info("push-image", f'"{self.label(src)}" runs the latest image in "{self.label(dst)}". Push one before its tasks can start', src)
            self.effect(rel, "the execution role may pull from the repository")
        elif src.kind == "compute.kubernetes":
            self.effect(rel, "EKS nodes can pull from ECR (AmazonEC2ContainerRegistryReadOnly)")
        else:
            self._statement(src, ["ecr:GetAuthorizationToken"], ["*"], "ecr_auth")
            self._statement(src, ["ecr:BatchGetImage", "ecr:GetDownloadUrlForLayer", "ecr:BatchCheckLayerAvailability"], [self.h[dst.id]["arn"]], f"{dst.name}_pull")
            self.effect(rel, f"IAM: {self.label(src)} may pull images")

    def wire_ingress(self, rel: Relation, src: Component, dst: Component) -> None:
        h = self.h[dst.id]
        if dst.kind in ("compute.vm", "compute.container_service", "compute.autoscaling"):
            if not h.get("public_ip"):
                why = "instances in a group get no public IP" if dst.kind == "compute.autoscaling" else "it is in a private subnet, so it gets no public IP"
                return self.unwired(rel, f"{why}. Put a public load balancer in front")
            port = int(rel.props.get("port") or h["port"])
            self.allow(dst, port, "internet", f"{self.label(src)} to {self.label(dst)}")
            self.effect(rel, f"public IP, and the security group is open to the internet on port {port}")
        elif dst.kind == "compute.function":
            if not self.m.has("aws_lambda_function_url", dst.name):
                url = self.m.resource("compute", "aws_lambda_function_url", dst.name, dst)
                url.set("function_name", Expr(h["function"] + ".function_name"))
                url.set("authorization_type", "AWS_IAM")
                self.m.output(f"{dst.name}_url", Expr(f"aws_lambda_function_url.{url.labels[1]}.function_url"), f"Function URL of {self.label(dst)}.")
                self.warn("iam-auth", f'"{self.label(dst)}" gets a function URL that requires IAM auth. Put an API gateway in front for public access', dst)
            self.effect(rel, "Lambda function URL (IAM auth)")
        elif dst.kind == "compute.kubernetes":
            self.unwired(rel, "traffic enters a cluster through a Kubernetes service or ingress, which drawform does not generate")
        elif dst.kind == "edge.load_balancer" and not h["public"]:
            self.unwired(rel, "the load balancer is marked as private or internal")
        else:
            self.effect(rel, "public entry point")

    def _target_group(self, lb: Component, target: Component, ttype: str, port: int, shared: bool) -> str:
        hl = self.h[lb.id]
        tg = self.m.resource("edge", "aws_lb_target_group", f"{lb.name}_vms_{port}" if shared else f"{lb.name}_{target.name}", target)
        tg.set("name", self.named(self.stem(tg), 32))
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
        return f"aws_lb_target_group.{tg.labels[1]}"

    def wire_routes(self, rel: Relation, src: Component, dst: Component) -> None:
        if src.kind == "edge.api_gateway":
            return self._api_route(rel, src, dst)
        if why := self._cannot_route(src, dst):
            return self.unwired(rel, why)
        hl, h = self.h[src.id], self.h[dst.id]
        port, key = self._target_port(rel, dst), self._pool_key(rel, dst)
        paths = {read_path(p) for p in rel.paths}
        if paths and hl["network"]:
            self.warn("ignored-path", f'"{self.label(src)}" is a network load balancer, which cannot route by path. {", ".join(rel.paths)} was ignored', src)
            paths = set()
        if hl["network"] and any(k != key and p["port"] == port for k, p in hl["pools"].items()):
            return self.unwired(rel, f"another target already receives port {port} of this network load balancer")
        free = {p for p in paths if hl["paths"].setdefault(p, key) == key}
        if paths and not free:
            return self.unwired(rel, f'another target already receives {", ".join(rel.paths)}')
        if paths - free:
            self.warn("duplicate-path", f'"{self.label(src)}" sends {", ".join(sorted(p.stem for p in paths - free))} to several targets. "{self.label(dst)}" does not receive it', src)
        pool = hl["pools"].get(key)
        if pool is None:
            ttype = {"compute.function": "lambda", "compute.container_service": "ip"}.get(dst.kind, "instance")
            pool = hl["pools"][key] = {"tg": self._target_group(src, dst, ttype, port, hl["shared"][key] > 1), "paths": free, "port": port or hl["main_port"], "target": dst, "waiting": [], "attached": {dst.id}}
            known = False
        else:
            known = dst.id in pool["attached"]
            pool["attached"].add(dst.id)
            if not known:
                self.m.addresses[dst.id].append(pool["tg"])
            pool["paths"] = pool["paths"] | free if pool["paths"] and free else set()
        tg = pool["tg"]
        if known:
            return self.effect(rel, "another path to the same target group")
        if dst.kind == "compute.function":
            perm = self._invoke_permission("edge", src, dst, "elasticloadbalancing.amazonaws.com", Expr(tg + ".arn"))
        if dst.kind in ("compute.vm", "compute.function"):
            att = self.m.resource("edge", "aws_lb_target_group_attachment", f"{src.name}_{dst.name}")
            att.set("target_group_arn", Expr(tg + ".arn"))
            if dst.kind == "compute.function":
                att.set("target_id", Expr(h["function"] + ".arn"))
                att.set("depends_on", [Expr(perm)])
                return self.effect(rel, "Lambda target group with invoke permission")
            att.set("target_id", Expr(h["instance"] + ".id"))
            att.set("port", port)
        elif dst.kind == "compute.autoscaling":
            asg: Block = h["asg"]
            asg.set("target_group_arns", (asg.get("target_group_arns") or []) + [Expr(tg + ".arn")])
            if h["own_image"]:
                asg.set("health_check_type", "ELB")
        else:
            lbb = h["service"].block("load_balancer")
            lbb.set("target_group_arn", Expr(tg + ".arn"))
            lbb.set("container_name", h["container"]["name"])
            lbb.set("container_port", port)
            pool["waiting"].append(h.setdefault("after", []))
        self.allow(dst, port, src, f"{self.label(src)} to {self.label(dst)}")
        self.effect(rel, f"target group on port {port}")

    def _api_route(self, rel: Relation, api: Component, dst: Component) -> None:
        ha = self.h[api.id]
        hl = self.h[dst.id]
        if dst.kind == "compute.container_service":
            return self.unwired(rel, "HTTP APIs reach containers through a load balancer. Route the API to a load balancer in front of the service")
        if dst.kind == "edge.load_balancer" and not hl["listener"]:
            return self.unwired(rel, "the load balancer has no targets")
        keys: list[str] = []
        for path in map(read_path, rel.paths):
            keys += ([f"ANY {path.stem}"] if path.scope != "below" else []) + ([f"ANY {path.stem}/{{proxy+}}"] if path.scope != "exact" else [])
        if not keys and "$default" not in ha["routes"]:
            keys = ["$default"]
        elif not keys:
            keys = [f"ANY /{self.slug(dst)}/{{proxy+}}"]
            self.warn("route-path", f'"{self.label(api)}" routes to several targets without paths, so "{self.label(dst)}" got {keys[0]}. Put the path on the connector label', api)
        new = [k for k in dict.fromkeys(keys) if k not in ha["routes"]]
        if not new:
            return self.unwired(rel, f"route {keys[0]} is already used")
        ha["routes"].update(new)
        integration = ha.setdefault("integrations", {}).get(dst.id) or self._api_integration(api, dst)
        ha["integrations"][dst.id] = integration
        for key in new:
            route = self.m.resource("edge", "aws_apigatewayv2_route", f"{api.name}_{dst.name}")
            route.set("api_id", Expr(ha["api"] + ".id"))
            route.set("route_key", key)
            route.set("target", Expr(f'"integrations/${{{integration}.id}}"'))
        self.effect(rel, f"API route {', '.join(new)}")

    def _api_integration(self, api: Component, dst: Component) -> str:
        """How one API reaches one target. Every route to that target shares it."""
        ha, hl = self.h[api.id], self.h[dst.id]
        integ = self.m.resource("edge", "aws_apigatewayv2_integration", f"{api.name}_{dst.name}")
        integ.set("api_id", Expr(ha["api"] + ".id"))
        if dst.kind == "compute.function":
            integ.set("integration_type", "AWS_PROXY")
            integ.set("integration_uri", Expr(hl["function"] + ".invoke_arn"))
            integ.set("payload_format_version", "2.0")
            if not self.m.has("aws_lambda_permission", f"{api.name}_{dst.name}"):
                self._invoke_permission("edge", api, dst, "apigateway.amazonaws.com", Expr(f'"${{{ha["api"]}.execution_arn}}/*/*"'))
        else:
            integ.set("integration_type", "HTTP_PROXY")
            integ.set("integration_method", "ANY")
            if hl["public"]:
                scheme = "https" if hl["https"] else "http"
                port = "" if hl["front"] == (443 if hl["https"] else 80) else f":{hl['front']}"
                integ.set("integration_uri", template(f"{scheme}://", self._lb_host(dst), port))
                # Without this every request would arrive at the root path.
                integ.set("request_parameters", {"overwrite:path": "$request.path"})
            else:
                integ.set("connection_type", "VPC_LINK")
                integ.set("connection_id", Expr(self._vpc_link(api, dst) + ".id"))
                integ.set("integration_uri", Expr(hl["listener"] + ".arn"))
                if hl["https"]:
                    integ.block("tls_config").set("server_name_to_verify", self._lb_host(dst))
        return f"aws_apigatewayv2_integration.{integ.labels[1]}"

    def _vpc_link(self, api: Component, lb: Component) -> str:
        """One link per API and VPC, let into the load balancer's security group."""
        links, vpc = self.h[api.id]["links"], self.h[lb.id]["vpc"]
        if vpc.id not in links:
            name = f"{api.name}_{vpc.name}" if links else api.name
            sg = self._sg(f"{name}_vpc_link", api, vpc, None, end="-vpc-link")
            link = self.m.resource("edge", "aws_apigatewayv2_vpc_link", name, api)
            link.set("name", self.res_name(api))
            link.set("subnet_ids", _ids(self.subnet_set(lb, public=False, uniform=True)))
            link.set("security_group_ids", [Expr(sg + ".id")])
            links[vpc.id] = (f"aws_apigatewayv2_vpc_link.{link.labels[1]}", sg)
        address, sg = links[vpc.id]
        self.h[lb.id]["link_sgs"].append((sg, f"{self.label(api)} VPC link"))
        return address

    def wire_triggers(self, rel: Relation, src: Component, dst: Component) -> None:
        fn, hs = self.h[dst.id]["function"], self.h[src.id]
        if src.kind == "messaging.queue":
            esm = self.m.resource("messaging", "aws_lambda_event_source_mapping", f"{src.name}_{dst.name}")
            esm.set("event_source_arn", hs["arn"])
            esm.set("function_name", Expr(fn + ".arn"))
            esm.set("batch_size", 10)
            self._statement(dst, ["sqs:ReceiveMessage", "sqs:DeleteMessage", "sqs:GetQueueAttributes", "sqs:ChangeMessageVisibility"], [hs["arn"]], f"{src.name}_consume")
            # AWS advises six times the function timeout.
            hs["block"].set("visibility_timeout_seconds", 180)
            self.effect(rel, "event source mapping, visibility timeout raised to 180s")
        elif src.kind == "messaging.topic":
            if hs["fifo"]:
                return self.unwired(rel, "a FIFO topic cannot call a Lambda function. Put a queue between them")
            self._invoke_permission("messaging", src, dst, "sns.amazonaws.com", hs["arn"])
            sub = self.m.resource("messaging", "aws_sns_topic_subscription", f"{src.name}_{dst.name}")
            sub.set("topic_arn", hs["arn"])
            sub.set("protocol", "lambda")
            sub.set("endpoint", Expr(fn + ".arn"))
            return self.effect(rel, "SNS subscription with invoke permission")
        else:
            first = self.bucket_notifications.setdefault(src.id, dst)
            if first is not dst:
                return self.unwired(rel, f'S3 sends each event to one function, and "{self.label(first)}" already receives them. Put a topic between them')
            hs["notify_after"] = self._invoke_permission("data", src, dst, "s3.amazonaws.com", hs["arn"])
            self._statement(dst, ["s3:GetObject"], [Expr(f"\"${{{hs['bucket']}.arn}}/*\"")], f"{src.name}_read")
            self.effect(rel, "S3 event notification on object created")
        if hs.get("cmk") is not None:
            self._statement(dst, ["kms:Decrypt"], [hs["cmk"]], f"{src.name}_key")

    def wire_subscribes(self, rel: Relation, src: Component, dst: Component) -> None:
        topic, queue = self.h[src.id], self.h[dst.id]
        if queue["fifo"] and not topic["fifo"]:
            return self.unwired(rel, "a standard topic cannot deliver to a FIFO queue. Make both FIFO, or neither")
        sub = self.m.resource("messaging", "aws_sns_topic_subscription", f"{src.name}_{dst.name}")
        sub.set("topic_arn", topic["arn"])
        sub.set("protocol", "sqs")
        sub.set("endpoint", queue["arn"])
        sub.set("raw_message_delivery", True)
        self._key_service(dst, "sns.amazonaws.com")
        self.queue_policies.setdefault(dst.id, []).append(
            {
                "Sid": f"{src.name}_send",
                "Effect": "Allow",
                "Principal": {"Service": "sns.amazonaws.com"},
                "Action": "sqs:SendMessage",
                "Resource": queue["arn"],
                "Condition": {"ArnEquals": {"aws:SourceArn": topic["arn"]}},
            }
        )
        self.effect(rel, "SNS to SQS subscription and queue policy")

    def wire_encrypts(self, rel: Relation, src: Component, dst: Component) -> None:
        key = self.h[dst.id]["arn"]
        hs = self.h[src.id]
        if "cmk" in hs:
            return self.unwired(rel, "it is already encrypted with another key")
        if src.kind == "storage.object":
            hs["sse"].set("sse_algorithm", "aws:kms")
            hs["sse"].set("kms_master_key_id", key)
            hs["sse_rule"].set("bucket_key_enabled", True)
        elif src.kind == "database.nosql":
            hs["sse"].set("kms_key_arn", key)
        elif src.kind in ("messaging.queue", "messaging.topic"):
            blk: Block = hs["block"]
            blk.body = [i for i in blk.body if getattr(i, "name", None) not in ("sqs_managed_sse_enabled", "kms_master_key_id")]
            blk.set("kms_master_key_id", Expr(f"aws_kms_key.{dst.name}.id"))
        else:
            hs["block"].set("kms_key_id", key)
        hs["cmk"] = key
        hs["cmk_comp"] = dst.id
        self.effect(rel, f"encrypted with {self.label(dst)}")

    def wire_origin(self, rel: Relation, src: Component, dst: Component) -> None:
        if why := self._cannot_serve(dst):
            return self.unwired(rel, why)
        hc = self.h[src.id]
        patterns = [p for path in rel.paths for p in read_path(path).patterns()]
        used = {b["pattern"] for b in hc["behaviours"]}
        fresh = [p for p in dict.fromkeys(patterns) if p not in used]
        if patterns and not fresh:
            return self.unwired(rel, f'another origin already serves {", ".join(rel.paths)}')
        o = Block("origin")
        if dst.kind == "storage.object":
            bucket = self.h[dst.id]["bucket"]
            oac = self.m.resource("edge", "aws_cloudfront_origin_access_control", f"{src.name}_{dst.name}")
            oac.set("name", self.named(f"{self.slug(src)}-{self.slug(dst)}", 64))
            oac.set("origin_access_control_origin_type", "s3")
            oac.set("signing_behavior", "always")
            oac.set("signing_protocol", "sigv4")
            o.set("domain_name", Expr(bucket + ".bucket_regional_domain_name"))
            o.set("origin_id", dst.name)
            o.set("origin_access_control_id", Expr(f"aws_cloudfront_origin_access_control.{oac.labels[1]}.id"))
            self.bucket_policies.setdefault(dst.id, []).append(
                {
                    "Sid": f"allow_cloud_front_{src.name}",
                    "Effect": "Allow",
                    "Principal": {"Service": "cloudfront.amazonaws.com"},
                    "Action": "s3:GetObject",
                    "Resource": Expr(f"\"${{{bucket}.arn}}/*\""),
                    "Condition": {"StringEquals": {"AWS:SourceArn": Expr(hc["addr"] + ".arn")}},
                }
            )
            # Any distribution of this account, because naming this one would make a dependency loop.
            self._key_service(dst, "cloudfront.amazonaws.com", {"ArnLike": {
                "AWS:SourceArn": Expr('"arn:${data.aws_partition.current.partition}:cloudfront::${data.aws_caller_identity.current.account_id}:distribution/*"')}})
        else:
            hl = self.h[dst.id]
            o.set("domain_name", self._lb_host(dst))
            o.set("origin_id", dst.name)
            coc = o.block("custom_origin_config")
            coc.set("http_port", 80 if hl["https"] else hl["front"])
            coc.set("https_port", hl["front"] if hl["https"] else 443)
            coc.set("origin_protocol_policy", "https-only" if hl["https"] else "http-only")
            coc.set("origin_ssl_protocols", ["TLSv1.2"])
        hc["origins"].append(o)
        for pattern in fresh or [None]:
            hc["behaviours"].append({"origin": dst.name, "pattern": pattern, "rank": min((read_path(p).rank for p in rel.paths if pattern in read_path(p).patterns()), default=(0, "")), "kind": dst.kind})
        self.effect(rel, f"CloudFront origin {dst.name}")

    def _managed_policy(self, dtype: str, name: str, policy_name: str) -> Expr:
        block, new = self.m.data("edge", dtype, name)
        if new:
            block.set("name", policy_name)
        return Expr(f"data.{dtype}.{name}.id")

    def wire_alias(self, rel: Relation, src: Component, dst: Component) -> None:
        hz, hd = self.h[src.id], self.h[dst.id]
        if dst.kind == "edge.api_gateway":
            return self.unwired(rel, "an API gateway needs a custom domain and certificate, which drawform does not generate")
        found = self.record_name(rel, src, dst)
        if found is None:
            return
        name, full = found
        rec = self.m.resource("edge", "aws_route53_record", f"{src.name}_{dst.name}")
        rec.set("zone_id", Expr(hz["zone"] + ".zone_id"))
        rec.set("name", Expr(f"{hz['zone']}.name") if not name else name if full else Expr(f'"{name}.${{{hz["zone"]}.name}}"'))
        rec.set("type", "A")
        if dst.kind == "compute.vm" and "instance" in hd:
            rec.set("ttl", 300)
            rec.set("records", [Expr(hd["instance"] + (".public_ip" if hd["public_ip"] else ".private_ip"))])
            if not hd["public_ip"]:
                self.warn("not-public", f'"{self.label(dst)}" has no public IP, so its DNS record holds the private address and only works inside the VPC', dst)
        elif dst.kind in ("edge.load_balancer", "edge.cdn"):
            cdn = dst.kind == "edge.cdn"
            target = hd["addr"] if cdn else hd["lb"]
            al = rec.block("alias")
            al.set("name", Expr(target + (".domain_name" if cdn else ".dns_name")))
            al.set("zone_id", Expr(target + (".hosted_zone_id" if cdn else ".zone_id")))
            al.set("evaluate_target_health", not cdn)
            if cdn:
                self.warn("cdn-domain", f'"{self.label(dst)}" needs an ACM certificate and an alias for this domain before CloudFront serves it', dst)
        else:
            self.m.drop("edge", rec)
            return self.unwired(rel, f"DNS records for {KINDS[dst.kind].title} are not generated")
        self.effect(rel, "Route 53 A record")

    # ----------------------------------------------------------------- finish

    def finish(self) -> None:
        if zoneless := self.h["implicit"].get("zoneless"):
            self.info("chosen-zone", f"Availability zones were chosen for {self.some(zoneless)}, in the order they are drawn. Set shape data zone before you deploy, "
                      "because a zone that changes later replaces the subnet and everything in it")
        self._private_routes()
        self._check_ways_out()
        self._finish_load_balancers()
        self._finish_cdn()
        self._finish_policies()
        for cid, fn in self.bucket_notifications.items():
            c = self.arch.get(cid)
            n = self.m.resource("data", "aws_s3_bucket_notification", c.name, c)
            n.set("bucket", Expr(self.h[cid]["bucket"] + ".id"))
            lf = n.block("lambda_function")
            lf.set("lambda_function_arn", Expr(self.h[fn.id]["function"] + ".arn"))
            lf.set("events", ["s3:ObjectCreated:*"])
            n.set("depends_on", [Expr(self.h[cid]["notify_after"])])
        for c in self.of("edge.api_gateway"):
            if c.id not in self.skipped and not self.h[c.id]["routes"]:
                self.warn("api-without-routes", f'"{self.label(c)}" has no targets, so it answers every request with 404', c)
        for c in self.of("compute.container_service"):
            h = self.h[c.id]
            if "container" not in h:
                continue
            container = {k: v for k, v in h["container"].items() if v != []}
            h["task_def"].body.insert(1, Attr("container_definitions", jsonencode([container])))
            if "after" in h:
                h["service"].set("health_check_grace_period_seconds", 60)
                h["service"].set("depends_on", [Expr(a) for a in dict.fromkeys(h["after"])])
        for c in self.of("compute.function"):
            h = self.h[c.id]
            if "env" in h and not h["env"]:
                h["fn_block"].body.remove(h["env_block"])

    def _finish_policies(self) -> None:
        for key_id, services in sorted(self.key_services.items()):
            self._partition()
            self.m.data("iam", "aws_caller_identity", "current")
            root = Expr('"arn:${data.aws_partition.current.partition}:iam::${data.aws_caller_identity.current.account_id}:root"')
            statements: list[dict[str, Any]] = [{"Sid": "AccountAdministration", "Effect": "Allow", "Principal": {"AWS": root}, "Action": "kms:*", "Resource": "*"}]
            for service, condition in sorted(services.items()):
                statement = {
                    "Sid": "allow_" + service.split(".")[0],
                    "Effect": "Allow",
                    "Principal": {"Service": service},
                    "Action": ["kms:GenerateDataKey*", "kms:Decrypt"],
                    "Resource": "*",
                }
                statements.append(statement | ({"Condition": condition} if condition else {}))
            self.h[key_id]["block"].set("policy", _policy(statements))
        for cid, statements in self.policies.items():
            c, role = self.arch.get(cid), self.principal_roles[cid]
            pol = self.m.resource("iam", "aws_iam_role_policy", f"{c.name}_access", c)
            pol.set("name", "access")
            pol.set("role", role)
            pol.set("policy", _policy(_merge_statements(statements)))
        for cid, statements in self.bucket_policies.items():
            c = self.arch.get(cid)
            bp = self.m.resource("data", "aws_s3_bucket_policy", c.name, c)
            bp.set("bucket", Expr(self.h[cid]["bucket"] + ".id"))
            bp.set("policy", _policy(statements))
            bp.set("depends_on", [Expr(self.h[cid]["pab"])])
        for cid, statements in self.queue_policies.items():
            c = self.arch.get(cid)
            qp = self.m.resource("messaging", "aws_sqs_queue_policy", c.name, c)
            qp.set("queue_url", Expr(self.h[cid]["queue"] + ".id"))
            qp.set("policy", _policy(statements))

    def _finish_load_balancers(self) -> None:
        for c in self.of("edge.load_balancer"):
            hl = self.h[c.id]
            if c.id in self.skipped:
                continue
            if not hl["pools"]:
                self.warn("lb-without-targets", f'"{self.label(c)}" has no targets, so no listener was generated', c)
                continue
            everything = [p for p in hl["pools"].values() if not p["paths"]]
            by_port: dict[int, list[dict[str, Any]]] = {}
            for pool in everything:
                by_port.setdefault(pool["port"], []).append(pool)
            main = by_port.pop(hl["main_port"], [])
            listeners = [(hl["front"], main)]
            taken = {hl["front"], 80} if hl["https"] else {hl["front"]}
            for port, pools in sorted(by_port.items()):
                if port in taken:
                    self.warn("shared-listener", f'"{self.label(c)}" already listens on port {port}, so "{self.label(pools[0]["target"])}" shares its main listener', c)
                    main.extend(pools)
                else:
                    listeners.append((port, pools))
                    self.info("extra-listener", f'"{self.label(c)}" also listens on port {port}, for "{self.label(pools[0]["target"])}"', c)
            for i, (port, pools) in enumerate(listeners):
                self._listener(c, port, pools, main=i == 0)
            if hl["https"] and hl["front"] != 80 and hl["open_to"] != "cloudfront":
                ls = self._new_listener(c, f"{c.name}_http", 80, "HTTP")
                da = ls.block("default_action")
                da.set("type", "redirect")
                rd = da.block("redirect")
                rd.set("port", str(hl["front"]))
                rd.set("protocol", "HTTPS")
                rd.set("status_code", "HTTP_301")
            if hl["open_to"] == "cloudfront":
                self.info("cdn-only", f'"{self.label(c)}" is only reached through CloudFront, so its security group accepts only CloudFront origin traffic', c)

    def _new_listener(self, c: Component, name: str, port: int, protocol: str) -> Block:
        hl = self.h[c.id]
        ls = self.m.resource("edge", "aws_lb_listener", name, c)
        ls.set("load_balancer_arn", Expr(hl["lb"] + ".arn"))
        ls.set("port", port)
        self.listens[c.id].add(port)
        ls.set("protocol", protocol)
        why = {"cloudfront": "CloudFront origin-facing servers only", "internet": "Public traffic", "vpc": "Traffic from inside the VPC"}[hl["open_to"]]
        self.allow(c, port, hl["open_to"], why)
        for sg, label in hl["link_sgs"]:
            self.allow(c, port, sg, label)
        return ls

    def _listener(self, c: Component, port: int, pools: list[dict[str, Any]], main: bool) -> None:
        """One listener, and on the main one a rule for every path."""
        hl = self.h[c.id]
        scheme = "tcp" if hl["network"] else "https" if hl["https"] else "http"
        ls = self._new_listener(c, hl["listener"].split(".")[1] if main else f"{c.name}_{scheme}_{port}", port, scheme.upper())
        address = f"aws_lb_listener.{ls.labels[1]}"
        if scheme == "https":
            ls.set("ssl_policy", "ELBSecurityPolicy-TLS13-1-2-2021-06")
            ls.set("certificate_arn", self.m.variable(f"{c.name}_certificate_arn", "string", f"ACM certificate ARN for {self.label(c)}.", has_default=False))
        da = ls.block("default_action")
        da.set("type", "forward" if pools else "fixed-response")
        if not pools:
            fixed = da.block("fixed_response")
            fixed.set("content_type", "text/plain")
            fixed.set("message_body", "Not found")
            fixed.set("status_code", "404")
        elif len(pools) == 1:
            da.set("target_group_arn", Expr(pools[0]["tg"] + ".arn"))
        else:
            fw = da.block("forward")
            for pool in pools:
                tgb = fw.block("target_group")
                tgb.set("arn", Expr(pool["tg"] + ".arn"))
                tgb.set("weight", 1)
        for pool in pools:
            for waiting in pool["waiting"]:
                waiting.append(address)
        ruled = [(path, pool) for pool in hl["pools"].values() for path in pool["paths"]] if main else []
        for i, (path, pool) in enumerate(sorted(ruled, key=lambda r: r[0].rank)):
            rule = self.m.resource("edge", "aws_lb_listener_rule", f"{c.name}_{scheme}_{pool['target'].name}")
            rule.set("listener_arn", Expr(address + ".arn"))
            rule.set("priority", 100 + i)
            act = rule.block("action")
            act.set("type", "forward")
            act.set("target_group_arn", Expr(pool["tg"] + ".arn"))
            rule.block("condition").block("path_pattern").set("values", path.patterns())
            for waiting in pool["waiting"]:
                waiting.append(f"aws_lb_listener_rule.{rule.labels[1]}")

    def _finish_cdn(self) -> None:
        for c in self.of("edge.cdn"):
            if c.id in self.skipped:
                continue
            hc = self.h[c.id]
            d: Block = hc["dist"]
            for o in hc["origins"]:
                d.add(o)
            # Files before apps, so the default does not depend on drawing order.
            plain = sorted((b for b in hc["behaviours"] if not b["pattern"]), key=lambda b: (b["kind"] != "storage.object", b["origin"]))
            ruled = sorted((b for b in hc["behaviours"] if b["pattern"]), key=lambda b: (b["rank"], b["pattern"]))
            default = plain[0] if plain else ruled[-1]
            if not plain:
                self.info("cdn-default", f'Every origin of "{self.label(c)}" has a path, so other requests go to {default["origin"]}', c)
            for b in plain[1:]:
                b["pattern"] = f"/{b['origin']}/*"
                self.warn("route-path", f'"{self.label(c)}" has several origins without paths, so {b["origin"]} serves {b["pattern"]}. Put the path on the connector label', c)
            if default["kind"] == "storage.object":
                d.body.insert(4, Attr("default_root_object", "index.html"))
            self._behaviour(d.block("default_cache_behavior"), default)
            for b in ruled + plain[1:]:
                ocb = d.block("ordered_cache_behavior")
                ocb.set("path_pattern", b["pattern"])
                self._behaviour(ocb, b)
            geo = d.block("restrictions").block("geo_restriction")
            geo.set("restriction_type", "none")
            d.block("viewer_certificate").set("cloudfront_default_certificate", True)

    def _behaviour(self, block: Block, b: dict[str, Any]) -> None:
        files = b["kind"] == "storage.object"
        block.set("target_origin_id", b["origin"])
        block.set("viewer_protocol_policy", "redirect-to-https")
        block.set("allowed_methods", ["GET", "HEAD"] if files else ["DELETE", "GET", "HEAD", "OPTIONS", "PATCH", "POST", "PUT"])
        if not files:
            block.set("origin_request_policy_id", self._managed_policy("aws_cloudfront_origin_request_policy", "all_viewer", "Managed-AllViewer"))
        block.set("cached_methods", ["GET", "HEAD"])
        cache = ("caching_optimized", "Managed-CachingOptimized") if files else ("caching_disabled", "Managed-CachingDisabled")
        block.set("cache_policy_id", self._managed_policy("aws_cloudfront_cache_policy", *cache))
        block.set("compress", True)


def _ids(subnets: list[dict[str, Any]]) -> list[Expr]:
    return [Expr(s["subnet"] + ".id") for s in subnets]


def _plain(text: str) -> str:
    """Text for a security group, where AWS accepts only a few characters."""
    ascii_text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")
    return " ".join(re.sub(r"[^A-Za-z0-9 ._:/()#,@\[\]+=&;{}!$*-]", " ", ascii_text).split())[:255]


FARGATE = {256: (512, 1024, 2048), 512: range(1024, 4097, 1024), 1024: range(2048, 8193, 1024), 2048: range(4096, 16385, 1024),
           4096: range(8192, 30721, 1024), 8192: range(16384, 61441, 4096), 16384: range(32768, 122881, 8192)}


def _fargate(vcpu: float, memory: int) -> tuple[int, int]:
    """The smallest CPU and memory pair Fargate offers that covers the request."""
    pairs = ((cpu, mb) for cpu, sizes in FARGATE.items() for mb in sizes if cpu >= vcpu * 1024 and mb >= memory)
    return next(pairs, (16384, 122880))


def _stem(subnet: dict[str, Any]) -> str:
    c = subnet.get("component")
    label = (c.label if c is not None else subnet["subnet"].split(".", 1)[1]).lower()
    return re.sub(r"[\s_-]*(?:az)?[\s_-]*(?:[a-f]|\d)$", "", label).strip()


def _merge_statements(statements: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Join statements about the same resources, so each resource appears once."""
    out: dict[str, dict[str, Any]] = {}
    for st in statements:
        first = out.setdefault(repr(st["Resource"]), {**st, "Action": []})
        first["Action"] += [a for a in st["Action"] if a not in first["Action"]]
    return list(out.values())


def _policy(statements: list[dict[str, Any]]) -> Expr:
    """A policy document. Statement ids may only hold letters and digits, and must differ."""
    taken: set[str] = set()
    for st in statements:
        base = sid = "".join(w[:1].upper() + w[1:] for w in st["Sid"].split("_"))[:100]
        n = 2
        while sid in taken:
            sid, n = f"{base}x{n}", n + 1
        taken.add(sid)
        st["Sid"] = sid
    return jsonencode({"Version": "2012-10-17", "Statement": statements})

