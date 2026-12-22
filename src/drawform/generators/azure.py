"""Azure generator (hashicorp/azurerm 5.x).

Defaults: managed identities and Entra ID (Azure AD) auth instead of keys and
passwords wherever the service allows it, private networking when a resource
is drawn inside a network, TLS 1.2 minimums, and role assignments built from
the diagram's connectors.

Azure lets few services share a subnet, so every subnet here has one use. A
resource that cannot live in the subnet it is drawn in gets one of its own.
"""

from __future__ import annotations

import hashlib
import ipaddress
import re
from typing import Any, Optional, Union

from ..catalog import KINDS
from ..hcl import Block, Expr
from ..ir import Component, Relation
from ..naming import alnum, clip, kebab, shorten, snake
from ..paths import read_path
from .base import BaseGenerator, database_name, scaling

AZURERM_VERSION = "~> 5.0"
RANDOM_VERSION = "~> 3.6"
DB_PORTS = {"postgres": 5432, "mysql": 3306, "sqlserver": 1433}
# The first version of each list is the default.
SQL_VERSIONS = {
    "postgres": {"16": "16", "18": "18", "17": "17", "15": "15", "14": "14"},
    "mysql": {"8.4": "8.4", "8.0": "8.0.21", "8": "8.0.21"},
}
POSTGRES_STORAGE = [32 * 2**n for n in range(10)]
STANDARD_SQL_STORAGE = [1, 2, 5, 10, 20, 30, 40, 50, 100, 150, 200, 250]
# https://learn.microsoft.com/azure/azure-functions/flex-consumption-plan
RUNTIMES = {
    "python": ("3.12", "3.13", "3.11", "3.10"),
    "node": ("22", "24"),
    "java": ("21", "17", "11"),
    "dotnet": ("10.0", "9.0", "8.0"),
}
FUNCTION_MEMORY = [512, 2048, 4096]
WEB_PORTS = (80, 3000, 5000, 8000, 8080, 8081)
METHODS = '["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"]'
PROVIDERS = {
    "network": "Microsoft.Network",
    "compute": "Microsoft.Compute",
    "storage": "Microsoft.Storage",
    "postgres": "Microsoft.DBforPostgreSQL",
    "mysql": "Microsoft.DBforMySQL",
    "sql": "Microsoft.Sql",
    "app": "Microsoft.App",
    "logs": "Microsoft.OperationalInsights",
    "insights": "Microsoft.Insights",
    "servicebus": "Microsoft.ServiceBus",
    "cosmos": "Microsoft.DocumentDB",
    "cache": "Microsoft.Cache",
    "keyvault": "Microsoft.KeyVault",
    "acr": "Microsoft.ContainerRegistry",
    "aks": "Microsoft.ContainerService",
    "web": "Microsoft.Web",
    "cdn": "Microsoft.Cdn",
    "apim": "Microsoft.ApiManagement",
    "identity": "Microsoft.ManagedIdentity",
}
JOIN = ["Microsoft.Network/virtualNetworks/subnets/join/action"]
# What a subnet is used for: the service it is delegated to, and the smallest range that works.
# When several uses are drawn in one subnet, the first in this list keeps it.
SUBNET_USES: dict[str, tuple[Optional[str], int, str]] = {
    "general": (None, 29, "virtual machines and private endpoints"),
    "postgres": ("Microsoft.DBforPostgreSQL/flexibleServers", 28, "PostgreSQL servers"),
    "mysql": ("Microsoft.DBforMySQL/flexibleServers", 29, "MySQL servers"),
    "apps": ("Microsoft.App/environments", 27, "Container Apps"),
    "functions": ("Microsoft.App/environments", 27, "function apps"),
    "gateway": (None, 28, "Application Gateways"),
}
# Ranges AKS may use for its own services and pods. Azure reserves 172.30 and 172.31, and Docker uses 172.17.
CLUSTER_RANGES = ["10.244.0.0/16", "172.16.0.0/16", *(f"172.{n}.0.0/16" for n in range(18, 30)), "192.168.0.0/16"]


class AzureGenerator(BaseGenerator):
    cloud = "azure"
    network_word = "virtual network"
    main = {
        "scope.resource_group": ("azurerm_resource_group",),
        "network.vpc": ("azurerm_virtual_network",),
        "network.subnet": ("azurerm_subnet",),
        "network.security_group": ("azurerm_network_security_group",),
        "network.nat_gateway": ("azurerm_nat_gateway",),
        "security.kms": ("azurerm_key_vault_key",),
        "security.secret": ("azurerm_key_vault",),
        "storage.object": ("azurerm_storage_account",),
        "database.nosql": ("azurerm_cosmosdb_account",),
        "database.sql": ("azurerm_postgresql_flexible_server", "azurerm_mysql_flexible_server", "azurerm_mssql_database"),
        "database.cache": ("azurerm_managed_redis",),
        "messaging.topic": ("azurerm_servicebus_topic",),
        "messaging.queue": ("azurerm_servicebus_queue",),
        "devops.container_registry": ("azurerm_container_registry",),
        "compute.vm": ("azurerm_linux_virtual_machine",),
        "compute.autoscaling": ("azurerm_linux_virtual_machine_scale_set",),
        "compute.kubernetes": ("azurerm_kubernetes_cluster",),
        "compute.container_service": ("azurerm_container_app",),
        "compute.function": ("azurerm_function_app_flex_consumption",),
        "edge.load_balancer": ("azurerm_lb", "azurerm_application_gateway"),
        "edge.cdn": ("azurerm_cdn_frontdoor_profile",),
        "edge.api_gateway": ("azurerm_api_management",),
        "edge.dns": ("azurerm_dns_zone",),
    }

    # ------------------------------------------------------------------ setup

    def setup(self) -> None:
        m = self.m
        m.require("azurerm", "hashicorp/azurerm", self.settings.provider_versions.get("azurerm", AZURERM_VERSION))
        m.variable("subscription_id", "string", "Azure subscription ID. Leave null to use ARM_SUBSCRIPTION_ID or the Azure CLI default.", None)
        m.variable("location", "string", "Azure region to deploy into.", self.pick_region("eastus"))
        self.prefix_variable()
        m.variable("tags", "map(string)", "Tags added to every resource.", {})
        self.provider = Block("provider", ["azurerm"])
        self.provider.block("features")
        self.provider.set("subscription_id", Expr("var.subscription_id"))
        self.provider.set("resource_provider_registrations", "none")
        m.provider_blocks.append(self.provider)
        m.locals["tags"] = Expr('merge({ project = var.name_prefix, managed-by = "terraform" }, var.tags)')
        self.rp: set[str] = {PROVIDERS["network"]}
        self.stems: dict[str, str] = {}
        self.granted: dict[tuple[str, str, str], str] = {}
        self.openings: list[dict[str, Any]] = []
        self.gateways: list[tuple[Block, dict[str, Any]]] = []
        self.plan_addresses(networks=(8, 29), subnets=(8, 29))
        self.uses: dict[str, str] = {}
        order = list(SUBNET_USES)
        for c in self.comps:
            use, sub = self._use(c), self.within(self._pattern(c), "network.subnet")
            if use and sub is not None:
                self.uses[sub.id] = min(use, self.uses.get(sub.id, use), key=order.index)

    def needs(self, *keys: str) -> None:
        for k in keys:
            self.rp.add(PROVIDERS[k])

    def _common(self, block: Block, c: Optional[Component], location: bool = True) -> None:
        block.set("resource_group_name", self.rg_name(c))
        if location:
            block.set("location", Expr("var.location"))

    def _tags(self, block: Block) -> None:
        block.set("tags", Expr("local.tags"))

    # -- names

    def named(self, stem: str, limit: int = 80, end: str = "") -> Expr:
        return super().named(stem, limit, end)

    def res_name(self, c: Component, limit: int = 80, end: str = "") -> Expr:
        return super().res_name(c, limit, end)

    def _suffix(self) -> str:
        if not self.m.has("random_string", "suffix"):
            self.m.require("random", "hashicorp/random", self.settings.provider_versions.get("random", RANDOM_VERSION))
            r = self.m.resource("network", "random_string", "suffix")
            r.set("length", 6)
            r.set("special", False)
            r.set("upper", False)
        return "${random_string.suffix.result}"

    def global_name(self, stem: str, limit: int) -> Expr:
        """A name that is unique across Azure: prefix, stem and a random suffix.

        Every part has a fixed share of the length, so a long prefix can never push out the stem.
        """
        suffix = self._suffix()
        if limit >= 40:
            return Expr(f'{self.named(stem, limit - 7).text[:-1]}-{suffix}"')
        return Expr(f'"${{substr(replace(var.name_prefix, "-", ""), 0, 8)}}-{shorten(stem, limit - 16)}-{suffix}"')

    def plain_name(self, stem: str, limit: int) -> Expr:
        """The same for storage accounts and registries, which allow no hyphens."""
        suffix = self._suffix()
        keep = 8 if limit < 40 else 21
        room, plain = limit - 6 - keep, alnum(stem, 100) or "x"
        if len(plain) > room or self.stems.setdefault(plain, stem) != stem:
            plain = plain[: room - 4] + hashlib.sha256(stem.encode()).hexdigest()[:4]
        return Expr(f'"${{substr(replace(var.name_prefix, "-", ""), 0, {keep})}}{plain}{suffix}"')

    def _child_name(self, block: Block) -> str:
        """A name below a parent resource: the Terraform name, which is unique and never too short."""
        return shorten(self.stem(block), 80)

    def _client(self) -> str:
        self.m.data("security", "azurerm_client_config", "current")
        return "data.azurerm_client_config.current"

    # --------------------------------------------------------- resource groups

    def build_scope_resource_group(self, c: Component) -> None:
        rg = self.m.resource("network", "azurerm_resource_group", c.name, c)
        rg.set("name", self.res_name(c))
        rg.set("location", Expr("var.location"))
        self._tags(rg)
        self.h[c.id]["rg"] = f"azurerm_resource_group.{rg.labels[1]}"

    def rg_name(self, c: Optional[Component]) -> Expr:
        drawn = self.within(c, "scope.resource_group") if c is not None else None
        rgs = self.of("scope.resource_group")
        if drawn is None and len(rgs) == 1:
            drawn = rgs[0]
        if drawn is not None:
            return Expr(self.h[drawn.id]["rg"] + ".name")
        if "rg" not in self.h["implicit"]:
            rg = self.m.resource("network", "azurerm_resource_group", "main")
            rg.set("name", self.named("rg"))
            rg.set("location", Expr("var.location"))
            self._tags(rg)
            self.h["implicit"]["rg"] = f"azurerm_resource_group.{rg.labels[1]}.name"
            if not rgs:
                self.info("implicit-resource-group", "No resource group is drawn, so everything goes into one named after the prefix")
        return Expr(self.h["implicit"]["rg"])

    # ---------------------------------------------------------------- network

    def build_network_vpc(self, c: Component) -> None:
        v = self.m.resource("network", "azurerm_virtual_network", c.name, c)
        v.set("name", self.res_name(c, 64))
        self._common(v, c)
        v.set("address_space", [str(self.nets[c.id])])
        self._tags(v)
        self.h[c.id].update(vnet=f"azurerm_virtual_network.{v.labels[1]}", subnets=[], rg=self.rg_name(c))

    def _vpc_of(self, c: Component) -> Component:
        sub = self.within(c, "network.subnet")
        return super()._vpc_of(sub if sub is not None else c)

    def _implicit_vpc(self, reason: Component) -> Component:
        vnet = self.new_network()
        self.build_network_vpc(vnet)
        self.info("implicit-network", f'"{self.label(reason)}" needs a virtual network and none is drawn, so one was added', reason)
        return vnet

    def _add_subnet(self, vnet: Component, name: str, c: Optional[Component]) -> dict[str, Any]:
        hv = self.h[vnet.id]
        rng = (self.nets.get(c.id) if c else None) or self.next_range(vnet)
        s = self.m.resource("network", "azurerm_subnet", name, c)
        s.set("name", self.slug(c) if c else self._child_name(s))
        s.set("resource_group_name", hv["rg"])
        s.set("virtual_network_name", Expr(hv["vnet"] + ".name"))
        s.set("address_prefixes", [str(rng)])
        info = {"subnet": f"azurerm_subnet.{s.labels[1]}", "block": s, "vnet": vnet.id, "range": rng, "component": c, "use": None}
        hv["subnets"].append(info)
        return info

    def build_network_subnet(self, c: Component) -> None:
        self.h[c.id].update(self._add_subnet(self._vpc_of(c), c.name, c))
        # Both views of the subnet stay the same object, so its use is known everywhere.
        self.h[self._vpc_of(c).id]["subnets"][-1] = self.h[c.id]

    # -- which subnet a resource lives in

    def _pattern(self, c: Component) -> Component:
        """The shape that says where a scale set lives: a server drawn inside it, or the box itself."""
        if c.kind != "compute.autoscaling":
            return c
        return next((m for m in self.of("compute.vm") if m.props.get("absorbed_by") == c.id), c)

    def _private(self, c: Component) -> bool:
        """Whether a database gets a private address only: it is drawn in a network, or serves something that is."""
        clients = [self.arch.get(r.source) for r in self.relations if r.verb == "connects" and r.target == c.id]
        return self.within(c, "network.vpc", "network.subnet") is not None or any(
            k.kind in ("compute.vm", "compute.autoscaling", "compute.kubernetes") or self.within(k, "network.vpc", "network.subnet") for k in clients)

    def _private_goal(self, c: Component) -> Optional[Component]:
        """A private database this component connects to, which it can only reach from inside the network."""
        goals = [self.arch.get(r.target) for r in self.relations if r.verb == "connects" and r.source == c.id]
        return next((g for g in goals if g.cloud == "azure" and self._private(g)), None)

    def _public_lb(self, c: Component) -> bool:
        if c.props.get("public"):
            return c.flag("public")
        return any(r.target == c.id and r.verb in ("ingress", "origin", "alias") for r in self.relations)

    def _use(self, c: Component) -> Optional[str]:
        """The kind of subnet a component needs, or None when it needs no subnet."""
        if c.props.get("absorbed_by"):
            return None
        if c.kind in ("compute.vm", "compute.autoscaling"):
            return "general"
        if c.kind in ("compute.kubernetes", "compute.container_service", "compute.function"):
            if self.within(c, "network.vpc", "network.subnet") is None and self._private_goal(c) is None:
                return None
            return {"compute.container_service": "apps", "compute.function": "functions"}.get(c.kind, "general")
        if c.kind == "database.sql":
            engine = self.engine_of(c)
            return (engine if engine in SUBNET_USES else "general") if engine in DB_PORTS and self._private(c) else None
        if c.kind == "database.cache":
            return "general" if self._private(c) else None
        if c.kind == "edge.load_balancer":
            return "gateway" if c.variant == "application_gateway" else None if self._public_lb(c) else "general"
        return None

    def _place(self, c: Component) -> Optional[dict[str, Any]]:
        """The subnet of a component. Its use decides what else may live there."""
        use = self._use(c)
        if use is None:
            return None
        drawn = self.within(self._pattern(c), "network.subnet")
        if drawn is not None and self.uses[drawn.id] == use:
            return self._settle(self.h[drawn.id], use, c)
        if drawn is not None:
            key = (drawn.id, use)
            vnet, name = self._vpc_of(drawn), f"{drawn.name}_{use}"
            keeps = SUBNET_USES[self.uses[drawn.id]][2]
            self.warn("moved-subnet", f'"{self.label(c)}" cannot share a subnet with {keeps}, so it was placed in a subnet of its own next to "{self.label(drawn)}"', c)
        else:
            goal = self._private_goal(c) if self.within(c, "network.vpc") is None else None
            vnet = self.h[c.id]["home"] = self._vpc_of(goal or self._pattern(c))
            if goal is not None:
                self.info("vpc-egress", f'"{self.label(c)}" is not drawn inside a network, but "{self.label(goal)}" has only a private address, so it was connected to that network', c)
            if use == "general":
                shared = [s for s in self.h[vnet.id]["subnets"] if s["component"] is not None]
                free = [s for s in shared if self.uses.get(s["component"].id) == "general"] or [s for s in shared if s["component"].id not in self.uses]
                if free:
                    self.uses[free[0]["component"].id] = "general"
                    self.placed(c, free[:1], shared)
                    return self._settle(free[0], use, c)
            key, name = (vnet.id, use), f"{vnet.name}_{'default' if use == 'general' else use}"
        extra = self.h["extra"]
        if key not in extra:
            extra[key] = self._add_subnet(vnet, name, None)
        return self._settle(extra[key], use, c)

    def _settle(self, info: dict[str, Any], use: str, c: Component) -> dict[str, Any]:
        service, smallest, _ = SUBNET_USES[use]
        if info["use"] is None:
            info["use"] = use
            if service:
                d = info["block"].block("delegation")
                d.set("name", service.split("/")[-1])
                sd = d.block("service_delegation")
                sd.set("name", service)
                sd.set("actions", JOIN)
        if info["range"].prefixlen > smallest:
            self.warn("small-subnet", f'"{self.label(c)}" needs a subnet of /{smallest} or larger, and {info["range"]} is smaller', c)
        return info

    # -- network security groups

    def build_network_security_group(self, c: Component) -> None:
        self.h[c.id].update(nsg=self._nsg(c.name, self.res_name(c), c), used=False)

    def _nsg(self, name: str, cloud_name: Expr, c: Optional[Component]) -> str:
        nsg = self.m.resource("network", "azurerm_network_security_group", name, c)
        nsg.set("name", cloud_name)
        self._common(nsg, c)
        self._tags(nsg)
        return f"azurerm_network_security_group.{nsg.labels[1]}"

    def _own_nsg(self, c: Component) -> Optional[Component]:
        """A security group drawn directly around a server, inside its subnet. One around the subnet already guards the server."""
        server = self._pattern(c)
        box, subnet = self.within(server, "network.security_group"), self.within(server, "network.subnet")
        return None if box is None or subnet is not None and box in self.arch.ancestors(subnet) else box

    def open(self, info: dict[str, Any], port: Union[int, str], source: str, why: str, own: Optional[Component] = None, optional: bool = False) -> None:
        """Let traffic into a subnet. Traffic inside the network needs no rule, because Azure allows it by default.

        `own` is a security group drawn around the server itself. An optional
        opening only matters when the subnet has a security group anyway.
        """
        self.openings.append({"info": info, "port": str(port), "source": source, "why": why, "own": own, "optional": optional})

    def _write_firewalls(self) -> None:
        """Security groups and rules, written last because one group may cover several subnets."""
        subnets = [s for v in self.of("network.vpc") + ([self.implicit_vpc] if self.implicit_vpc else []) for s in self.h[v.id]["subnets"]]
        guard: dict[str, str] = {}
        for info in subnets:
            c = info["component"]
            box = self.within(c, "network.security_group") if c is not None else None
            if box is not None:
                self.h[box.id]["used"] = True
                guard[info["subnet"]] = self.h[box.id]["nsg"]
            elif (c is not None and c.variant == "with_nsg") or any(o["info"] is info and o["own"] is None and not o["optional"] for o in self.openings):
                name = info["subnet"].split(".", 1)[1]
                guard[info["subnet"]] = self._nsg(name, self.named(kebab(name, max_len=200), 80, "-nsg"), c)
        priority: dict[str, int] = {}
        rules: dict[tuple[str, ...], str] = {}
        for o in self.openings:
            subnet = o["info"]["subnet"]
            groups = ([self.h[o["own"].id]["nsg"]] if o["own"] is not None else []) + ([guard[subnet]] if subnet in guard else [])
            for nsg in groups:
                key = (nsg, subnet, o["source"], o["port"])
                if key in rules:
                    continue
                where = subnet.split(".", 1)[1]
                stem = f"{where}_{snake(o['source'])}_{o['port'].split('-')[0]}"
                r = self.m.resource("network", "azurerm_network_security_rule", stem if nsg == guard.get(subnet) else f"{nsg.split('.', 1)[1]}_{stem}")
                priority[nsg] = priority.get(nsg, 90) + 10
                r.set("name", shorten(f"allow-{kebab(o['source'])}-{o['port']}-{kebab(where, max_len=200)}", 80))
                r.set("priority", priority[nsg])
                r.set("direction", "Inbound")
                r.set("access", "Allow")
                r.set("protocol", "Tcp")
                r.set("source_port_range", "*")
                r.set("destination_port_range", o["port"])
                r.set("source_address_prefix", o["source"])
                r.set("destination_address_prefix", "*" if o["source"] == "GatewayManager" else str(o["info"]["range"]))
                r.set("description", clip(o["why"], 140) or None)
                r.set("resource_group_name", Expr(nsg + ".resource_group_name"))
                r.set("network_security_group_name", Expr(nsg + ".name"))
                rules[key] = f"azurerm_network_security_rule.{r.labels[1]}"
        attached: dict[str, str] = {}
        for info in subnets:
            if info["subnet"] in guard:
                assoc = self.m.resource("network", "azurerm_subnet_network_security_group_association", info["subnet"].split(".", 1)[1])
                assoc.set("subnet_id", Expr(info["subnet"] + ".id"))
                assoc.set("network_security_group_id", Expr(guard[info["subnet"]] + ".id"))
                if info["use"] == "gateway":  # Azure refuses a group that blocks the gateway's own ports, even for a moment.
                    assoc.set("depends_on", [Expr(rule) for key, rule in rules.items() if key[1] == info["subnet"]] or None)
                attached[info["subnet"]] = f"azurerm_subnet_network_security_group_association.{assoc.labels[1]}"
        for gateway, info in self.gateways:
            if info["subnet"] in attached:
                gateway.set("depends_on", [Expr(attached[info["subnet"]])])
        for box in self.of("network.security_group"):
            if not self.h[box.id]["used"]:
                self.warn("unused-firewall", f'"{self.label(box)}" contains no subnet or server, so it is not attached to anything', box)

    def build_network_nat_gateway(self, c: Component) -> None:
        vnet = self._vpc_of(c)
        first = self.h[vnet.id].setdefault("nat_shape", c)
        if first is not c:
            self.m.addresses[c.id] = list(self.m.addresses[first.id])
            return self.info("nat-merged", f'"{self.label(c)}": a subnet uses one NAT gateway, so it is the same gateway as "{self.label(first)}"', c)
        pip = self._public_ip("network", c)
        nat = self.m.resource("network", "azurerm_nat_gateway", c.name, c)
        nat.set("name", self.res_name(c))
        self._common(nat, c)
        nat.set("sku_name", "Standard")
        self._tags(nat)
        a = self.m.resource("network", "azurerm_nat_gateway_public_ip_association", c.name, c)
        a.set("nat_gateway_id", Expr(f"azurerm_nat_gateway.{nat.labels[1]}.id"))
        a.set("public_ip_address_id", Expr(pip + ".id"))
        self.h[vnet.id]["nat"] = f"azurerm_nat_gateway.{nat.labels[1]}"

    def _public_ip(self, section: str, c: Component, domain: bool = False) -> str:
        pip = self.m.resource(section, "azurerm_public_ip", c.name, c)
        pip.set("name", self.res_name(c, end="-ip"))
        self._common(pip, c)
        pip.set("allocation_method", "Static")
        pip.set("sku", "Standard")
        if domain:
            pip.set("domain_name_label", self.global_name(self.slug(c), 63))
        self._tags(pip)
        return f"azurerm_public_ip.{pip.labels[1]}"

    def build_network_internet_gateway(self, c: Component) -> None:
        self.info("default-route", f'"{self.label(c)}" needs no resource: subnets in Azure reach the internet by default', c)

    def _shared(self, key: str, what: str, c: Component) -> None:
        """A shared resource goes into the resource group of the first shape that needs it. Say so when another one is elsewhere."""
        users = self.h["shared"].setdefault(key, [c])
        if len(users) == 1 and self.rg_name(users[0]).text != self.rg_name(c).text:
            users.append(c)
            self.info("shared-resource-group", f'{what} serves several resource groups, and is in the one of "{self.label(users[0])}"', users[0])

    def _private_dns(self, c: Component, zone: str, vnet: Component) -> tuple[str, str]:
        """A private DNS zone and its link to one network. Returns both addresses."""
        name = snake(zone.replace(".", "_"))
        if not self.m.has("azurerm_private_dns_zone", name):
            z = self.m.resource("network", "azurerm_private_dns_zone", name)
            z.set("name", zone)
            z.set("resource_group_name", self.rg_name(c))
            self._tags(z)
        self._shared(name, f"The private DNS zone {zone}", c)
        links = self.h["dns_links"]
        if (name, vnet.id) not in links:
            other = any(key[0] == name for key in links)
            link = self.m.resource("network", "azurerm_private_dns_zone_virtual_network_link", f"{name}_{vnet.name}" if other else name)
            link.set("name", self.named(self.slug(vnet), 80, "-link"))
            link.set("private_dns_zone_id", Expr(f"azurerm_private_dns_zone.{name}.id"))
            link.set("virtual_network_id", Expr(self.h[vnet.id]["vnet"] + ".id"))
            link.set("registration_enabled", False)
            links[name, vnet.id] = f"azurerm_private_dns_zone_virtual_network_link.{link.labels[1]}"
        return f"azurerm_private_dns_zone.{name}", links[name, vnet.id]

    def _vnet(self, info: dict[str, Any]) -> Component:
        vnet = self.arch.get(info["vnet"]) or self.implicit_vpc
        assert vnet is not None
        return vnet

    def _private_endpoint(self, c: Component, info: dict[str, Any], target_id: Expr, subresource: str, zone: str) -> None:
        dns, _ = self._private_dns(c, zone, self._vnet(info))
        pe = self.m.resource("network", "azurerm_private_endpoint", c.name, c)
        pe.set("name", self.res_name(c, 64, "-pe"))
        self._common(pe, c)
        pe.set("subnet_id", Expr(info["subnet"] + ".id"))
        psc = pe.block("private_service_connection")
        psc.set("name", self.slug(c) + "-connection")
        psc.set("private_connection_resource_id", target_id)
        psc.set("subresource_names", [subresource])
        psc.set("is_manual_connection", False)
        g = pe.block("private_dns_zone_group")
        g.set("name", "default")
        g.set("private_dns_zone_ids", [Expr(dns + ".id")])
        self._tags(pe)

    def _stays_public(self, c: Component) -> None:
        if self.within(c, "network.vpc", "network.subnet") is not None:
            self.warn("public-service", f'"{self.label(c)}" is drawn inside a network, but drawform generates it with a public address that only accepts Entra ID sign-in. Add a private endpoint to close it', c)

    # --------------------------------------------------------------- security

    def _vault(self, c: Component) -> str:
        kv = self.m.resource("security", "azurerm_key_vault", c.name, c)
        kv.set("name", self.global_name(self.slug(c), 24))
        self._common(kv, c)
        kv.set("tenant_id", Expr(self._client() + ".tenant_id"))
        kv.set("sku_name", "standard")
        kv.set("rbac_authorization_enabled", True)
        kv.set("purge_protection_enabled", True)
        kv.set("soft_delete_retention_days", 7)
        self._tags(kv)
        self.needs("keyvault")
        self._stays_public(c)
        return f"azurerm_key_vault.{kv.labels[1]}"

    def build_security_secret(self, c: Component) -> None:
        kv = self._vault(c)
        self.h[c.id].update(vault=kv)
        self.m.output(f"{c.name}_vault_uri", Expr(kv + ".vault_uri"), f"URI of the {self.label(c)} Key Vault.")

    def build_security_kms(self, c: Component) -> None:
        kv = self._vault(c)
        officer = self.m.resource("security", "azurerm_role_assignment", f"{c.name}_deployer_crypto_officer")
        officer.set("scope", Expr(kv + ".id"))
        officer.set("role_definition_name", "Key Vault Crypto Officer")
        officer.set("principal_id", Expr(self._client() + ".object_id"))
        key = self.m.resource("security", "azurerm_key_vault_key", c.name, c)
        key.set("name", self.slug(c))
        key.set("key_vault_id", Expr(kv + ".id"))
        key.set("key_type", "RSA")
        key.set("key_size", 3072)
        key.set("key_opts", ["decrypt", "encrypt", "sign", "unwrapKey", "verify", "wrapKey"])
        rp = key.block("rotation_policy")
        rp.block("automatic").set("time_before_expiry", "P30D")
        rp.set("expire_after", "P365D")
        rp.set("notify_before_expiry", "P29D")
        key.set("depends_on", [Expr(f"azurerm_role_assignment.{officer.labels[1]}")])
        self.h[c.id].update(vault=kv, key=f"azurerm_key_vault_key.{key.labels[1]}")
        self.info("role-delay", f'"{self.label(c)}": Azure can take a few minutes to apply the role that lets Terraform create the key. If the first apply is refused, run it again', c)

    # ------------------------------------------------------------------- data

    def _storage_account(self, section: str, name: str, stem: str, c: Component, replication: str = "LRS", keys: bool = False) -> str:
        sa = self.m.resource(section, "azurerm_storage_account", name, c)
        sa.set("name", self.plain_name(stem, 24))
        self._common(sa, c)
        sa.set("account_tier", "Standard")
        sa.set("account_replication_type", replication)
        sa.set("min_tls_version", "TLS1_2")
        sa.set("https_traffic_only_enabled", True)
        sa.set("allow_nested_items_to_be_public", False)
        sa.set("shared_access_key_enabled", keys)
        sa.set("default_to_oauth_authentication", True)
        self._tags(sa)
        self.needs("storage")
        return f"azurerm_storage_account.{sa.labels[1]}"

    def build_storage_object(self, c: Component) -> None:
        sa = self._storage_account("data", c.name, self.slug(c), c, "ZRS" if c.flag("multi_az") else "LRS")
        cont = self.m.resource("data", "azurerm_storage_container", c.name, c)
        slug = self.slug(c)
        cont.set("name", slug if len(slug) >= 3 else f"{slug}-files")
        cont.set("storage_account_id", Expr(sa + ".id"))
        cont.set("container_access_type", "private")
        self.h[c.id].update(account=sa, container=f"azurerm_storage_container.{cont.labels[1]}", container_block=cont)
        self._stays_public(c)
        self.m.output(f"{c.name}_storage_account", Expr(sa + ".name"), f"Storage account of {self.label(c)}.")

    def build_database_nosql(self, c: Component) -> None:
        acc = self.m.resource("data", "azurerm_cosmosdb_account", c.name, c)
        acc.set("name", self.global_name(self.slug(c), 44))
        self._common(acc, c)
        acc.set("offer_type", "Standard")
        acc.set("kind", "GlobalDocumentDB")
        acc.set("local_authentication_enabled", False)
        acc.set("minimal_tls_version", "Tls12")
        acc.block("consistency_policy").set("consistency_level", "Session")
        geo = acc.block("geo_location")
        geo.set("location", Expr("var.location"))
        geo.set("failover_priority", 0)
        geo.set("zone_redundant", c.flag("multi_az"))
        acc.block("capabilities").set("name", "EnableServerless")
        self._tags(acc)
        addr = f"azurerm_cosmosdb_account.{acc.labels[1]}"
        db = self.m.resource("data", "azurerm_cosmosdb_sql_database", c.name, c)
        db.set("name", self.slug(c))
        db.set("resource_group_name", Expr(addr + ".resource_group_name"))
        db.set("account_name", Expr(addr + ".name"))
        cont = self.m.resource("data", "azurerm_cosmosdb_sql_container", c.name, c)
        cont.set("name", "items")
        cont.set("resource_group_name", Expr(addr + ".resource_group_name"))
        cont.set("account_name", Expr(addr + ".name"))
        cont.set("database_name", Expr(f"azurerm_cosmosdb_sql_database.{db.labels[1]}.name"))
        key = c.props.get("hash_key") or "id"
        if not re.fullmatch(r"[A-Za-z_]\w*", key):
            self.error("bad-shape-data", f'"{self.label(c)}": hash_key "{key}" is not a property name, so "id" is used', c)
            key = "id"
        cont.set("partition_key_paths", ["/" + key])
        self.needs("cosmos")
        self._stays_public(c)
        self.h[c.id].update(account=addr, database=f"azurerm_cosmosdb_sql_database.{db.labels[1]}")
        self.m.output(f"{c.name}_endpoint", Expr(addr + ".endpoint"), f"Endpoint of {self.label(c)}.")

    def _servicebus(self) -> str:
        if not self.m.has("azurerm_servicebus_namespace", "main"):
            ns = self.m.resource("messaging", "azurerm_servicebus_namespace", "main")
            ns.set("name", self.global_name("bus", 50))
            self._common(ns, None)
            ns.set("sku", "Standard")
            ns.set("local_auth_enabled", False)
            ns.set("minimum_tls_version", "1.2")
            self._tags(ns)
            self.needs("servicebus")
            self.m.output("servicebus_namespace", Expr("azurerm_servicebus_namespace.main.name"), "Service Bus namespace.")
        return "azurerm_servicebus_namespace.main"

    def build_messaging_queue(self, c: Component) -> None:
        ns = self._servicebus()
        q = self.m.resource("messaging", "azurerm_servicebus_queue", c.name, c)
        q.set("name", self.slug(c))
        q.set("namespace_id", Expr(ns + ".id"))
        if c.flag("fifo"):
            q.set("requires_session", True)
            self.info("sessions", f'"{self.label(c)}" keeps messages in order within a session. Senders must set a session ID, and readers must open sessions', c)
        self._stays_public(c)
        self.h[c.id].update(queue=f"azurerm_servicebus_queue.{q.labels[1]}", ns=ns)

    def build_messaging_topic(self, c: Component) -> None:
        ns = self._servicebus()
        t = self.m.resource("messaging", "azurerm_servicebus_topic", c.name, c)
        t.set("name", self.slug(c))
        t.set("namespace_id", Expr(ns + ".id"))
        self._stays_public(c)
        self.h[c.id].update(topic=f"azurerm_servicebus_topic.{t.labels[1]}", ns=ns)

    def build_devops_container_registry(self, c: Component) -> None:
        r = self.m.resource("compute", "azurerm_container_registry", c.name, c)
        r.set("name", self.plain_name(self.slug(c), 50))
        self._common(r, c)
        r.set("sku", "Basic")
        r.set("admin_enabled", False)
        self._tags(r)
        self.needs("acr")
        self._stays_public(c)
        addr = f"azurerm_container_registry.{r.labels[1]}"
        self.h[c.id].update(acr=addr)
        self.m.output(f"{c.name}_login_server", Expr(addr + ".login_server"), f"Login server of {self.label(c)}.")

    # -- SQL databases

    def engine_of(self, c: Component) -> str:
        return {"mssql": "sqlserver", "postgresql": "postgres", "mysql": "mysql"}.get(c.variant or "") or super().engine_of(c)

    def _db_admin(self) -> tuple[Expr, Expr, Expr]:
        oid = self.m.variable("db_admin_object_id", "string", "Object ID of the Entra ID user, group or service principal that administers the databases.", has_default=False)
        name = self.m.variable("db_admin_name", "string", "Display name (or UPN) of that database administrator.", has_default=False)
        kind = self.m.variable("db_admin_type", "string", "Type of the database administrator: User, Group or ServicePrincipal.", "User")
        return oid, name, kind

    def _next_size(self, c: Component, key: str, offered: list[int], default: int, unit: str) -> int:
        """The smallest size on offer that holds what the diagram asks for."""
        wanted = c.int_prop(key, default)
        size = next((n for n in offered if n >= wanted), offered[-1])
        if size != wanted:
            self.warn("adjusted-option", f'"{self.label(c)}": Azure offers {key} in fixed sizes, so {size} {unit} is used instead of {wanted}', c)
        return size

    def _db_version(self, c: Component, engine: str) -> str:
        offered = SQL_VERSIONS[engine]
        default = next(iter(offered.values()))
        text = c.props.get("engine_version")
        if not text:
            return default
        found = offered.get(text) or offered.get(".".join(text.split(".")[:2])) or offered.get(text.split(".")[0])
        if not found:
            self.error("bad-shape-data", f'"{self.label(c)}": Azure has no {engine} version "{text}", so {default} is used', c)
        return found or default

    def _server_sku(self, c: Component, ha: bool) -> tuple[str, bool]:
        """Machine size with its tier in front, and whether it can have a standby server."""
        default = "GP_Standard_D2ds_v5" if ha else "B_Standard_B1ms"
        text = c.props.get("size")
        if not text:
            return default, ha
        m = re.fullmatch(r"(?:(?:b|gp|mo)_)?standard_([bde])(\d+\w*)", text.strip().lower())
        if not m:
            self.error("bad-shape-data", f'"{self.label(c)}": size "{text}" is not a machine size for this database, so {default} is used', c)
            return default, ha
        family = m.group(1).upper()
        if ha and family == "B":
            self.warn("adjusted-option", f'"{self.label(c)}": burstable sizes cannot have a standby server, so multi_az has no effect with {text}', c)
        return f"{ {'B': 'B', 'D': 'GP', 'E': 'MO'}[family]}_Standard_{family}{m.group(2)}", ha and family != "B"

    def _in_own_network(self, s: Block, info: dict[str, Any], c: Component, domain: str) -> None:
        dns, link = self._private_dns(c, f"{self.slug(c)}.private.{domain}", self._vnet(info))
        s.set("delegated_subnet_id", Expr(info["subnet"] + ".id"))
        s.set("private_dns_zone_id", Expr(dns + ".id"))
        s.set("depends_on", [Expr(link)])

    def build_database_sql(self, c: Component) -> None:
        engine = self.engine_of(c)
        if engine == "mariadb":
            return self.skip(c, "unsupported-engine", f'"{self.label(c)}" uses MariaDB. Azure Database for MariaDB is retired, so set shape data engine to mysql or postgres')
        if engine not in DB_PORTS:
            return self.skip(c, "unsupported-engine", f'"{self.label(c)}" uses {engine}. Set shape data engine to postgres, mysql or sqlserver')
        info = self._place(c)
        host = {"postgres": self._postgres, "mysql": self._mysql, "sqlserver": self._mssql}[engine](c, info)
        self.h[c.id].update(host=host, port=DB_PORTS[engine], engine=engine, net=info["vnet"] if info else None)
        self.m.output(f"{c.name}_fqdn", host, f"Hostname of {self.label(c)}.")

    def _postgres(self, c: Component, info: Optional[dict[str, Any]]) -> Expr:
        self.needs("postgres")
        client = self._client()
        s = self.m.resource("data", "azurerm_postgresql_flexible_server", c.name, c)
        s.set("name", self.global_name(self.slug(c), 63))
        self._common(s, c)
        s.set("version", self._db_version(c, "postgres"))
        sku, ha = self._server_sku(c, c.flag("multi_az"))
        s.set("sku_name", sku)
        s.set("storage_mb", self._next_size(c, "storage_gb", POSTGRES_STORAGE, 32, "GB") * 1024)
        s.set("backup_retention_days", 7)
        auth = s.block("authentication")
        auth.set("active_directory_auth_enabled", True)
        auth.set("password_auth_enabled", False)
        auth.set("tenant_id", Expr(client + ".tenant_id"))
        if ha:
            s.block("high_availability").set("mode", "ZoneRedundant")
        s.set("public_network_access_enabled", info is None)
        if info is not None:
            self._in_own_network(s, info, c, "postgres.database.azure.com")
        s.block("lifecycle").set("ignore_changes", [Expr("zone"), Expr("high_availability[0].standby_availability_zone")])
        self._tags(s)
        addr = f"azurerm_postgresql_flexible_server.{s.labels[1]}"
        oid, admin_name, admin_type = self._db_admin()
        adm = self.m.resource("data", "azurerm_postgresql_flexible_server_active_directory_administrator", c.name, c)
        adm.set("server_name", Expr(addr + ".name"))
        adm.set("resource_group_name", Expr(addr + ".resource_group_name"))
        adm.set("tenant_id", Expr(client + ".tenant_id"))
        adm.set("object_id", oid)
        adm.set("principal_name", admin_name)
        adm.set("principal_type", admin_type)
        db = self.m.resource("data", "azurerm_postgresql_flexible_server_database", c.name, c)
        db.set("name", database_name(c))
        db.set("server_id", Expr(addr + ".id"))
        db.set("charset", "UTF8")
        db.set("collation", "en_US.utf8")
        self.h[c.id].update(server=addr, fw="azurerm_postgresql_flexible_server_firewall_rule")
        return Expr(addr + ".fqdn")

    def _mysql(self, c: Component, info: Optional[dict[str, Any]]) -> Expr:
        self.needs("mysql")
        self.m.require("random", "hashicorp/random", self.settings.provider_versions.get("random", RANDOM_VERSION))
        pw = self.m.resource("data", "random_password", c.name, c)
        pw.set("length", 32)
        pw.set("special", True)
        # Azure wants three of the four kinds of character.
        for kind in ("min_lower", "min_upper", "min_numeric"):
            pw.set(kind, 1)
        s = self.m.resource("data", "azurerm_mysql_flexible_server", c.name, c)
        s.set("name", self.global_name(self.slug(c), 63))
        self._common(s, c)
        s.set("version", self._db_version(c, "mysql"))
        sku, ha = self._server_sku(c, c.flag("multi_az"))
        s.set("sku_name", sku)
        s.set("administrator_login", "dbadmin")
        s.set("administrator_password", Expr(f"random_password.{pw.labels[1]}.result"))
        s.set("backup_retention_days", 7)
        if c.props.get("storage_gb"):
            s.block("storage").set("size_gb", self.bounded(c, "storage_gb", 20, 20, 16384))
        if ha:
            s.block("high_availability").set("mode", "ZoneRedundant")
        if info is not None:
            self._in_own_network(s, info, c, "mysql.database.azure.com")
        s.block("lifecycle").set("ignore_changes", [Expr("zone"), Expr("high_availability[0].standby_availability_zone")] if ha else [Expr("zone")])
        self._tags(s)
        addr = f"azurerm_mysql_flexible_server.{s.labels[1]}"
        db = self.m.resource("data", "azurerm_mysql_flexible_database", c.name, c)
        db.set("name", database_name(c))
        db.set("resource_group_name", Expr(addr + ".resource_group_name"))
        db.set("server_name", Expr(addr + ".name"))
        db.set("charset", "utf8mb4")
        db.set("collation", "utf8mb4_unicode_ci")
        self.warn("password-in-state", f'"{self.label(c)}": MySQL flexible server needs an admin password, so one is generated and kept in Terraform state. Protect the state file', c)
        self.h[c.id].update(server=addr, fw="azurerm_mysql_flexible_server_firewall_rule")
        return Expr(addr + ".fqdn")

    def _mssql(self, c: Component, info: Optional[dict[str, Any]]) -> Expr:
        self.needs("sql")
        oid, admin_name, _ = self._db_admin()
        s = self.m.resource("data", "azurerm_mssql_server", c.name, c)
        s.set("name", self.global_name(self.slug(c), 63))
        self._common(s, c)
        s.set("version", "12.0")
        s.set("minimum_tls_version", "1.2")
        s.set("public_network_access_enabled", info is None)
        ad = s.block("azuread_administrator")
        ad.set("login_username", admin_name)
        ad.set("object_id", oid)
        ad.set("azuread_authentication_only", True)
        s.block("identity").set("type", "SystemAssigned")
        self._tags(s)
        addr = f"azurerm_mssql_server.{s.labels[1]}"
        db = self.m.resource("data", "azurerm_mssql_database", c.name, c)
        db.set("name", database_name(c))
        db.set("server_id", Expr(addr + ".id"))
        redundant = c.flag("multi_az")
        default = "GP_Gen5_2" if redundant else "S0"
        sku = c.props.get("size") or default
        if not re.fullmatch(r"Basic|S\d{1,2}|P\d{1,2}|(?:GP|BC|HS)(?:_S)?_[A-Za-z0-9]+_\d+", sku):
            self.error("bad-shape-data", f'"{self.label(c)}": size "{sku}" is not an Azure SQL service level such as S0 or GP_Gen5_2, so {default} is used', c)
            sku = default
        if redundant and re.match(r"Basic|S\d", sku):
            self.warn("adjusted-option", f'"{self.label(c)}": {sku} cannot be spread over zones, so multi_az has no effect with it', c)
            redundant = False
        db.set("sku_name", sku)
        if c.props.get("storage_gb"):
            top = 2 if sku == "Basic" else 250 if re.match(r"S\d", sku) else 1024
            offered = [n for n in STANDARD_SQL_STORAGE if n <= top] + ([500, 750, 1024] if top == 1024 else [])
            db.set("max_size_gb", self._next_size(c, "storage_gb", offered, 2, "GB"))
        db.set("zone_redundant", redundant)
        self._tags(db)
        if info is not None:
            self._private_endpoint(c, info, Expr(addr + ".id"), "sqlServer", "privatelink.database.windows.net")
        self.h[c.id].update(server=addr, fw="azurerm_mssql_firewall_rule")
        return Expr(addr + ".fully_qualified_domain_name")

    def build_database_cache(self, c: Component) -> None:
        engine = c.props.get("engine") or "redis"
        if engine != "redis":
            return self.skip(c, "unsupported-engine", f'"{self.label(c)}" uses {engine}. drawform generates Azure Managed Redis only. Set shape data engine=redis if that fits')
        self.needs("cache")
        info = self._place(c)
        r = self.m.resource("data", "azurerm_managed_redis", c.name, c)
        r.set("name", self.global_name(self.slug(c), 60))
        self._common(r, c)
        sku = c.props.get("size") or "Balanced_B0"
        if not re.fullmatch(r"Balanced_B\d+|ComputeOptimized_X\d+|MemoryOptimized_M\d+|FlashOptimized_A\d+", sku):
            self.error("bad-shape-data", f'"{self.label(c)}": size "{sku}" is not a Managed Redis size such as Balanced_B1, so Balanced_B0 is used', c)
            sku = "Balanced_B0"
        r.set("sku_name", sku)
        r.set("high_availability_enabled", c.flag("multi_az"))
        r.set("public_network_access", "Enabled" if info is None else "Disabled")
        dd = r.block("default_database")
        dd.set("access_keys_authentication_enabled", False)
        dd.set("client_protocol", "Encrypted")
        self._tags(r)
        addr = f"azurerm_managed_redis.{r.labels[1]}"
        if info is not None:
            self._private_endpoint(c, info, Expr(addr + ".id"), "redisEnterprise", "privatelink.redis.azure.net")
        self.h[c.id].update(redis=addr, host=Expr(addr + ".hostname"), port=10000, net=info["vnet"] if info else None)
        self.info("managed-redis", f'"{self.label(c)}" uses Azure Managed Redis, which replaces Azure Cache for Redis for new deployments', c)
        self.m.output(f"{c.name}_hostname", Expr(addr + ".hostname"), f"Hostname of {self.label(c)}.")

    # ---------------------------------------------------------------- compute

    def _ssh_key(self) -> Expr:
        return self.m.variable("ssh_public_key", "string", "SSH public key for the admin user on Linux virtual machines.", has_default=False)

    def _vm_size(self, c: Component, default: str) -> str:
        size = c.props.get("size")
        if size and not re.fullmatch(r"(?:standard|basic)_[a-z]+\d\w*(?:-\w+)*", size.lower()):
            self.error("bad-shape-data", f'"{self.label(c)}": size "{size}" is not an Azure machine size such as {default}, so {default} is used', c)
            size = None
        return size or default

    def _machine_image(self, block: Block, c: Component, size: str) -> None:
        """The disk image, with secure boot where the image is known to support it."""
        arm = bool(re.match(r"standard_[a-z]+\d+(?:-\d+)?[a-z]*p", size.lower()))
        image = c.props.get("image") or ""
        if image.lower().startswith("/subscriptions/"):
            return block.set("source_image_id", image)
        parts = image.split(":")
        if image and (len(parts) != 4 or not all(parts)):
            self.error("bad-shape-data", f'"{self.label(c)}": image "{image}" is neither publisher:offer:sku:version nor an image resource ID, so Ubuntu 24.04 is used', c)
        if len(parts) != 4 or not all(parts):
            parts = ["Canonical", "ubuntu-24_04-lts", "server-arm64" if arm else "server", "latest"]
            if not image:
                self.info("placeholder-image", f'"{self.label(c)}" starts plain Ubuntu 24.04 with nothing listening. Set shape data image=publisher:offer:sku:version or install your software', c)
            if not arm:
                block.set("secure_boot_enabled", True)
                block.set("vtpm_enabled", True)
        ref = block.block("source_image_reference")
        for key, value in zip(("publisher", "offer", "sku", "version"), parts):
            ref.set(key, value)

    def _zone(self, c: Component) -> Optional[str]:
        letter = c.props.get("zone")
        if letter and letter not in "abc":
            self.warn("bad-zone", f'"{self.label(c)}": Azure regions have zones 1 to 3 at most, so its zone was ignored', c)
            return None
        return str("abc".index(letter) + 1) if letter else None

    def _login(self, block: Block) -> None:
        block.set("admin_username", "azureuser")
        block.set("disable_password_authentication", True)
        key = block.block("admin_ssh_key")
        key.set("username", "azureuser")
        key.set("public_key", self._ssh_key())

    def build_compute_vm(self, c: Component) -> None:
        if c.props.get("absorbed_by"):
            return
        self.needs("compute")
        info = self._place(c)
        assert info is not None
        pip = self._public_ip("compute", c) if self._public_ingress(c) else None
        nic = self.m.resource("compute", "azurerm_network_interface", c.name, c)
        nic.set("name", self.res_name(c, 80, "-nic"))
        self._common(nic, c)
        ipc = nic.block("ip_configuration")
        ipc.set("name", "internal")
        ipc.set("subnet_id", Expr(info["subnet"] + ".id"))
        ipc.set("private_ip_address_allocation", "Dynamic")
        if pip:
            ipc.set("public_ip_address_id", Expr(pip + ".id"))
        self._tags(nic)
        nic_addr = f"azurerm_network_interface.{nic.labels[1]}"
        size = self._vm_size(c, "Standard_B2s")
        vm = self.m.resource("compute", "azurerm_linux_virtual_machine", c.name, c)
        vm.set("name", self.res_name(c, 64))
        self._common(vm, c)
        vm.set("size", size)
        vm.set("zone", self._zone(c))
        vm.set("network_interface_ids", [Expr(nic_addr + ".id")])
        self._login(vm)
        od = vm.block("os_disk")
        od.set("caching", "ReadWrite")
        od.set("storage_account_type", "StandardSSD_LRS")
        if c.props.get("storage_gb"):
            od.set("disk_size_gb", self.bounded(c, "storage_gb", 30, 30, 4095))
        self._machine_image(vm, c, size)
        vm.block("identity").set("type", "SystemAssigned")
        self._tags(vm)
        addr = f"azurerm_linux_virtual_machine.{vm.labels[1]}"
        own = self._own_nsg(c)
        if own is not None:
            self.h[own.id]["used"] = True
            a = self.m.resource("network", "azurerm_network_interface_security_group_association", c.name, c)
            a.set("network_interface_id", Expr(nic_addr + ".id"))
            a.set("network_security_group_id", Expr(self.h[own.id]["nsg"] + ".id"))
        self.h[c.id].update(vm=addr, nic=nic_addr, principal=Expr(addr + ".identity[0].principal_id"), info=info, net=info["vnet"],
                            port=self.port_of(c, 80), pip=pip, own=own, balanced={})
        self.m.output(f"{c.name}_private_ip", Expr(addr + ".private_ip_address"), f"Private IP of {self.label(c)}.")

    def build_compute_autoscaling(self, c: Component) -> None:
        self.needs("compute", "insights")
        members = [m for m in self.of("compute.vm") if m.props.get("absorbed_by") == c.id]
        self.one_subnet(c, members)
        info = self._place(c)
        assert info is not None
        low, want, high = scaling(c, max(len(members), 1), max(2 * len(members), 2), max(len(members), 1))
        size = self._vm_size(c, "Standard_B2s")
        ss = self.m.resource("compute", "azurerm_linux_virtual_machine_scale_set", c.name, c)
        ss.set("name", self.res_name(c, 58))  # Azure names the servers after it, which leaves 58 characters.
        self._common(ss, c)
        ss.set("sku", size)
        ss.set("instances", want)
        ss.set("zones", sorted({z for z in map(self._zone, members or [c]) if z}) or None)
        ss.set("upgrade_mode", "Manual")
        self._login(ss)
        self._machine_image(ss, c, size)
        od = ss.block("os_disk")
        od.set("caching", "ReadWrite")
        od.set("storage_account_type", "StandardSSD_LRS")
        if c.props.get("storage_gb"):
            od.set("disk_size_gb", self.bounded(c, "storage_gb", 30, 30, 4095))
        ni = ss.block("network_interface")
        ni.set("name", "primary")
        ni.set("primary", True)
        own = self._own_nsg(c)
        if own is not None:
            self.h[own.id]["used"] = True
            ni.set("network_security_group_id", Expr(self.h[own.id]["nsg"] + ".id"))
        ipc = ni.block("ip_configuration")
        ipc.set("name", "internal")
        ipc.set("primary", True)
        ipc.set("subnet_id", Expr(info["subnet"] + ".id"))
        ss.block("identity").set("type", "SystemAssigned")
        ss.block("lifecycle").set("ignore_changes", [Expr("instances")])
        self._tags(ss)
        addr = f"azurerm_linux_virtual_machine_scale_set.{ss.labels[1]}"
        auto = self.m.resource("compute", "azurerm_monitor_autoscale_setting", c.name, c)
        auto.set("name", self.res_name(c))
        self._common(auto, c)
        auto.set("target_resource_id", Expr(addr + ".id"))
        prof = auto.block("profile")
        prof.set("name", "cpu")
        cap = prof.block("capacity")
        cap.set("default", want)
        cap.set("minimum", low)
        cap.set("maximum", high)
        for direction, op, threshold in (("Increase", "GreaterThan", 70), ("Decrease", "LessThan", 30)):
            rule = prof.block("rule")
            mt = rule.block("metric_trigger")
            mt.set("metric_name", "Percentage CPU")
            mt.set("metric_resource_id", Expr(addr + ".id"))
            mt.set("time_grain", "PT1M")
            mt.set("statistic", "Average")
            mt.set("time_window", "PT5M")
            mt.set("time_aggregation", "Average")
            mt.set("operator", op)
            mt.set("threshold", threshold)
            sa = rule.block("scale_action")
            sa.set("direction", direction)
            sa.set("type", "ChangeCount")
            sa.set("value", "1")
            sa.set("cooldown", "PT5M")
        self._tags(auto)
        self.h[c.id].update(vmss=addr, ipc=ipc, principal=Expr(addr + ".identity[0].principal_id"), info=info, net=info["vnet"],
                            port=self.port_of(c, 80), pip=None, own=own, balanced={})
        for m in members:
            self.h[m.id].update(self.h[c.id])

    def build_compute_kubernetes(self, c: Component) -> None:
        # The cluster's own ranges may not overlap any network it could ever talk to.
        free = [r for r in CLUSTER_RANGES if not any(ipaddress.ip_network(r).overlaps(net) for net in self.nets.values())]
        if len(free) < 2:
            return self.skip(c, "no-address-space", f'"{self.label(c)}": the drawn networks leave no private range for the cluster\'s pods and services. Draw smaller ranges')
        self.needs("aks", "compute", "identity")
        info = self._place(c)
        k = self.m.resource("compute", "azurerm_kubernetes_cluster", c.name, c)
        k.set("name", self.res_name(c, 63))
        self._common(k, c)
        k.set("dns_prefix", self.res_name(c, 54))
        k.set("node_resource_group", self.res_name(c, 80, "-nodes"))
        k.set("kubernetes_version", c.props.get("version"))
        k.set("oidc_issuer_enabled", True)
        k.set("workload_identity_enabled", True)
        pool = k.block("default_node_pool")
        pool.set("name", "system")
        pool.set("vm_size", self._vm_size(c, "Standard_D2s_v5"))
        if c.props.get("min") or c.props.get("max"):
            low, _, high = scaling(c, 1, 5, 2)
            pool.set("auto_scaling_enabled", True)
            pool.set("min_count", max(low, 1))
            pool.set("max_count", max(high, low, 1))
        else:
            pool.set("node_count", self.bounded(c, "count", 2, 1, 1000))
        if info is not None:
            pool.set("vnet_subnet_id", Expr(info["subnet"] + ".id"))
        pool.block("upgrade_settings").set("max_surge", "10%")
        k.block("identity").set("type", "SystemAssigned")
        npf = k.block("network_profile")
        npf.set("network_plugin", "azure")
        npf.set("network_plugin_mode", "overlay")
        npf.set("pod_cidr", free[0])
        npf.set("service_cidr", free[1])
        npf.set("dns_service_ip", str(ipaddress.ip_network(free[1])[10]))
        k.block("node_provisioning_profile").set("mode", "Manual")
        self._tags(k)
        addr = f"azurerm_kubernetes_cluster.{k.labels[1]}"
        self.h[c.id].update(aks=addr, principal=Expr(addr + ".kubelet_identity[0].object_id"), info=info, net=info["vnet"] if info else None)
        if info is not None:
            self._assign(Expr(info["subnet"] + ".id"), "Network Contributor", Expr(addr + ".identity[0].principal_id"), f"{c.name}_network")
        self.info("workload-identity", f'"{self.label(c)}": grants from connectors go to the kubelet identity, which every pod can use. Use Workload Identity for per-pod access', c)
        self.info("public-endpoint", f'"{self.label(c)}": the Kubernetes API is reachable from the internet and protected by its credentials. Limit it with tf.api_server_access_profile.authorized_ip_ranges', c)
        self.m.output(f"{c.name}_cluster_name", Expr(addr + ".name"), f"Name of the {self.label(c)} cluster.")

    def _logs(self) -> str:
        if not self.m.has("azurerm_log_analytics_workspace", "main"):
            w = self.m.resource("compute", "azurerm_log_analytics_workspace", "main")
            w.set("name", self.named("logs", 63))
            self._common(w, None)
            w.set("sku", "PerGB2018")
            w.set("retention_in_days", 30)
            self._tags(w)
            self.needs("logs")
        return "azurerm_log_analytics_workspace.main"

    def _environment(self, c: Component, info: Optional[dict[str, Any]]) -> str:
        """Apps in one subnet share an environment, and so do all apps outside a network."""
        key = info["subnet"] if info else ""
        if key not in self.h["environments"]:
            name = info["subnet"].split(".", 1)[1] if info else "main"
            env = self.m.resource("compute", "azurerm_container_app_environment", name)
            env.set("name", self.named(kebab(name, max_len=200), 60, "-env"))
            self._common(env, c)
            env.set("logs_destination", "log-analytics")
            env.set("log_analytics_workspace_id", Expr(self._logs() + ".id"))
            if info is not None:
                env.set("infrastructure_subnet_id", Expr(info["subnet"] + ".id"))
            wp = env.block("workload_profile")
            wp.set("name", "Consumption")
            wp.set("workload_profile_type", "Consumption")
            self._tags(env)
            self.needs("app")
            self.h["environments"][key] = f"azurerm_container_app_environment.{env.labels[1]}"
        self._shared(self.h["environments"][key], "The Container Apps environment", c)
        return self.h["environments"][key]

    def _cpu_memory(self, c: Component) -> tuple[float, str]:
        """vCPUs and memory, which Container Apps only sells in quarter steps of 1 CPU to 2 GB."""
        cpu, mb = float(c.props.get("cpu") or 0), c.int_prop("memory", 0)
        steps = min(max(-(-cpu // 0.25), -(-mb // 512), 1), 16) if cpu or mb else 2
        got = steps * 0.25, int(steps * 512)
        if cpu and got[0] != cpu or mb and got[1] != mb:
            self.warn("adjusted-option", f'"{self.label(c)}": Container Apps pairs each CPU with 2 GB of memory, so {got[0]:g} CPU with {got[1]} MB is used', c)
        return got[0], f"{got[1] / 1024:g}Gi"

    def build_compute_container_service(self, c: Component) -> None:
        info = self._place(c)
        env = self._environment(c, info)
        app = self.m.resource("compute", "azurerm_container_app", c.name, c)
        app.set("name", self.res_name(c, 32))
        app.set("container_app_environment_id", Expr(env + ".id"))
        app.set("resource_group_name", self.rg_name(c))
        app.set("revision_mode", "Single")
        app.set("workload_profile_name", "Consumption")
        ident = app.block("identity")
        ident.set("type", "SystemAssigned")
        t = app.block("template")
        low, want, high = scaling(c, 0, 10)
        t.set("min_replicas", want if c.props.get("count") and not c.props.get("min") else low)
        t.set("max_replicas", max(high, 1))
        cont = t.block("container")
        cont.set("name", self.slug(c, 30))
        image = c.props.get("image")
        cont.set("image", image or "mcr.microsoft.com/k8se/quickstart:latest")
        if not image:
            self.info("placeholder-image", f'"{self.label(c)}" runs Microsoft\'s quickstart image. Set shape data image=... to deploy your own', c)
        cpu, memory = self._cpu_memory(c)
        cont.set("cpu", cpu)
        cont.set("memory", memory)
        # Callers always arrive on port 443, so only the routes behind it say where the container listens.
        ports = self.connector_ports(c, "routes", "origin")
        ing = app.block("ingress")
        ing.set("external_enabled", False)
        port = c.int_prop("port", min(ports) if ports else 80)
        ing.set("target_port", port)
        self.listens[c.id].add(port)
        tw = ing.block("traffic_weight")
        tw.set("percentage", 100)
        tw.set("latest_revision", True)
        self._tags(app)
        addr = f"azurerm_container_app.{app.labels[1]}"
        self.h[c.id].update(container=cont, identity=ident, block=app, ingress=ing, settings={}, callers={}, info=info, net=info["vnet"] if info else None,
                            principal=Expr(addr + ".identity[0].principal_id"), fqdn=Expr(addr + ".ingress[0].fqdn"))
        self.m.output(f"{c.name}_fqdn", Expr(addr + ".ingress[0].fqdn"), f"Hostname of {self.label(c)}.")

    def build_compute_function(self, c: Component) -> None:
        runtime = self.runtime_of(c, RUNTIMES)
        if runtime is None:
            return
        self.needs("web", "storage")
        info = self._place(c)
        # The Functions host cannot use a managed identity for this account yet, so it gets a key and an account of its own.
        # https://github.com/hashicorp/terraform-provider-azurerm/issues/29149
        sa = self._storage_account("compute", f"{c.name}_host", f"{self.slug(c)}-fn", c, keys=True)
        cont = self.m.resource("compute", "azurerm_storage_container", f"{c.name}_deployments", c)
        cont.set("name", "deployments")
        cont.set("storage_account_id", Expr(sa + ".id"))
        cont.set("container_access_type", "private")
        plan = self.m.resource("compute", "azurerm_service_plan", c.name, c)
        plan.set("name", self.res_name(c, 60, "-plan"))
        self._common(plan, c)
        plan.set("os_type", "Linux")
        plan.set("sku_name", "FC1")
        self._tags(plan)
        fn = self.m.resource("compute", "azurerm_function_app_flex_consumption", c.name, c)
        fn.set("name", self.global_name(self.slug(c), 60))
        self._common(fn, c)
        fn.set("service_plan_id", Expr(f"azurerm_service_plan.{plan.labels[1]}.id"))
        fn.set("storage_container_type", "blobContainer")
        fn.set("storage_container_endpoint", Expr(f'"${{{sa}.primary_blob_endpoint}}${{azurerm_storage_container.{cont.labels[1]}.name}}"'))
        fn.set("storage_authentication_type", "StorageAccountConnectionString")
        fn.set("storage_access_key", Expr(sa + ".primary_access_key"))
        fn.set("runtime_name", {"dotnet": "dotnet-isolated"}.get(runtime[0], runtime[0]))
        fn.set("runtime_version", runtime[1])
        fn.set("maximum_instance_count", self.bounded(c, "max", 40, 1, 1000))
        fn.set("instance_memory_in_mb", self._next_size(c, "memory", FUNCTION_MEMORY, 2048, "MB"))
        fn.set("https_only", True)
        if info is not None:
            self.needs("app")
            fn.set("virtual_network_subnet_id", Expr(info["subnet"] + ".id"))
        fn.block("site_config")
        fn.block("identity").set("type", "SystemAssigned")
        self._tags(fn)
        addr = f"azurerm_function_app_flex_consumption.{fn.labels[1]}"
        self.h[c.id].update(block=fn, principal=Expr(addr + ".identity[0].principal_id"), settings={}, callers={}, fqdn=Expr(addr + ".default_hostname"),
                            info=info, net=info["vnet"] if info else None)
        self.info("function-code", f'"{self.label(c)}": Terraform creates the Function App without code. Declare its triggers in the code and deploy it with func azure functionapp publish. HTTP triggers ask for a key unless their authLevel is anonymous', c)
        self.warn("key-in-state", f'"{self.label(c)}": the Functions host needs a storage key, so the key of its own storage account is kept in Terraform state. Protect the state file', c)
        self.m.output(f"{c.name}_hostname", Expr(addr + ".default_hostname"), f"Hostname of {self.label(c)}.")

    # ------------------------------------------------------------------- edge

    def _from(self, c: Component, verb: str) -> list[tuple[Relation, Component]]:
        return [(r, self.arch.get(r.target)) for r in self.relations if r.source == c.id and r.verb == verb]

    def _cannot_route(self, lb: Component, dst: Component) -> Optional[str]:
        """Why a load balancer or Application Gateway cannot send traffic to a component, or None."""
        gateway = lb.variant == "application_gateway"
        if dst.id in self.skipped:
            return "one end was not generated"
        if dst.kind in ("compute.vm", "compute.autoscaling"):
            home = self.h[lb.id].get("net")
            return None if home in (None, self.h[dst.id]["net"]) else "they are in different virtual networks, and drawform does not generate peering"
        if dst.kind in ("compute.container_service", "compute.function"):
            return None if gateway else "an Azure Load Balancer only reaches virtual machines and scale sets. Use an Application Gateway for apps and functions"
        return f"{'an Application Gateway' if gateway else 'an Azure Load Balancer'} cannot route to {KINDS[dst.kind].title}"

    def _target_port(self, rel: Relation, dst: Component) -> int:
        return 443 if dst.kind in ("compute.container_service", "compute.function") else int(rel.props.get("port") or self.h[dst.id]["port"])

    def build_edge_load_balancer(self, c: Component) -> None:
        hl = self.h[c.id]
        gateway, public = c.variant == "application_gateway", self._public_lb(c)
        reachable = [d for _, d in self._from(c, "routes") if not self._cannot_route(c, d)]
        if reachable:
            servers = [d for d in reachable if "net" in self.h[d.id] and d.kind in ("compute.vm", "compute.autoscaling")]
            hl["net"] = self.h[servers[0].id]["net"] if public and not gateway else self._vpc_of(c).id
        routed = [(r, d) for r, d in self._from(c, "routes") if not self._cannot_route(c, d)]
        if not routed:
            return self.skip(c, "lb-without-targets", f'"{self.label(c)}" has no target it can reach, so it was not generated. Connect it to a server{", an app or a function" if gateway else ""} in the same network')
        inbound = [r for r in self.relations if r.target == c.id]
        stated = c.int_prop("port", 0) or min((int(r.props["port"]) for r in inbound if r.verb == "ingress" and r.props.get("port")), default=0)
        encrypted = stated == 443 or c.props.get("protocol") == "https" or any(r.props.get("protocol") == "https" for r in inbound)
        ports = {self._target_port(r, d) for r, d in routed}
        if gateway:
            if encrypted:
                self.warn("https-not-generated", f'"{self.label(c)}" is drawn with HTTPS, but drawform generates an HTTP listener. Add a certificate and an HTTPS listener before sending real traffic', c)
            main = 0
            front = 80 if encrypted or not stated else stated
        else:
            stated = stated or (443 if encrypted else 0)
            main = min(ports, key=lambda p: (p != stated, p not in (80, 443), p))
            front = stated or (80 if public and len(ports) == 1 and main in WEB_PORTS else main)
            if front == 443:
                self.info("tls-passthrough", f'"{self.label(c)}" passes TLS through, so its targets must hold the certificate', c)
        pip = None
        if public or gateway:  # An Application Gateway cannot exist without one, even when it only listens inside.
            pip = self._public_ip("edge", c, domain=public)
        if public:
            self.m.output(f"{c.name}_ip", Expr(f"{pip}.ip_address"), f"Public IP of {self.label(c)}.")
        else:
            self.info("internal-lb", f'"{self.label(c)}" only listens inside its network, because nothing on the internet is drawn as calling it. Set shape data public=true to change that', c)
        cdn_only = not c.props.get("public") and {r.verb for r in inbound} == {"origin"}
        hl.update(public=public, gateway=gateway, front=front, main=main, pip=pip, source="AzureFrontDoor.Backend" if cdn_only else "Internet", pools={}, patterns={}, default=None,
                  info=self._place(c))

    def build_edge_cdn(self, c: Component) -> None:
        if all(self._cannot_serve(o) for _, o in self._from(c, "origin")):
            return self.skip(c, "cdn-without-origin", f'"{self.label(c)}" has no origin it can use, so it was not generated. Connect it to a storage account, an app, a function or a public load balancer')
        self.needs("cdn")
        p = self.m.resource("edge", "azurerm_cdn_frontdoor_profile", c.name, c)
        p.set("name", self.res_name(c))
        p.set("resource_group_name", self.rg_name(c))
        p.set("sku_name", "Standard_AzureFrontDoor")
        self._tags(p)
        e = self.m.resource("edge", "azurerm_cdn_frontdoor_endpoint", c.name, c)
        e.set("name", self.global_name(self.slug(c), 46))
        e.set("cdn_frontdoor_profile_id", Expr(f"azurerm_cdn_frontdoor_profile.{p.labels[1]}.id"))
        self._tags(e)
        addr = f"azurerm_cdn_frontdoor_endpoint.{e.labels[1]}"
        self.h[c.id].update(profile=f"azurerm_cdn_frontdoor_profile.{p.labels[1]}", endpoint=addr, routes=[], patterns={}, domains=[])
        self.m.output(f"{c.name}_hostname", Expr(addr + ".host_name"), f"Hostname of {self.label(c)}.")

    def build_edge_api_gateway(self, c: Component) -> None:
        self.needs("apim")
        a = self.m.resource("edge", "azurerm_api_management", c.name, c)
        a.set("name", self.global_name(self.slug(c), 50))
        self._common(a, c)
        a.set("publisher_name", self.m.variable("apim_publisher_name", "string", "Publisher name shown in API Management.", self.settings.name_prefix))
        a.set("publisher_email", self.m.variable("apim_publisher_email", "string", "Publisher email for API Management notifications.", has_default=False))
        a.set("sku_name", "Consumption_0")
        a.block("identity").set("type", "SystemAssigned")
        self._tags(a)
        addr = f"azurerm_api_management.{a.labels[1]}"
        self.h[c.id].update(apim=addr, apis={})
        self.m.output(f"{c.name}_gateway_url", Expr(addr + ".gateway_url"), f"Gateway URL of {self.label(c)}.")

    def build_edge_dns(self, c: Component) -> None:
        domain = self.zone_domain(c)
        if self.merged_zone(c, domain):
            return
        z = self.m.resource("edge", "azurerm_dns_zone", c.name, c)
        z.set("name", domain or self.m.variable(f"{c.name}_domain", "string", f"Domain name for the {self.label(c)} zone.", has_default=False))
        z.set("resource_group_name", self.rg_name(c))
        self._tags(z)
        addr = f"azurerm_dns_zone.{z.labels[1]}"
        self.h[c.id].update(zone=addr)
        self.m.output(f"{c.name}_name_servers", Expr(addr + ".name_servers"), f"Name servers for {self.label(c)}.")

    # ------------------------------------------------- identities and settings

    def _assign(self, scope: Expr, role: str, principal: Expr, name: str) -> str:
        """One role assignment. Azure refuses a second one for the same scope, role and identity."""
        key = (scope.text, role, principal.text)
        if key not in self.granted:
            r = self.m.resource("iam", "azurerm_role_assignment", name)
            r.set("scope", scope)
            r.set("role_definition_name", role)
            r.set("principal_id", principal)
            r.set("principal_type", "ServicePrincipal")  # Azure then accepts an identity it created seconds ago.
            self.granted[key] = f"azurerm_role_assignment.{r.labels[1]}"
        return self.granted[key]

    def _grant(self, src: Component, target: str, role: str, name: str) -> None:
        self._assign(Expr(target + ".id"), role, self.h[src.id]["principal"], name)

    def _setting(self, c: Component, key: str, value: Any) -> None:
        """An environment variable, for the workloads that have them."""
        if "settings" in self.h[c.id]:
            self.h[c.id]["settings"][key] = value

    def _bus(self, c: Component, ns: str, key: str = "SERVICEBUS_NAMESPACE") -> None:
        self._setting(c, key, Expr(f'"${{{ns}.name}}.servicebus.windows.net"'))

    def _subscription(self, topic: Component, reader: Component) -> str:
        name = f"{topic.name}_{reader.name}"
        if not self.m.has("azurerm_servicebus_subscription", name):
            sub = self.m.resource("messaging", "azurerm_servicebus_subscription", name)
            sub.set("name", self.slug(reader, 50))
            sub.set("topic_id", Expr(self.h[topic.id]["topic"] + ".id"))
            sub.set("max_delivery_count", 10)
        return f"azurerm_servicebus_subscription.{name}"

    def _read_topic(self, topic: Component, reader: Component) -> None:
        sub = self._subscription(topic, reader)
        self._grant(reader, sub, "Azure Service Bus Data Receiver", f"{reader.name}_{topic.name}_receive")
        self._setting(reader, self.env_name(topic, "TOPIC"), Expr(self.h[topic.id]["topic"] + ".name"))
        self._setting(reader, self.env_name(topic, "SUBSCRIPTION"), Expr(sub + ".name"))

    # -------------------------------------------------------------- relations

    def wire_uses(self, rel: Relation, src: Component, dst: Component) -> None:
        access = rel.props.get("access")
        hd = self.h[dst.id]
        nm = f"{src.name}_{dst.name}"
        if dst.kind == "storage.object":
            role = "Storage Blob Data Reader" if access == "read" else "Storage Blob Data Contributor"
            self._grant(src, hd["container"], role, nm)
            self._setting(src, self.env_name(dst, "BLOB_URL"), Expr(f'"${{{hd["account"]}.primary_blob_endpoint}}${{{hd["container"]}.name}}"'))
            return self.effect(rel, f"role assignment: {role}")
        if dst.kind in ("messaging.queue", "messaging.topic"):
            target = hd.get("queue") or hd["topic"]
            self._bus(src, hd["ns"])
            roles = []
            if access != "read":
                roles.append("Azure Service Bus Data Sender")
                self._grant(src, target, roles[-1], nm + "_send")
                self._setting(src, self.env_name(dst, "NAME"), Expr(target + ".name"))
            if access != "write":
                roles.append("Azure Service Bus Data Receiver")
                if dst.kind == "messaging.topic":
                    self._read_topic(dst, src)
                else:
                    self._grant(src, target, roles[-1], nm + "_receive")
                    self._setting(src, self.env_name(dst, "NAME"), Expr(target + ".name"))
            return self.effect(rel, f"role assignment: {', '.join(roles)}")
        if dst.kind == "database.nosql":
            ra = self.m.resource("iam", "azurerm_cosmosdb_sql_role_assignment", nm)
            ra.set("resource_group_name", Expr(hd["account"] + ".resource_group_name"))
            ra.set("account_name", Expr(hd["account"] + ".name"))
            ra.set("role_definition_id", Expr(f'"${{{hd["account"]}.id}}/sqlRoleDefinitions/00000000-0000-0000-0000-00000000000{1 if access == "read" else 2}"'))
            ra.set("principal_id", self.h[src.id]["principal"])
            ra.set("scope", Expr(hd["account"] + ".id"))
            self._setting(src, self.env_name(dst, "ENDPOINT"), Expr(hd["account"] + ".endpoint"))
            return self.effect(rel, f"Cosmos DB role assignment: {'data reader' if access == 'read' else 'data contributor'}")
        if dst.kind == "security.secret":
            role = "Key Vault Secrets User" if access == "read" else "Key Vault Secrets Officer"
            self._setting(src, self.env_name(dst, "VAULT_URI"), Expr(hd["vault"] + ".vault_uri"))
        else:
            role = "Key Vault Crypto User"
            self._setting(src, self.env_name(dst, "KEY_ID"), Expr(hd["key"] + ".id"))
        self._grant(src, hd["vault"], role, nm)
        self.effect(rel, f"role assignment: {role}")

    def wire_connects(self, rel: Relation, src: Component, dst: Component) -> None:
        hs, hd = self.h[src.id], self.h[dst.id]
        if hd["net"] is not None and hs["net"] != hd["net"]:
            return self.unwired(rel, "they are in different virtual networks, and drawform does not generate peering")
        self.check_port(rel, src, dst, hd["port"])
        self._setting(src, self.env_name(dst, "HOST"), hd["host"])
        self._setting(src, self.env_name(dst, "PORT"), str(hd["port"]))
        path = "through the virtual network" if hd["net"] is not None else "over its public address"
        if dst.kind == "database.cache":
            if src.id not in hd.setdefault("clients", set()):
                hd["clients"].add(src.id)
                pa = self.m.resource("iam", "azurerm_managed_redis_access_policy_assignment", f"{src.name}_{dst.name}")
                pa.set("managed_redis_id", Expr(hd["redis"] + ".id"))
                pa.set("object_id", hs["principal"])
            return self.effect(rel, f"Redis data access {path}")
        if hd["net"] is None:
            self._open_to_azure(dst, src)
        if not hd.get("told"):
            hd["told"] = True
            who = "Sign in as dbadmin once and create a user for them" if hd["engine"] == "mysql" else "Sign in as the administrator once and create a user for their managed identities"
            self.info("entra-db-user", f'"{self.label(dst)}" gives its clients no database login by itself. {who}', dst)
        self.effect(rel, f"reaches port {hd['port']} {path}")

    def _open_to_azure(self, db: Component, client: Component) -> None:
        """Functions and apps outside a network have no fixed address, so only Azure's own switch lets them in."""
        hd = self.h[db.id]
        if hd.get("open"):
            return
        hd["open"] = True
        fw = self.m.resource("data", hd["fw"], f"{db.name}_azure_services")
        fw.set("name", "allow-azure-services")
        if hd["engine"] == "mysql":
            fw.set("resource_group_name", Expr(hd["server"] + ".resource_group_name"))
            fw.set("server_name", Expr(hd["server"] + ".name"))
        else:
            fw.set("server_id", Expr(hd["server"] + ".id"))
        fw.set("start_ip_address", "0.0.0.0")
        fw.set("end_ip_address", "0.0.0.0")
        self.warn("azure-services-firewall", f'"{self.label(db)}" accepts connections from every Azure customer\'s services, protected only by sign-in, so that "{self.label(client)}" can reach it. Draw both inside a virtual network for private access', db)

    def wire_pulls(self, rel: Relation, src: Component, dst: Component) -> None:
        acr, hs = self.h[dst.id]["acr"], self.h[src.id]
        if src.kind == "compute.function":
            return self.unwired(rel, "Flex Consumption functions run code packages, not container images")
        if src.kind != "compute.container_service":
            self._grant(src, acr, "AcrPull", f"{src.name}_{dst.name}_acr_pull")
            return self.effect(rel, "role assignment: AcrPull")
        # An app needs the right to pull before it exists, so it cannot use its own identity.
        if "puller" not in hs:
            self.needs("identity")
            uai = self.m.resource("iam", "azurerm_user_assigned_identity", f"{src.name}_pull")
            uai.set("name", self.res_name(src, 128, "-pull"))
            self._common(uai, src)
            self._tags(uai)
            hs["puller"], hs["waits"] = f"azurerm_user_assigned_identity.{uai.labels[1]}", []
            hs["identity"].set("type", "SystemAssigned, UserAssigned")
            hs["identity"].set("identity_ids", [Expr(hs["puller"] + ".id")])
        grant = self._assign(Expr(acr + ".id"), "AcrPull", Expr(hs["puller"] + ".principal_id"), f"{src.name}_{dst.name}_acr_pull")
        reg = hs["block"].block("registry")
        reg.set("server", Expr(acr + ".login_server"))
        reg.set("identity", Expr(hs["puller"] + ".id"))
        hs["waits"].append(Expr(grant))
        hs["block"].set("depends_on", hs["waits"])
        self.effect(rel, "AcrPull through a user-assigned identity")

    def wire_ingress(self, rel: Relation, src: Component, dst: Component) -> None:
        hd = self.h[dst.id]
        if dst.kind == "compute.vm":
            port = int(rel.props.get("port") or hd["port"])
            self.open(hd["info"], port, "Internet", f"{self.label(src)} to {self.label(dst)}", hd["own"])
            self.effect(rel, f"public IP, and port {port} is open to the internet")
        elif dst.kind == "compute.autoscaling":
            self.unwired(rel, "servers in a scale set get no public IP. Put a load balancer in front")
        elif dst.kind == "compute.kubernetes":
            self.unwired(rel, "traffic enters a cluster through a Kubernetes service or ingress, which drawform does not generate")
        elif "callers" in hd:
            hd["callers"]["internet"] = src
            self.effect(rel, "public web address")
        elif dst.kind == "edge.load_balancer" and not hd["public"]:
            self.unwired(rel, "the load balancer is drawn as internal with public=false")
        elif dst.kind == "edge.load_balancer":
            self.effect(rel, f"public IP on port {hd['front']}")
        else:
            self.effect(rel, "public entry point")

    # -- load balancers

    def _claim(self, taken: dict[str, Any], paths: list[str], owner: Any) -> tuple[list[tuple[tuple[int, str], list[str]]], Optional[str]]:
        """Reserve URL patterns for one target. Returns the free ones per path, or why there are none.

        Application Gateway and Front Door allow a * only at the end, and neither tells capitals apart.
        """
        found = []
        for path in map(read_path, paths):
            patterns = path.patterns()
            if any("*" in p[:-1] for p in patterns):
                return [], f"Azure allows a wildcard only at the end of a path, so {path.stem} cannot be routed"
            fresh = [p for p in patterns if taken.setdefault(p.lower(), owner) == owner]
            if fresh:
                found.append((path.rank, fresh))
        return (found, None) if found else ([], f"another target already receives {', '.join(paths)}")

    def wire_routes(self, rel: Relation, src: Component, dst: Component) -> None:
        if src.kind == "edge.api_gateway":
            return self._api_route(rel, src, dst)
        if why := self._cannot_route(src, dst):
            return self.unwired(rel, why)
        hl, hd, port = self.h[src.id], self.h[dst.id], self._target_port(rel, dst)
        if hl["gateway"]:
            return self._gateway_route(rel, src, dst, port)
        kind = "public" if hl["public"] else "internal"
        if hd["balanced"].setdefault(kind, src.id) != src.id:
            return self.unwired(rel, f"a server can only be behind one {kind} Azure Load Balancer")
        front = hl["front"] if port == hl["main"] else port
        if front == hl["front"] and port != hl["main"]:
            return self.unwired(rel, f"port {front} of the load balancer already leads to port {hl['main']}")
        if rel.paths:
            self.warn("ignored-path", f'"{self.label(src)}" is an Azure Load Balancer, which knows ports but no paths. {", ".join(rel.paths)} was ignored. Use an Application Gateway to route by path', src)
        targets = hl["pools"].setdefault(port, {"front": front, "targets": []})["targets"]
        targets += [dst] if dst not in targets else []
        if hl["public"]:  # The load balancer keeps the caller's address, so the servers must accept it.
            self.open(hd["info"], port, hl["source"], f"{self.label(src)} to {self.label(dst)}", hd["own"])
        self.effect(rel, f"port {front} leads to port {port}")

    def _gateway_route(self, rel: Relation, gw: Component, dst: Component, port: int) -> None:
        hl = self.h[gw.id]
        # Servers drawn side by side share a pool. Every other target has its own.
        key = ("vm", port, tuple(sorted(rel.paths)), dst.props.get("health_path")) if dst.kind == "compute.vm" else (dst.id, port)
        rules: list[Any] = []
        if rel.paths:
            rules, why = self._claim(hl["patterns"], rel.paths, key)
            if why:
                return self.unwired(rel, why)
        elif hl["default"] not in (None, key):
            return self.unwired(rel, "another target already receives everything that has no path. Put a path such as /api/* on one of the connectors")
        else:
            hl["default"] = key
        pool = hl["pools"].setdefault(key, {"port": port, "targets": [], "rules": []})
        pool["targets"] += [dst] if dst not in pool["targets"] else []
        pool["rules"] += [r for r in rules if r not in pool["rules"]]
        if "callers" in self.h[dst.id]:
            self.h[dst.id]["callers"]["gateway"] = gw
        self.effect(rel, f"Application Gateway backend on port {port}")

    def _load_balancer(self, c: Component) -> None:
        hl = self.h[c.id]
        lb = self.m.resource("edge", "azurerm_lb", c.name, c)
        lb.set("name", self.res_name(c))
        self._common(lb, c)
        lb.set("sku", "Standard")
        fe = lb.block("frontend_ip_configuration")
        fe.set("name", "frontend")
        if hl["public"]:
            fe.set("public_ip_address_id", Expr(hl["pip"] + ".id"))
        else:
            fe.set("subnet_id", Expr(hl["info"]["subnet"] + ".id"))
            fe.set("private_ip_address_allocation", "Dynamic")
        self._tags(lb)
        addr = f"azurerm_lb.{lb.labels[1]}"
        for port, pool in sorted(hl["pools"].items()):
            targets = pool["targets"]
            stem = self.slug(targets[0], 60) if len(targets) == 1 and len(hl["pools"]) == 1 else f"port-{port}"
            nm = f"{c.name}_{snake(stem)}"
            bp = self.m.resource("edge", "azurerm_lb_backend_address_pool", nm)
            bp.set("name", stem)
            bp.set("loadbalancer_id", Expr(addr + ".id"))
            bp_id = Expr(f"azurerm_lb_backend_address_pool.{bp.labels[1]}.id")
            probe = self.m.resource("edge", "azurerm_lb_probe", nm)
            probe.set("name", f"{stem}-probe")
            probe.set("loadbalancer_id", Expr(addr + ".id"))
            health = next((t.props["health_path"] for t in targets if t.props.get("health_path")), None)
            probe.set("protocol", "Http" if health else "Tcp")
            probe.set("request_path", health)
            probe.set("port", port)
            rule = self.m.resource("edge", "azurerm_lb_rule", nm)
            rule.set("name", f"{stem}-rule")
            rule.set("loadbalancer_id", Expr(addr + ".id"))
            rule.set("protocol", "Tcp")
            rule.set("frontend_port", pool["front"])
            self.listens[c.id].add(pool["front"])
            rule.set("backend_port", port)
            rule.set("frontend_ip_configuration_name", "frontend")
            rule.set("backend_address_pool_ids", [bp_id])
            rule.set("probe_id", Expr(f"azurerm_lb_probe.{probe.labels[1]}.id"))
            rule.set("disable_outbound_snat", True)
            for t in targets:
                if t.kind == "compute.vm":
                    a = self.m.resource("edge", "azurerm_network_interface_backend_address_pool_association", f"{c.name}_{t.name}")
                    a.set("network_interface_id", Expr(self.h[t.id]["nic"] + ".id"))
                    a.set("ip_configuration_name", "internal")
                    a.set("backend_address_pool_id", bp_id)
                else:
                    self._join_pool(t, "load_balancer_backend_address_pool_ids", bp_id)

    def _join_pool(self, scale_set: Component, key: str, pool_id: Expr) -> None:
        ipc: Block = self.h[scale_set.id]["ipc"]
        ipc.set(key, [*(ipc.get(key) or []), pool_id])

    def _app_gateway(self, c: Component) -> None:
        hl = self.h[c.id]
        info = hl["info"]
        if hl["public"]:
            self.open(info, hl["front"], hl["source"], f"Public traffic to {self.label(c)}")
        self.open(info, "65200-65535", "GatewayManager", "Azure manages the Application Gateway through these ports")
        ag = self.m.resource("edge", "azurerm_application_gateway", c.name, c)
        self.gateways.append((ag, info))
        ag.set("name", self.res_name(c))
        self._common(ag, c)
        sku = ag.block("sku")
        sku.set("name", "Standard_v2")
        sku.set("tier", "Standard_v2")
        asc = ag.block("autoscale_configuration")
        low = self.bounded(c, "min", 1, 0, 100)
        asc.set("min_capacity", low)
        asc.set("max_capacity", max(self.bounded(c, "max", max(low, 2), 2, 125), low))
        gic = ag.block("gateway_ip_configuration")
        gic.set("name", "gateway")
        gic.set("subnet_id", Expr(info["subnet"] + ".id"))
        fp = ag.block("frontend_port")
        fp.set("name", "http")
        fp.set("port", hl["front"])
        self.listens[c.id].add(hl["front"])
        fic = ag.block("frontend_ip_configuration")
        fic.set("name", "public")
        fic.set("public_ip_address_id", Expr(hl["pip"] + ".id"))
        if not hl["public"]:
            info["inside"] = info.get("inside", 1) + 1
            fic = ag.block("frontend_ip_configuration")
            fic.set("name", "private")
            fic.set("subnet_id", Expr(info["subnet"] + ".id"))
            fic.set("private_ip_address_allocation", "Static")
            fic.set("private_ip_address", str(info["range"][-info["inside"]]))  # Azure keeps the last address for itself.
        ssl = ag.block("ssl_policy")
        ssl.set("policy_type", "Predefined")
        ssl.set("policy_name", "AppGwSslPolicy20220101")
        names: dict[Any, str] = {}
        for key, pool in hl["pools"].items():
            first = pool["targets"][0]
            name = self.slug(first)
            names[key] = name if name not in names.values() else f"{name}-{pool['port']}"
            self._gateway_pool(ag, names[key], pool)
        if hl["default"] is None:
            names[None] = "unmatched"
            ag.block("backend_address_pool").set("name", "unmatched")
            self._gateway_settings(ag, "unmatched", 80, False, None)
            self.info("unmatched-paths", f'"{self.label(c)}" has a path on every connector, so it answers all other paths with an error', c)
        listener = ag.block("http_listener")
        listener.set("name", "http")
        listener.set("frontend_ip_configuration_name", "public" if hl["public"] else "private")
        listener.set("frontend_port_name", "http")
        listener.set("protocol", "Http")
        default = names[hl["default"]]
        rule = ag.block("request_routing_rule")
        rule.set("name", "default")
        rule.set("priority", 100)
        rule.set("http_listener_name", "http")
        # The gateway uses the first rule that matches, so the most specific path goes first.
        paths = sorted((rank, patterns, names[key]) for key, pool in hl["pools"].items() for rank, patterns in pool["rules"])
        if paths:
            rule.set("rule_type", "PathBasedRouting")
            rule.set("url_path_map_name", "paths")
            upm = ag.block("url_path_map")
            upm.set("name", "paths")
            upm.set("default_backend_address_pool_name", default)
            upm.set("default_backend_http_settings_name", default)
            for n, (_, patterns, name) in enumerate(paths, 1):
                pr = upm.block("path_rule")
                pr.set("name", f"{name}-{n}")
                pr.set("paths", patterns)
                pr.set("backend_address_pool_name", name)
                pr.set("backend_http_settings_name", name)
        else:
            rule.set("rule_type", "Basic")
            rule.set("backend_address_pool_name", default)
            rule.set("backend_http_settings_name", default)
        self._tags(ag)
        self.info("http-only", f'"{self.label(c)}" listens on HTTP port {hl["front"]}. Add a certificate and HTTPS listener for production', c)

    def _gateway_pool(self, ag: Block, name: str, pool: dict[str, Any]) -> None:
        targets = pool["targets"]
        first, https = targets[0], "fqdn" in self.h[targets[0].id]
        bp = ag.block("backend_address_pool")
        bp.set("name", name)
        if https:
            bp.set("fqdns", [self.h[t.id]["fqdn"] for t in targets])
        elif first.kind == "compute.vm":
            bp.set("ip_addresses", [Expr(self.h[t.id]["vm"] + ".private_ip_address") for t in targets])
        else:
            gateway = f"azurerm_application_gateway.{ag.labels[1]}"
            self._join_pool(first, "application_gateway_backend_address_pool_ids", Expr(f'one([for p in {gateway}.backend_address_pool : p.id if p.name == "{name}"])'))
        self._gateway_settings(ag, name, pool["port"], https, first.props.get("health_path") or "/")

    @staticmethod
    def _gateway_settings(ag: Block, name: str, port: int, https: bool, health: Optional[str]) -> None:
        bs = ag.block("backend_http_settings")
        bs.set("name", name)
        bs.set("cookie_based_affinity", "Disabled")
        bs.set("port", port)
        bs.set("protocol", "Https" if https else "Http")
        bs.set("request_timeout", 30)
        if https:
            bs.set("pick_host_name_from_backend_address", True)
        if health is None:
            return
        bs.set("probe_name", name)
        pr = ag.block("probe")
        pr.set("name", name)
        pr.set("protocol", "Https" if https else "Http")
        pr.set("path", health)
        pr.set("interval", 30)
        pr.set("timeout", 30)
        pr.set("unhealthy_threshold", 3)
        if https:
            pr.set("pick_host_name_from_backend_http_settings", True)
        else:
            pr.set("host", "127.0.0.1")

    # -- API Management

    def _api_route(self, rel: Relation, api: Component, dst: Component) -> None:
        """An API per path. Its address is the fixed start of the path, and its operations hold the rest."""
        ha, hd = self.h[api.id], self.h[dst.id]
        if dst.kind == "edge.load_balancer" and not hd["public"]:
            return self.unwired(rel, "the Consumption tier of API Management cannot reach private addresses, and the load balancer has no public one")
        paths = [read_path(p) for p in rel.paths]
        if not paths and "" in ha["apis"]:
            paths = [read_path("/" + self.slug(dst))]
            self.warn("route-path", f'"{self.label(api)}" routes to several targets without paths, so "{self.label(dst)}" got {paths[0].stem}. Put the path on the connector label', api)
        made: list[str] = []
        for path in paths or [read_path("/*")]:
            fixed = next((i for i, part in enumerate(path.parts) if part.startswith("{")), len(path.parts))
            stem, rest = "/".join(path.parts[:fixed]), "/" + "/".join(path.parts[fixed:])
            if stem and not re.fullmatch(r"[\w.](?:[\w\-/.:]{0,398}[\w-])?", stem):
                return self.unwired(rel, f"API Management does not accept the path /{stem}")
            entry = ha["apis"].setdefault(stem.lower(), {"dst": dst, "api": None, "shapes": set()})
            if entry["dst"] is not dst:
                return self.unwired(rel, f'"{self.label(entry["dst"])}" already receives /{stem}, and API Management sends everything below one path to one target')
            tail = rest.rstrip("/") + "/*"
            # Without a path everything counts, and the API's own address is part of everything.
            templates = {"exact": [rest], "below": [tail] if path.parts else [rest, tail], "both": [rest, tail]}[path.scope]
            for text in templates:
                shape = re.sub(r"\{\w+\}", "{}", text)
                if shape not in entry["shapes"]:
                    entry["shapes"].add(shape)
                    self._operation(api, dst, entry, stem, text)
                    made.append(f"/{stem}{text}".replace("//", "/"))
        if "callers" in hd:
            hd["callers"]["api"] = api
        self.effect(rel, f"API Management path {', '.join(made)}")

    def _operation(self, api: Component, dst: Component, entry: dict[str, Any], stem: str, text: str) -> None:
        ha, hd = self.h[api.id], self.h[dst.id]
        nm = f"{api.name}_{dst.name}"
        if entry["api"] is None:
            a = self.m.resource("edge", "azurerm_api_management_api", nm)
            a.set("name", shorten(kebab(f"{self.slug(dst)}-{stem}" if len(ha["apis"]) > 1 and stem else self.slug(dst), max_len=200), 80))
            a.set("resource_group_name", Expr(ha["apim"] + ".resource_group_name"))
            a.set("api_management_name", Expr(ha["apim"] + ".name"))
            a.set("revision", "1")
            a.set("display_name", clip(f"{self.label(dst)} /{stem}" if stem else self.label(dst), 300))
            a.set("path", stem)
            a.set("protocols", ["https"])
            if dst.kind == "edge.load_balancer":
                host = f'http://${{{hd["pip"]}.fqdn}}' + ("" if hd["front"] == 80 else f":{hd['front']}")
            else:
                host = f'https://${{{hd["fqdn"].text}}}'
            # Functions answer below /api unless their code says otherwise. API Management drops the API's path, so it is added back.
            below = "/api" if dst.kind == "compute.function" and stem.split("/")[0] != "api" else ""
            a.set("service_url", Expr(f'"{host}{below}{"/" + stem if stem else ""}"'))
            a.set("subscription_required", False)
            entry["api"] = f"azurerm_api_management_api.{a.labels[1]}"
        op = self.m.resource("edge", "azurerm_api_management_api_operation", nm)
        op.set("for_each", Expr(f"toset({METHODS})"))
        op.set("operation_id", Expr(f'"${{lower(each.key)}}-{shorten(self.stem(op), 70)}"'))
        op.set("api_name", Expr(entry["api"] + ".name"))
        op.set("api_management_name", Expr(ha["apim"] + ".name"))
        op.set("resource_group_name", Expr(ha["apim"] + ".resource_group_name"))
        op.set("display_name", Expr(f'"${{each.key}} {text}"'))
        op.set("method", Expr("each.key"))
        op.set("url_template", text)
        for name in re.findall(r"\{(\w+)\}", text):
            tp = op.block("template_parameter")
            tp.set("name", name)
            tp.set("type", "string")
            tp.set("required", True)

    # -- Front Door

    def _cannot_serve(self, dst: Component) -> Optional[str]:
        """Why Front Door cannot use a component as an origin, or None."""
        if dst.id in self.skipped:
            return "one end was not generated"
        if dst.kind == "edge.load_balancer":
            return None if self.h[dst.id]["public"] else "Front Door needs a public address, and the load balancer is internal"
        return None if dst.kind in ("storage.object", "compute.container_service", "compute.function") else f"Front Door cannot use {KINDS[dst.kind].title} as an origin"

    def wire_origin(self, rel: Relation, src: Component, dst: Component) -> None:
        if why := self._cannot_serve(dst):
            return self.unwired(rel, why)
        hc, hd = self.h[src.id], self.h[dst.id]
        rules: list[tuple[Any, list[str]]] = []
        if rel.paths:
            rules, why = self._claim(hc["patterns"], rel.paths, dst.id)
            if why:
                return self.unwired(rel, why)
        elif hc["patterns"].setdefault("/*", dst.id) != dst.id:
            return self.unwired(rel, "another origin already receives everything that has no path. Put a path such as /images/* on one of the connectors")
        nm = f"{src.name}_{dst.name}"
        og = self.m.resource("edge", "azurerm_cdn_frontdoor_origin_group", nm)
        og.set("name", self._child_name(og))
        og.set("cdn_frontdoor_profile_id", Expr(hc["profile"] + ".id"))
        lb = og.block("load_balancing")  # A single origin needs no health probe.
        lb.set("sample_size", 4)
        lb.set("successful_samples_required", 3)
        o = self.m.resource("edge", "azurerm_cdn_frontdoor_origin", nm)
        o.set("name", self._child_name(o))
        o.set("cdn_frontdoor_origin_group_id", Expr(f"azurerm_cdn_frontdoor_origin_group.{og.labels[1]}.id"))
        o.set("enabled", True)
        host, protocol = self._origin_host(src, dst)
        o.set("host_name", host)
        o.set("origin_host_header", host)
        o.set("certificate_name_check_enabled", True)
        o.set("http_port", hd["front"] if protocol == "HttpOnly" else 80)
        o.set("https_port", 443)
        o.set("priority", 1)
        o.set("weight", 1000)
        patterns = [p for _, fresh in rules for p in fresh] or ["/*"]
        if dst.kind == "storage.object":
            self._public_container(src, dst)
            # Front Door drops the matched part of the path when it adds the container, so each path adds itself back.
            for _, fresh in rules or [((0, ""), ["/*"])]:
                below = fresh[-1].rstrip("*")
                self._route(src, dst, og, o, protocol, fresh, Expr(f'"/${{{hd["container"]}.name}}{below}"'))
        else:
            if "callers" in hd:
                hd["callers"]["cdn"] = src
            self._route(src, dst, og, o, protocol, patterns, None)
        self.effect(rel, f"Front Door sends {', '.join(patterns)} to it")

    def _origin_host(self, cdn: Component, dst: Component) -> tuple[Expr, str]:
        """The hostname Front Door calls, and the protocol it uses."""
        hd = self.h[dst.id]
        if dst.kind == "storage.object":
            return Expr(hd["account"] + ".primary_blob_host"), "HttpsOnly"
        if dst.kind != "edge.load_balancer":
            return hd["fqdn"], "HttpsOnly"
        if hd["front"] == 443:
            self.warn("origin-encryption", f'"{self.label(cdn)}" calls "{self.label(dst)}" over HTTPS by its cloudapp.azure.com name, so the certificate on the servers must cover that name', cdn)
            return Expr(hd["pip"] + ".fqdn"), "HttpsOnly"
        self.warn("origin-encryption", f'"{self.label(cdn)}" calls "{self.label(dst)}" over plain HTTP, because it has no certificate. Traffic between the two is not encrypted', cdn)
        return Expr(hd["pip"] + ".fqdn"), "HttpOnly"

    def _route(self, cdn: Component, dst: Component, group: Block, origin: Block, protocol: str, patterns: list[str], path: Optional[Expr]) -> None:
        hc = self.h[cdn.id]
        r = self.m.resource("edge", "azurerm_cdn_frontdoor_route", f"{cdn.name}_{dst.name}")
        r.set("name", self._child_name(r))
        r.set("cdn_frontdoor_endpoint_id", Expr(hc["endpoint"] + ".id"))
        r.set("cdn_frontdoor_origin_group_id", Expr(f"azurerm_cdn_frontdoor_origin_group.{group.labels[1]}.id"))
        r.set("cdn_frontdoor_origin_ids", [Expr(f"azurerm_cdn_frontdoor_origin.{origin.labels[1]}.id")])
        r.set("cdn_frontdoor_origin_path", path)
        r.set("patterns_to_match", patterns)
        r.set("supported_protocols", ["Http", "Https"])
        r.set("forwarding_protocol", protocol)
        r.set("https_redirect_enabled", True)
        r.set("link_to_default_domain", True)
        hc["routes"].append(r)

    def _public_container(self, cdn: Component, bucket: Component) -> None:
        hd = self.h[bucket.id]
        hd["container_block"].set("container_access_type", "blob")
        account = self.m.get(*hd["account"].split(".", 1))
        assert account is not None
        account.set("allow_nested_items_to_be_public", True)
        self.warn("public-blobs", f'"{self.label(bucket)}" is served by "{self.label(cdn)}", so its blobs become publicly readable', bucket)

    # -- messages, keys and names

    def wire_triggers(self, rel: Relation, src: Component, dst: Component) -> None:
        hs = self.h[src.id]
        if src.kind == "storage.object":
            return self.unwired(rel, "Flex Consumption functions only hear about new blobs through Event Grid, and its subscription can only be made once the function code is deployed. Deploy the code, then add azurerm_eventgrid_event_subscription")
        self._bus(dst, hs["ns"], "ServiceBusConnection__fullyQualifiedNamespace")
        if src.kind == "messaging.topic":
            self._read_topic(src, dst)
        else:
            self._grant(dst, hs["queue"], "Azure Service Bus Data Receiver", f"{dst.name}_{src.name}_receive")
            self._setting(dst, self.env_name(src, "QUEUE"), Expr(hs["queue"] + ".name"))
        self.effect(rel, "identity-based trigger settings and role. Declare the trigger in the function code with the connection name ServiceBusConnection")

    def wire_subscribes(self, rel: Relation, src: Component, dst: Component) -> None:
        sub = self.m.get("azurerm_servicebus_subscription", self._subscription(src, dst).split(".", 1)[1])
        assert sub is not None
        sub.set("forward_to", Expr(self.h[dst.id]["queue"] + ".name"))
        self.effect(rel, "Service Bus subscription forwarding to the queue")

    def wire_encrypts(self, rel: Relation, src: Component, dst: Component) -> None:
        self.unwired(rel, "customer managed keys are not generated for Azure yet. Set tf.* attributes on the resource to add one")

    def wire_alias(self, rel: Relation, src: Component, dst: Component) -> None:
        hz, hd = self.h[src.id], self.h[dst.id]
        if dst.kind == "edge.api_gateway":
            return self.unwired(rel, "API Management needs a custom domain and certificate, which drawform does not generate")
        if dst.kind == "edge.load_balancer" and not hd["public"]:
            return self.unwired(rel, "the load balancer is drawn as internal with public=false")
        found = self.record_name(rel, src, dst)
        if found is None:
            return
        name, full = found
        domain = self.zone_domain(src)
        host: Any = Expr(hz["zone"] + ".name") if not name else name if full else Expr(f'"{name}.${{{hz["zone"]}.name}}"')
        short: Any = name or "@"
        if full:
            short = name[: -len(domain) - 1] if domain else Expr(f'trimsuffix("{name}", ".${{{hz["zone"]}.name}}")')
        cdn = dst.kind == "edge.cdn"
        rec = self.m.resource("edge", "azurerm_dns_cname_record" if cdn and name else "azurerm_dns_a_record", f"{src.name}_{dst.name}")
        rec.set("name", short)
        rec.set("zone_name", Expr(hz["zone"] + ".name"))
        rec.set("resource_group_name", Expr(hz["zone"] + ".resource_group_name"))
        rec.set("ttl", 300)
        if cdn:
            rec.set(*(("record", Expr(hd["endpoint"] + ".host_name")) if name else ("target_resource_id", Expr(hd["endpoint"] + ".id"))))
            self._front_door_domain(src, dst, rec, host, short)
            return self.effect(rel, "DNS record and Front Door custom domain with a managed certificate")
        if hd.get("pip"):
            rec.set("target_resource_id", Expr(hd["pip"] + ".id"))
            return self.effect(rel, "A record pointing at the public IP")
        rec.set("records", [Expr(hd["vm"] + ".private_ip_address")])
        self.warn("not-public", f'"{self.label(dst)}" has no public IP, so its DNS record holds the private address and only works inside the network', dst)
        self.effect(rel, "A record pointing at the private IP")

    def _front_door_domain(self, zone: Component, cdn: Component, rec: Block, host: Any, short: Any) -> None:
        """Front Door only answers to names it knows and has seen proof of."""
        hz, hc = self.h[zone.id], self.h[cdn.id]
        nm = f"{zone.name}_{cdn.name}"
        cd = self.m.resource("edge", "azurerm_cdn_frontdoor_custom_domain", nm)
        cd.set("name", self._child_name(cd))
        cd.set("cdn_frontdoor_profile_id", Expr(hc["profile"] + ".id"))
        cd.set("dns_zone_id", Expr(hz["zone"] + ".id"))
        cd.set("host_name", host)
        cd.block("tls").set("certificate_type", "ManagedCertificate")
        addr = f"azurerm_cdn_frontdoor_custom_domain.{cd.labels[1]}"
        txt = self.m.resource("edge", "azurerm_dns_txt_record", nm)
        txt.set("name", "_dnsauth" if short == "@" else Expr(f'"_dnsauth.${{{short.text}}}"') if isinstance(short, Expr) else f"_dnsauth.{short}")
        txt.set("zone_name", Expr(hz["zone"] + ".name"))
        txt.set("resource_group_name", Expr(hz["zone"] + ".resource_group_name"))
        txt.set("ttl", 3600)
        txt.block("record").set("value", Expr(addr + ".validation_token"))
        hc["domains"].append((Expr(addr + ".id"), rec))
        self.info("frontdoor-domain", f'"{self.label(cdn)}" serves its own domain once the domain\'s registrar points at the name servers of "{self.label(zone)}" and Azure has issued the certificate, which can take an hour', cdn)

    # ----------------------------------------------------------------- finish

    def finish(self) -> None:
        for c in self.of("edge.load_balancer"):
            if c.id not in self.skipped:
                (self._app_gateway if self.h[c.id]["gateway"] else self._load_balancer)(c)
        for c in self.of("compute.container_service", "compute.function"):
            if c.id not in self.skipped:
                self._finish_app(c)
        for c in self.of("edge.cdn"):
            for domain, rec in self.h[c.id].get("domains", []):
                for route in self.h[c.id]["routes"]:
                    route.set("cdn_frontdoor_custom_domain_ids", [*(route.get("cdn_frontdoor_custom_domain_ids") or []), domain])
                rec.set("depends_on", [Expr(f"azurerm_cdn_frontdoor_route.{r.labels[1]}") for r in self.h[c.id]["routes"]] or None)
        for c in self.of("edge.api_gateway"):
            if not self.h[c.id]["apis"]:
                self.warn("api-without-routes", f'"{self.label(c)}" has no backends, so it was generated without any API', c)
        for vnet in self.of("network.vpc") + ([self.implicit_vpc] if self.implicit_vpc else []):
            nat = self.h[vnet.id].get("nat")
            for info in self.h[vnet.id]["subnets"] if nat else []:
                if info["use"] in ("postgres", "mysql", "gateway"):
                    continue
                a = self.m.resource("network", "azurerm_subnet_nat_gateway_association", info["subnet"].split(".", 1)[1])
                a.set("subnet_id", Expr(info["subnet"] + ".id"))
                a.set("nat_gateway_id", Expr(nat + ".id"))
        for c in self.of("compute.vm", "compute.autoscaling"):
            h = self.h[c.id]
            if not c.props.get("absorbed_by") and h["balanced"] and not h["pip"] and "nat" not in self.h[h["net"]]:
                self.warn("no-egress", f'"{self.label(c)}" is behind a load balancer and its network has no NAT gateway, so it cannot reach the internet, for example to install software. Draw a NAT gateway if it needs to', c)
        self._write_firewalls()
        self.provider.set("resource_providers_to_register", sorted(self.rp))

    def _finish_app(self, c: Component) -> None:
        """Settings and public access, which depend on every connector."""
        h = self.h[c.id]
        settings, callers = h["settings"], h["callers"]
        if c.kind == "compute.function":
            h["block"].set("app_settings", settings or None)
        else:
            for key, value in settings.items():
                e = h["container"].block("env")
                e.set("name", key)
                e.set("value", value)
            h["ingress"].set("external_enabled", bool(callers))
            if callers and h["info"] is not None:
                for port in (443, 31443):  # Only matters when a security group is drawn around the subnet.
                    self.open(h["info"], port, "Internet", f"Public traffic to {self.label(c)}", optional=True)
        if callers and "internet" not in callers:
            via = " and ".join(f'"{self.label(x)}"' for x in callers.values())
            self.warn("public-endpoint", f'"{self.label(c)}" also answers on its own public address, because {via} calls it there. Anyone who knows that address can go around {via}', c)
