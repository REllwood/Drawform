"""Azure generator (hashicorp/azurerm 5.x).

Defaults: managed identities and Entra ID (Azure AD) auth instead of keys and
passwords wherever the service allows it, private networking when a resource
is drawn inside a subnet, TLS 1.2 minimums, and role assignments built from
the diagram's connectors.
"""

from __future__ import annotations

import re
from typing import Any, Optional

from .. import cidr as cidrlib
from ..hcl import Block, Expr, template
from ..ir import Component, Relation
from ..naming import alnum, kebab, snake
from .base import BaseGenerator

AZURERM_VERSION = "~> 5.0"
RANDOM_VERSION = "~> 3.6"
DB_PORTS = {"postgres": 5432, "mysql": 3306, "sqlserver": 1433}
PROVIDERS = {
    "network": "Microsoft.Network",
    "compute": "Microsoft.Compute",
    "storage": "Microsoft.Storage",
    "postgres": "Microsoft.DBforPostgreSQL",
    "mysql": "Microsoft.DBforMySQL",
    "sql": "Microsoft.Sql",
    "app": "Microsoft.App",
    "logs": "Microsoft.OperationalInsights",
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


class AzureGenerator(BaseGenerator):
    cloud = "azure"

    # ------------------------------------------------------------------ setup

    def setup(self) -> None:
        m = self.m
        m.require("azurerm", "hashicorp/azurerm", self.settings.provider_versions.get("azurerm", AZURERM_VERSION))
        regions = sorted({c.props["region"] for c in self.comps if c.props.get("region")})
        region = self.settings.region or (regions[0] if regions else "eastus")
        if len(regions) > 1 and not self.settings.region:
            self.warn("multiple-regions", f"The diagram shows several Azure regions ({', '.join(regions)}). Everything is generated in {region}")
        m.variable("subscription_id", "string", "Azure subscription ID. Leave null to use ARM_SUBSCRIPTION_ID or the Azure CLI default.", None)
        m.variable("location", "string", "Azure region to deploy into.", region)
        m.variable("name_prefix", "string", "Prefix for resource names.", self.settings.name_prefix,
                   validation=("can(regex(\"^[a-z][a-z0-9-]{1,20}$\", var.name_prefix))", "Use 2 to 21 lowercase letters, digits or hyphens, starting with a letter."))
        m.variable("tags", "map(string)", "Tags added to every resource.", {})
        self.provider = Block("provider", ["azurerm"])
        self.provider.block("features")
        self.provider.set("subscription_id", Expr("var.subscription_id"))
        self.provider.set("resource_provider_registrations", "none")
        m.provider_blocks.append(self.provider)
        m.locals["tags"] = Expr('merge({ project = var.name_prefix, managed-by = "terraform" }, var.tags)')
        self.rp: set[str] = {PROVIDERS["network"]}
        self.vnet_alloc = cidrlib.vpc_ranges(cidrlib.parse(c.props.get("cidr")) for c in self.of("network.vpc"))
        self.implicit_vnet: Optional[Component] = None
        self.lb_targets: dict[str, list[dict[str, Any]]] = {}
        self.app_settings: dict[str, dict[str, Any]] = {}

    def needs(self, *keys: str) -> None:
        for k in keys:
            self.rp.add(PROVIDERS[k])

    def _common(self, block: Block, c: Optional[Component], location: bool = True) -> None:
        block.set("resource_group_name", self.rg_name(c))
        if location:
            block.set("location", Expr("var.location"))

    def _tags(self, block: Block) -> None:
        block.set("tags", Expr("local.tags"))

    def _suffix(self) -> Expr:
        if not self.m.has("random_string", "suffix"):
            self.m.require("random", "hashicorp/random", self.settings.provider_versions.get("random", RANDOM_VERSION))
            r = self.m.resource("network", "random_string", "suffix")
            r.set("length", 6)
            r.set("special", False)
            r.set("upper", False)
        return Expr("random_string.suffix.result")

    def global_name(self, c: Component, max_len: int = 24, hyphens: bool = True) -> Expr:
        """A globally unique name: prefix, label and a random suffix, within max_len."""
        self._suffix()
        if hyphens:
            stem = kebab(c.props.get("resource_name") or c.label or c.name, fallback=c.name.replace("_", "-"), max_len=max_len)
            keep = max_len - 7
            return Expr(f'"${{trimsuffix(substr("${{var.name_prefix}}-{stem}", 0, {keep}), "-")}}-${{random_string.suffix.result}}"')
        stem = alnum(c.props.get("resource_name") or c.label or c.name) or "x"
        keep = max_len - 6
        return Expr(f'"${{substr(replace("${{var.name_prefix}}{stem}", "-", ""), 0, {keep})}}${{random_string.suffix.result}}"')

    def _client(self) -> str:
        self.m.data("security", "azurerm_client_config", "current")
        return "data.azurerm_client_config.current"

    # --------------------------------------------------------- resource groups

    def build_scope_resource_group(self, c: Component) -> None:
        rg = self.m.resource("network", "azurerm_resource_group", c.name, c)
        rg.set("name", template(Expr("var.name_prefix"), "-" + kebab(c.label or c.name)))
        rg.set("location", Expr("var.location"))
        self._tags(rg)
        self.h[c.id]["rg"] = f"azurerm_resource_group.{rg.labels[1]}"

    def rg_name(self, c: Optional[Component]) -> Expr:
        if c is not None:
            drawn = self.arch.ancestor(c, ["scope.resource_group"])
            if drawn is not None and drawn.cloud == "azure" and "rg" in self.h[drawn.id]:
                return Expr(self.h[drawn.id]["rg"] + ".name")
        if not self.m.has("azurerm_resource_group", "main"):
            rgs = self.of("scope.resource_group")
            if len(rgs) == 1 and "rg" in self.h[rgs[0].id]:
                return Expr(self.h[rgs[0].id]["rg"] + ".name")
            rg = self.m.resource("network", "azurerm_resource_group", "main")
            rg.set("name", template(Expr("var.name_prefix"), "-rg"))
            rg.set("location", Expr("var.location"))
            self._tags(rg)
            if not rgs:
                self.info("implicit-resource-group", "No resource group is drawn, so everything goes into one named after the prefix")
        return Expr("azurerm_resource_group.main.name")

    # ---------------------------------------------------------------- network

    def build_network_vpc(self, c: Component) -> None:
        net = cidrlib.parse(c.props.get("cidr")) or self.vnet_alloc.next()
        v = self.m.resource("network", "azurerm_virtual_network", c.name, c)
        v.set("name", self.res_name(c))
        self._common(v, c)
        v.set("address_space", [str(net)])
        self._tags(v)
        alloc = cidrlib.Allocator(net, 24 if net.prefixlen <= 22 else net.prefixlen + 2)
        for sub in self.arch.descendants(c, ["network.subnet"]):
            explicit = cidrlib.parse(sub.props.get("cidr"))
            if explicit:
                alloc.reserve(explicit)
        self.h[c.id].update(vnet=f"azurerm_virtual_network.{v.labels[1]}", alloc=alloc, subnets=[], rg=self.rg_name(c), net=net)

    def _vnet_of(self, c: Component) -> Component:
        v = self.arch.ancestor(c, ["network.vpc"])
        if v is not None and v.cloud == "azure":
            return v
        vnets = self.of("network.vpc") + ([self.implicit_vnet] if self.implicit_vnet else [])
        if vnets:
            if len(vnets) > 1:
                self.warn("ambiguous-vpc", f'"{self.label(c)}" is not inside a virtual network and the diagram has several, so it uses "{self.label(vnets[0])}"', c)
            return vnets[0]
        self.implicit_vnet = Component(id="__azure_vnet__", kind="network.vpc", label="main", cloud="azure", name="main")
        while any(x.name == self.implicit_vnet.name for x in self.comps):
            self.implicit_vnet.name += "_vnet"
        self.build_network_vpc(self.implicit_vnet)
        self.info("implicit-network", f'"{self.label(c)}" needs a virtual network and none is drawn, so one was added', c)
        return self.implicit_vnet

    def _add_subnet(self, vnet: Component, name: str, c: Optional[Component], cidr=None) -> dict[str, Any]:
        hv = self.h[vnet.id]
        rng = cidr or hv["alloc"].next()
        s = self.m.resource("network", "azurerm_subnet", name, c)
        s.set("name", (c.label if c else None) and kebab(c.label) or kebab(name))
        s.set("resource_group_name", hv["rg"])
        s.set("virtual_network_name", Expr(hv["vnet"] + ".name"))
        s.set("address_prefixes", [str(rng)])
        info = {"subnet": f"azurerm_subnet.{s.labels[1]}", "block": s, "vnet": vnet.id, "cidr": str(rng), "component": c, "delegation": None}
        hv["subnets"].append(info)
        return info

    def build_network_subnet(self, c: Component) -> None:
        vnet = self._vnet_of(c)
        info = self._add_subnet(vnet, c.name, c, cidrlib.parse(c.props.get("cidr")))
        self.h[c.id] = info
        if c.variant == "with_nsg":
            self.nsg_of_subnet(info, c)

    def subnet_of(self, c: Component, create: bool = True) -> Optional[dict[str, Any]]:
        sub = self.arch.ancestor(c, ["network.subnet"])
        if sub is not None and sub.cloud == "azure" and "subnet" in self.h[sub.id]:
            return self.h[sub.id]
        if not create:
            return None
        vnet = self._vnet_of(c)
        for s in self.h[vnet.id]["subnets"]:
            if s["delegation"] is None and not s.get("dedicated"):
                return s
        return self._add_subnet(vnet, f"{vnet.name}_default", None)

    def delegate(self, info: dict[str, Any], service: str, actions: list[str], c: Component) -> bool:
        if info["delegation"] == service:
            return True
        if info["delegation"] is not None:
            self.error("subnet-delegation", f'"{self.label(c)}" needs a subnet delegated to {service}, but its subnet is already delegated to {info["delegation"]}. Draw it in its own subnet', c)
            return False
        info["delegation"] = service
        d = info["block"].block("delegation")
        d.set("name", service.split("/")[-1])
        sd = d.block("service_delegation")
        sd.set("name", service)
        sd.set("actions", actions)
        return True

    def nsg_of_subnet(self, info: dict[str, Any], owner: Optional[Component]) -> str:
        if "nsg" in info:
            return info["nsg"]
        c = info["component"]
        drawn = self.arch.ancestor(c, ["network.security_group"]) if c is not None else None
        if drawn is not None and drawn.cloud == "azure" and "nsg" in self.h[drawn.id]:
            info["nsg"] = self.h[drawn.id]["nsg"]
        else:
            name = info["subnet"].split(".", 1)[1]
            nsg = self.m.resource("network", "azurerm_network_security_group", name, c)
            nsg.set("name", template(Expr("var.name_prefix"), "-" + kebab(name) + "-nsg"))
            self._common(nsg, c)
            self._tags(nsg)
            info["nsg"] = f"azurerm_network_security_group.{nsg.labels[1]}"
            self.h[info["nsg"]]["priority"] = 100
        assoc = self.m.resource("network", "azurerm_subnet_network_security_group_association", info["subnet"].split(".", 1)[1])
        assoc.set("subnet_id", Expr(info["subnet"] + ".id"))
        assoc.set("network_security_group_id", Expr(info["nsg"] + ".id"))
        _ = owner
        return info["nsg"]

    def build_network_security_group(self, c: Component) -> None:
        nsg = self.m.resource("network", "azurerm_network_security_group", c.name, c)
        nsg.set("name", self.res_name(c))
        self._common(nsg, c)
        self._tags(nsg)
        addr = f"azurerm_network_security_group.{nsg.labels[1]}"
        self.h[c.id]["nsg"] = addr
        self.h[addr]["priority"] = 100

    def allow(self, info: dict[str, Any], port: int, source: str, why: str) -> None:
        nsg = self.nsg_of_subnet(info, None)
        name = f"{nsg.split('.', 1)[1]}_{snake(source)}_{port}"
        if self.m.has("azurerm_network_security_rule", name):
            return
        prio = self.h[nsg]["priority"]
        self.h[nsg]["priority"] = prio + 10
        r = self.m.resource("network", "azurerm_network_security_rule", name)
        r.set("name", f"allow-{kebab(source)}-{port}")
        r.set("priority", prio)
        r.set("direction", "Inbound")
        r.set("access", "Allow")
        r.set("protocol", "Tcp")
        r.set("source_port_range", "*")
        r.set("destination_port_range", str(port))
        r.set("source_address_prefix", source)
        r.set("destination_address_prefix", info["cidr"])
        r.set("description", why[:140] or None)
        r.set("resource_group_name", Expr(nsg + ".resource_group_name"))
        r.set("network_security_group_name", Expr(nsg + ".name"))

    def build_network_nat_gateway(self, c: Component) -> None:
        vnet = self._vnet_of(c)
        pip = self.m.resource("network", "azurerm_public_ip", c.name, c)
        pip.set("name", template(Expr("var.name_prefix"), "-" + kebab(c.label or c.name) + "-ip"))
        self._common(pip, c)
        pip.set("allocation_method", "Static")
        pip.set("sku", "Standard")
        self._tags(pip)
        nat = self.m.resource("network", "azurerm_nat_gateway", c.name, c)
        nat.set("name", self.res_name(c))
        self._common(nat, c)
        nat.set("sku_name", "Standard")
        self._tags(nat)
        a = self.m.resource("network", "azurerm_nat_gateway_public_ip_association", c.name, c)
        a.set("nat_gateway_id", Expr(f"azurerm_nat_gateway.{nat.labels[1]}.id"))
        a.set("public_ip_address_id", Expr(f"azurerm_public_ip.{pip.labels[1]}.id"))
        self.h[vnet.id]["nat"] = f"azurerm_nat_gateway.{nat.labels[1]}"

    def build_network_internet_gateway(self, c: Component) -> None:
        self.info("default-route", f'"{self.label(c)}" needs no resource: Azure virtual networks have outbound internet access by default', c)

    # --------------------------------------------------------------- security

    def _vault(self, c: Component) -> str:
        kv = self.m.resource("security", "azurerm_key_vault", c.name, c)
        kv.set("name", self.global_name(c, 24))
        self._common(kv, c)
        kv.set("tenant_id", Expr(self._client() + ".tenant_id"))
        kv.set("sku_name", "standard")
        kv.set("rbac_authorization_enabled", True)
        kv.set("purge_protection_enabled", True)
        kv.set("soft_delete_retention_days", 7)
        self._tags(kv)
        self.needs("keyvault")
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
        key.set("name", kebab(c.label or c.name))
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

    # ------------------------------------------------------------------- data

    def _storage_account(self, c: Component, replication: str = "LRS") -> str:
        sa = self.m.resource("data", "azurerm_storage_account", c.name, c)
        sa.set("name", self.global_name(c, 24, hyphens=False))
        self._common(sa, c)
        sa.set("account_tier", "Standard")
        sa.set("account_replication_type", replication)
        sa.set("min_tls_version", "TLS1_2")
        sa.set("https_traffic_only_enabled", True)
        sa.set("allow_nested_items_to_be_public", False)
        sa.set("shared_access_key_enabled", False)
        sa.set("default_to_oauth_authentication", True)
        self._tags(sa)
        self.needs("storage")
        return f"azurerm_storage_account.{sa.labels[1]}"

    def build_storage_object(self, c: Component) -> None:
        sa = self._storage_account(c, "ZRS" if c.flag("multi_az") else "LRS")
        cont = self.m.resource("data", "azurerm_storage_container", c.name, c)
        cont.set("name", kebab(c.label or c.name, max_len=63))
        cont.set("storage_account_id", Expr(sa + ".id"))
        cont.set("container_access_type", "private")
        self.h[c.id].update(account=sa, container=f"azurerm_storage_container.{cont.labels[1]}", container_block=cont)
        self.m.output(f"{c.name}_storage_account", Expr(sa + ".name"), f"Storage account of {self.label(c)}.")

    def build_database_nosql(self, c: Component) -> None:
        acc = self.m.resource("data", "azurerm_cosmosdb_account", c.name, c)
        acc.set("name", self.global_name(c, 44))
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
        db.set("name", kebab(c.label or c.name))
        db.set("resource_group_name", Expr(addr + ".resource_group_name"))
        db.set("account_name", Expr(addr + ".name"))
        cont = self.m.resource("data", "azurerm_cosmosdb_sql_container", c.name, c)
        cont.set("name", "items")
        cont.set("resource_group_name", Expr(addr + ".resource_group_name"))
        cont.set("account_name", Expr(addr + ".name"))
        cont.set("database_name", Expr(f"azurerm_cosmosdb_sql_database.{db.labels[1]}.name"))
        cont.set("partition_key_paths", ["/" + (c.props.get("hash_key") or "id")])
        self.needs("cosmos")
        self.h[c.id].update(account=addr, database=f"azurerm_cosmosdb_sql_database.{db.labels[1]}")
        self.m.output(f"{c.name}_endpoint", Expr(addr + ".endpoint"), f"Endpoint of {self.label(c)}.")

    def _servicebus(self) -> str:
        if not self.m.has("azurerm_servicebus_namespace", "main"):
            ns = self.m.resource("messaging", "azurerm_servicebus_namespace", "main")
            fake = Component(id="__sb__", kind="messaging.queue", label="bus", cloud="azure", name="main")
            ns.set("name", self.global_name(fake, 50))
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
        q.set("name", kebab(c.label or c.name))
        q.set("namespace_id", Expr(ns + ".id"))
        if c.flag("fifo"):
            q.set("requires_session", True)
        self.h[c.id].update(queue=f"azurerm_servicebus_queue.{q.labels[1]}", ns=ns)

    def build_messaging_topic(self, c: Component) -> None:
        ns = self._servicebus()
        t = self.m.resource("messaging", "azurerm_servicebus_topic", c.name, c)
        t.set("name", kebab(c.label or c.name))
        t.set("namespace_id", Expr(ns + ".id"))
        self.h[c.id].update(topic=f"azurerm_servicebus_topic.{t.labels[1]}", ns=ns)

    def build_devops_container_registry(self, c: Component) -> None:
        r = self.m.resource("compute", "azurerm_container_registry", c.name, c)
        r.set("name", self.global_name(c, 50, hyphens=False))
        self._common(r, c)
        r.set("sku", "Basic")
        r.set("admin_enabled", False)
        self._tags(r)
        self.needs("acr")
        addr = f"azurerm_container_registry.{r.labels[1]}"
        self.h[c.id].update(acr=addr)
        self.m.output(f"{c.name}_login_server", Expr(addr + ".login_server"), f"Login server of {self.label(c)}.")

    def _engine(self, c: Component) -> str:
        if c.variant == "mssql":
            return "sqlserver"
        if c.variant in ("postgresql", "mysql"):
            return {"postgresql": "postgres"}.get(c.variant, c.variant)
        e = (c.props.get("engine") or "postgres").lower()
        return {"postgresql": "postgres", "pg": "postgres", "mssql": "sqlserver", "sql server": "sqlserver"}.get(e, e)

    def _db_admin(self) -> tuple[Expr, Expr, Expr]:
        oid = self.m.variable("db_admin_object_id", "string", "Object ID of the Entra ID user, group or service principal that administers the databases.", has_default=False)
        name = self.m.variable("db_admin_name", "string", "Display name (or UPN) of that database administrator.", has_default=False)
        kind = self.m.variable("db_admin_type", "string", "Type of the database administrator: User, Group or ServicePrincipal.", "User")
        return oid, name, kind

    def _private_dns(self, c: Component, zone: str, vnet: Component) -> str:
        name = snake(zone.replace(".", "_"))
        if not self.m.has("azurerm_private_dns_zone", name):
            z = self.m.resource("network", "azurerm_private_dns_zone", name)
            z.set("name", zone)
            z.set("resource_group_name", self.rg_name(c))
            self._tags(z)
            link = self.m.resource("network", "azurerm_private_dns_zone_virtual_network_link", name)
            link.set("name", template(Expr("var.name_prefix"), "-" + kebab(zone, max_len=60)))
            link.set("private_dns_zone_id", Expr(f"azurerm_private_dns_zone.{name}.id"))
            link.set("virtual_network_id", Expr(self.h[vnet.id]["vnet"] + ".id"))
            link.set("registration_enabled", False)
        return f"azurerm_private_dns_zone.{name}"

    def _private_endpoint(self, c: Component, target_id: Expr, subresource: str, zone: str) -> None:
        sub = self.subnet_of(c)
        vnet = self.arch.get(sub["vnet"]) if self.arch.get(sub["vnet"]) else self._vnet_of(c)
        dns = self._private_dns(c, zone, vnet)
        pe = self.m.resource("network", "azurerm_private_endpoint", c.name, c)
        pe.set("name", template(Expr("var.name_prefix"), "-" + kebab(c.label or c.name) + "-pe"))
        self._common(pe, c)
        pe.set("subnet_id", Expr(sub["subnet"] + ".id"))
        psc = pe.block("private_service_connection")
        psc.set("name", kebab(c.label or c.name) + "-connection")
        psc.set("private_connection_resource_id", target_id)
        psc.set("subresource_names", [subresource])
        psc.set("is_manual_connection", False)
        g = pe.block("private_dns_zone_group")
        g.set("name", "default")
        g.set("private_dns_zone_ids", [Expr(dns + ".id")])
        self._tags(pe)

    def build_database_sql(self, c: Component) -> None:
        engine = self._engine(c)
        sub = self.subnet_of(c, create=False)
        private = sub is not None
        if engine == "mariadb":
            return self.skip(c, "unsupported-engine", f'"{self.label(c)}" uses MariaDB. Azure Database for MariaDB is retired, so set shape data engine to mysql or postgres')
        if engine not in DB_PORTS:
            return self.skip(c, "unsupported-engine", f'"{self.label(c)}" uses {engine}. Set shape data engine to postgres, mysql or sqlserver')
        oid, admin_name, admin_type = self._db_admin()
        client = self._client()
        if engine == "postgres":
            self.needs("postgres")
            s = self.m.resource("data", "azurerm_postgresql_flexible_server", c.name, c)
            s.set("name", self.global_name(c, 63))
            self._common(s, c)
            s.set("version", c.props.get("engine_version") or "16")
            ha = c.flag("multi_az")
            s.set("sku_name", c.props.get("size") or ("GP_Standard_D2ds_v5" if ha else "B_Standard_B1ms"))
            s.set("storage_mb", c.int_prop("storage_gb", 32) * 1024)
            s.set("backup_retention_days", 7)
            auth = s.block("authentication")
            auth.set("active_directory_auth_enabled", True)
            auth.set("password_auth_enabled", False)
            auth.set("tenant_id", Expr(client + ".tenant_id"))
            if ha:
                s.block("high_availability").set("mode", "ZoneRedundant")
            s.set("public_network_access_enabled", not private)
            if private:
                vnet = self.arch.get(sub["vnet"]) or self._vnet_of(c)
                if self.delegate(sub, "Microsoft.DBforPostgreSQL/flexibleServers", ["Microsoft.Network/virtualNetworks/subnets/join/action"], c):
                    dns = self._private_dns(c, f"{kebab(c.label or c.name)}.private.postgres.database.azure.com", vnet)
                    s.set("delegated_subnet_id", Expr(sub["subnet"] + ".id"))
                    s.set("private_dns_zone_id", Expr(dns + ".id"))
                    s.set("depends_on", [Expr(f"azurerm_private_dns_zone_virtual_network_link.{dns.split('.', 1)[1]}")])
            s.block("lifecycle").set("ignore_changes", [Expr("zone"), Expr("high_availability[0].standby_availability_zone")])
            self._tags(s)
            addr = f"azurerm_postgresql_flexible_server.{s.labels[1]}"
            adm = self.m.resource("data", "azurerm_postgresql_flexible_server_active_directory_administrator", c.name, c)
            adm.set("server_name", Expr(addr + ".name"))
            adm.set("resource_group_name", Expr(addr + ".resource_group_name"))
            adm.set("tenant_id", Expr(client + ".tenant_id"))
            adm.set("object_id", oid)
            adm.set("principal_name", admin_name)
            adm.set("principal_type", admin_type)
            db = self.m.resource("data", "azurerm_postgresql_flexible_server_database", c.name, c)
            db.set("name", snake(c.label or c.name, fallback="app"))
            db.set("server_id", Expr(addr + ".id"))
            db.set("charset", "UTF8")
            db.set("collation", "en_US.utf8")
            self.h[c.id].update(server=addr, host=Expr(addr + ".fqdn"), port=5432, private=private, engine=engine, fw="azurerm_postgresql_flexible_server_firewall_rule")
            self.m.output(f"{c.name}_fqdn", Expr(addr + ".fqdn"), f"Hostname of {self.label(c)}.")
        elif engine == "mysql":
            self.needs("mysql")
            self.m.require("random", "hashicorp/random", self.settings.provider_versions.get("random", RANDOM_VERSION))
            pw = self.m.resource("data", "random_password", c.name, c)
            pw.set("length", 32)
            pw.set("special", True)
            s = self.m.resource("data", "azurerm_mysql_flexible_server", c.name, c)
            s.set("name", self.global_name(c, 63))
            self._common(s, c)
            s.set("version", c.props.get("engine_version") or "8.0.21")
            s.set("sku_name", c.props.get("size") or "B_Standard_B1ms")
            s.set("administrator_login", "dbadmin")
            s.set("administrator_password", Expr(f"random_password.{pw.labels[1]}.result"))
            s.set("backup_retention_days", 7)
            if private:
                vnet = self.arch.get(sub["vnet"]) or self._vnet_of(c)
                if self.delegate(sub, "Microsoft.DBforMySQL/flexibleServers", ["Microsoft.Network/virtualNetworks/subnets/join/action"], c):
                    dns = self._private_dns(c, f"{kebab(c.label or c.name)}.private.mysql.database.azure.com", vnet)
                    s.set("delegated_subnet_id", Expr(sub["subnet"] + ".id"))
                    s.set("private_dns_zone_id", Expr(dns + ".id"))
                    s.set("depends_on", [Expr(f"azurerm_private_dns_zone_virtual_network_link.{dns.split('.', 1)[1]}")])
            s.block("lifecycle").set("ignore_changes", [Expr("zone")])
            self._tags(s)
            addr = f"azurerm_mysql_flexible_server.{s.labels[1]}"
            db = self.m.resource("data", "azurerm_mysql_flexible_database", c.name, c)
            db.set("name", snake(c.label or c.name, fallback="app"))
            db.set("resource_group_name", Expr(addr + ".resource_group_name"))
            db.set("server_name", Expr(addr + ".name"))
            db.set("charset", "utf8mb4")
            db.set("collation", "utf8mb4_unicode_ci")
            self.warn("password-in-state", f'"{self.label(c)}": MySQL flexible server needs an admin password, so one is generated and kept in Terraform state. Protect the state file', c)
            self.h[c.id].update(server=addr, host=Expr(addr + ".fqdn"), port=3306, private=private, engine=engine, fw="azurerm_mysql_flexible_server_firewall_rule")
            self.m.output(f"{c.name}_fqdn", Expr(addr + ".fqdn"), f"Hostname of {self.label(c)}.")
        else:
            self.needs("sql")
            s = self.m.resource("data", "azurerm_mssql_server", c.name, c)
            s.set("name", self.global_name(c, 63))
            self._common(s, c)
            s.set("version", "12.0")
            s.set("minimum_tls_version", "1.2")
            s.set("public_network_access_enabled", not private)
            ad = s.block("azuread_administrator")
            ad.set("login_username", admin_name)
            ad.set("object_id", oid)
            ad.set("azuread_authentication_only", True)
            s.block("identity").set("type", "SystemAssigned")
            self._tags(s)
            addr = f"azurerm_mssql_server.{s.labels[1]}"
            db = self.m.resource("data", "azurerm_mssql_database", c.name, c)
            db.set("name", kebab(c.label or c.name))
            db.set("server_id", Expr(addr + ".id"))
            db.set("sku_name", c.props.get("size") or "S0")
            db.set("zone_redundant", c.flag("multi_az"))
            self._tags(db)
            if private:
                self._private_endpoint(c, Expr(addr + ".id"), "sqlServer", "privatelink.database.windows.net")
            self.h[c.id].update(server=addr, host=Expr(addr + ".fully_qualified_domain_name"), port=1433, private=private, engine=engine, fw="azurerm_mssql_firewall_rule")
            self.m.output(f"{c.name}_fqdn", Expr(addr + ".fully_qualified_domain_name"), f"Hostname of {self.label(c)}.")

    def build_database_cache(self, c: Component) -> None:
        self.needs("cache")
        r = self.m.resource("data", "azurerm_managed_redis", c.name, c)
        r.set("name", self.global_name(c, 60))
        self._common(r, c)
        r.set("sku_name", c.props.get("size") or "Balanced_B0")
        r.set("high_availability_enabled", c.flag("multi_az"))
        r.set("public_network_access", "Disabled" if self.subnet_of(c, create=False) else "Enabled")
        dd = r.block("default_database")
        dd.set("access_keys_authentication_enabled", False)
        dd.set("client_protocol", "Encrypted")
        self._tags(r)
        addr = f"azurerm_managed_redis.{r.labels[1]}"
        if self.subnet_of(c, create=False):
            self._private_endpoint(c, Expr(addr + ".id"), "redisEnterprise", "privatelink.redis.azure.net")
        self.h[c.id].update(redis=addr, host=Expr(addr + ".hostname"), port=10000)
        self.info("managed-redis", f'"{self.label(c)}" uses Azure Managed Redis, which replaces Azure Cache for Redis for new deployments', c)
        self.m.output(f"{c.name}_hostname", Expr(addr + ".hostname"), f"Hostname of {self.label(c)}.")

    # ---------------------------------------------------------------- compute

    def _public_ingress(self, c: Component) -> bool:
        return any(r.verb == "ingress" and r.target == c.id for r in self.relations)

    def _ssh_key(self) -> Expr:
        return self.m.variable("ssh_public_key", "string", "SSH public key for the admin user on Linux virtual machines.", has_default=False)

    def _image(self, block: Block, c: Component) -> None:
        img = block.block("source_image_reference")
        img.set("publisher", "Canonical")
        img.set("offer", "ubuntu-24_04-lts")
        img.set("sku", "server")
        img.set("version", "latest")

    def build_compute_vm(self, c: Component) -> None:
        if c.props.get("absorbed_by"):
            return
        self.needs("compute")
        sub = self.subnet_of(c)
        public = self._public_ingress(c)
        pip_addr = None
        if public:
            pip = self.m.resource("compute", "azurerm_public_ip", c.name, c)
            pip.set("name", template(Expr("var.name_prefix"), "-" + kebab(c.label or c.name) + "-ip"))
            self._common(pip, c)
            pip.set("allocation_method", "Static")
            pip.set("sku", "Standard")
            self._tags(pip)
            pip_addr = f"azurerm_public_ip.{pip.labels[1]}"
        nic = self.m.resource("compute", "azurerm_network_interface", c.name, c)
        nic.set("name", template(Expr("var.name_prefix"), "-" + kebab(c.label or c.name) + "-nic"))
        self._common(nic, c)
        ipc = nic.block("ip_configuration")
        ipc.set("name", "internal")
        ipc.set("subnet_id", Expr(sub["subnet"] + ".id"))
        ipc.set("private_ip_address_allocation", "Dynamic")
        if pip_addr:
            ipc.set("public_ip_address_id", Expr(pip_addr + ".id"))
        self._tags(nic)
        vm = self.m.resource("compute", "azurerm_linux_virtual_machine", c.name, c)
        vm.set("name", self.res_name(c, max_len=40))
        self._common(vm, c)
        vm.set("size", c.props.get("size") or "Standard_B2s")
        vm.set("admin_username", "azureuser")
        vm.set("network_interface_ids", [Expr(f"azurerm_network_interface.{nic.labels[1]}.id")])
        vm.set("disable_password_authentication", True)
        vm.set("secure_boot_enabled", True)
        vm.set("vtpm_enabled", True)
        key = vm.block("admin_ssh_key")
        key.set("username", "azureuser")
        key.set("public_key", self._ssh_key())
        od = vm.block("os_disk")
        od.set("caching", "ReadWrite")
        od.set("storage_account_type", "StandardSSD_LRS")
        self._image(vm, c)
        vm.block("identity").set("type", "SystemAssigned")
        self._tags(vm)
        addr = f"azurerm_linux_virtual_machine.{vm.labels[1]}"
        self.h[c.id].update(vm=addr, nic=f"azurerm_network_interface.{nic.labels[1]}", principal=Expr(addr + ".identity[0].principal_id"),
                            subnet=sub, port=c.int_prop("port", 80), pip=pip_addr)
        self.m.output(f"{c.name}_private_ip", Expr(addr + ".private_ip_address"), f"Private IP of {self.label(c)}.")

    def build_compute_autoscaling(self, c: Component) -> None:
        self.needs("compute")
        members = [m for m in self.of("compute.vm") if m.props.get("absorbed_by") == c.id]
        src = members[0] if members else c
        sub = self.subnet_of(src)
        n = max(len(members), 1)
        ss = self.m.resource("compute", "azurerm_linux_virtual_machine_scale_set", c.name, c)
        ss.set("name", self.res_name(c, max_len=40))
        self._common(ss, c)
        ss.set("sku", src.props.get("size") or c.props.get("size") or "Standard_B2s")
        ss.set("instances", c.int_prop("count", n))
        ss.set("admin_username", "azureuser")
        ss.set("disable_password_authentication", True)
        ss.set("secure_boot_enabled", True)
        ss.set("vtpm_enabled", True)
        ss.set("upgrade_mode", "Manual")
        key = ss.block("admin_ssh_key")
        key.set("username", "azureuser")
        key.set("public_key", self._ssh_key())
        self._image(ss, c)
        od = ss.block("os_disk")
        od.set("caching", "ReadWrite")
        od.set("storage_account_type", "StandardSSD_LRS")
        ni = ss.block("network_interface")
        ni.set("name", "primary")
        ni.set("primary", True)
        ipc = ni.block("ip_configuration")
        ipc.set("name", "internal")
        ipc.set("primary", True)
        ipc.set("subnet_id", Expr(sub["subnet"] + ".id"))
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
        min_r = c.int_prop("min", n)
        cap.set("default", c.int_prop("count", n))
        cap.set("minimum", min_r)
        cap.set("maximum", max(c.int_prop("max", max(2 * n, 2)), min_r))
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
        self.h[c.id].update(vmss=addr, ipc=ipc, principal=Expr(addr + ".identity[0].principal_id"), subnet=sub,
                            port=src.int_prop("port", c.int_prop("port", 80)))
        for m in members:
            self.h[m.id].update(self.h[c.id])

    def build_compute_kubernetes(self, c: Component) -> None:
        self.needs("aks", "compute")
        sub = self.subnet_of(c, create=False)
        k = self.m.resource("compute", "azurerm_kubernetes_cluster", c.name, c)
        k.set("name", self.res_name(c))
        self._common(k, c)
        k.set("dns_prefix", Expr(f'"${{var.name_prefix}}-{kebab(c.label or c.name, max_len=20)}"'))
        k.set("kubernetes_version", c.props.get("version"))
        k.set("oidc_issuer_enabled", True)
        k.set("workload_identity_enabled", True)
        pool = k.block("default_node_pool")
        pool.set("name", "system")
        pool.set("vm_size", c.props.get("size") or "Standard_D2s_v5")
        pool.set("node_count", c.int_prop("count", 2))
        if sub is not None:
            pool.set("vnet_subnet_id", Expr(sub["subnet"] + ".id"))
        k.block("identity").set("type", "SystemAssigned")
        npf = k.block("network_profile")
        npf.set("network_plugin", "azure")
        npf.set("network_plugin_mode", "overlay")
        k.block("node_provisioning_profile").set("mode", "Manual")
        self._tags(k)
        addr = f"azurerm_kubernetes_cluster.{k.labels[1]}"
        self.h[c.id].update(aks=addr, principal=Expr(addr + ".kubelet_identity[0].object_id"))
        self.info("workload-identity", f'"{self.label(c)}": grants from connectors go to the kubelet identity. Use Workload Identity for per-pod access', c)
        self.m.output(f"{c.name}_cluster_name", Expr(addr + ".name"), f"Name of the {self.label(c)} cluster.")

    def _logs(self) -> str:
        if not self.m.has("azurerm_log_analytics_workspace", "main"):
            w = self.m.resource("compute", "azurerm_log_analytics_workspace", "main")
            w.set("name", template(Expr("var.name_prefix"), "-logs"))
            self._common(w, None)
            w.set("sku", "PerGB2018")
            w.set("retention_in_days", 30)
            self._tags(w)
            self.needs("logs")
        return "azurerm_log_analytics_workspace.main"

    def _environment(self, c: Component) -> str:
        sub = self.subnet_of(c, create=False)
        key = sub["subnet"] if sub else "main"
        name = "main" if sub is None else sub["subnet"].split(".", 1)[1]
        if not self.m.has("azurerm_container_app_environment", name):
            env = self.m.resource("compute", "azurerm_container_app_environment", name)
            env.set("name", template(Expr("var.name_prefix"), "-" + kebab(name) + "-env"))
            self._common(env, c)
            env.set("log_analytics_workspace_id", Expr(self._logs() + ".id"))
            if sub is not None and self.delegate(sub, "Microsoft.App/environments", ["Microsoft.Network/virtualNetworks/subnets/join/action"], c):
                env.set("infrastructure_subnet_id", Expr(sub["subnet"] + ".id"))
            wp = env.block("workload_profile")
            wp.set("name", "Consumption")
            wp.set("workload_profile_type", "Consumption")
            self._tags(env)
            self.needs("app")
        _ = key
        return f"azurerm_container_app_environment.{name}"

    def build_compute_container_service(self, c: Component) -> None:
        env = self._environment(c)
        app = self.m.resource("compute", "azurerm_container_app", c.name, c)
        app.set("name", Expr(f'trimsuffix(substr("${{var.name_prefix}}-{kebab(c.label or c.name, max_len=30)}", 0, 32), "-")'))
        app.set("container_app_environment_id", Expr(env + ".id"))
        app.set("resource_group_name", self.rg_name(c))
        app.set("revision_mode", "Single")
        app.set("workload_profile_name", "Consumption")
        ident = app.block("identity")
        ident.set("type", "SystemAssigned")
        t = app.block("template")
        t.set("min_replicas", c.int_prop("min", 0))
        t.set("max_replicas", c.int_prop("max", 10))
        cont = t.block("container")
        cont.set("name", kebab(c.label or c.name, max_len=30))
        image = c.props.get("image")
        cont.set("image", image or "mcr.microsoft.com/k8se/quickstart:latest")
        if not image:
            self.info("placeholder-image", f'"{self.label(c)}" runs Microsoft\'s quickstart image. Set shape data image=... to deploy your own', c)
        cont.set("cpu", 0.5)
        cont.set("memory", c.props.get("memory") or "1Gi")
        public = self._public_ingress(c) or any(r.verb in ("routes", "origin") and r.target == c.id for r in self.relations)
        ing = app.block("ingress")
        ing.set("external_enabled", public)
        ing.set("target_port", c.int_prop("port", 80))
        tw = ing.block("traffic_weight")
        tw.set("percentage", 100)
        tw.set("latest_revision", True)
        self._tags(app)
        addr = f"azurerm_container_app.{app.labels[1]}"
        self.h[c.id].update(app=addr, container=cont, identity=ident, block=app, principal=Expr(addr + ".identity[0].principal_id"),
                            fqdn=Expr(addr + ".ingress[0].fqdn"), port=c.int_prop("port", 80))
        self.m.output(f"{c.name}_fqdn", Expr(addr + ".ingress[0].fqdn"), f"Hostname of {self.label(c)}.")

    def build_compute_function(self, c: Component) -> None:
        self.needs("web", "storage")
        holder = Component(id=c.id + "__storage", kind="storage.object", label=(c.label or c.name) + " fn", cloud="azure", name=c.name + "_fn")
        sa = self._storage_account(holder)
        cont = self.m.resource("compute", "azurerm_storage_container", f"{c.name}_deployments")
        cont.set("name", "deployments")
        cont.set("storage_account_id", Expr(sa + ".id"))
        cont.set("container_access_type", "private")
        plan = self.m.resource("compute", "azurerm_service_plan", c.name, c)
        plan.set("name", template(Expr("var.name_prefix"), "-" + kebab(c.label or c.name) + "-plan"))
        self._common(plan, c)
        plan.set("os_type", "Linux")
        plan.set("sku_name", "FC1")
        self._tags(plan)
        runtime = (c.props.get("runtime") or "python").lower()
        rt_name, rt_version = {
            "python": ("python", "3.12"), "node": ("node", "22"), "nodejs": ("node", "22"), "javascript": ("node", "22"),
            "typescript": ("node", "22"), "dotnet": ("dotnet-isolated", "8.0"), "java": ("java", "21"), "powershell": ("powershell", "7.4"),
        }.get(runtime, ("python", "3.12"))
        fn = self.m.resource("compute", "azurerm_function_app_flex_consumption", c.name, c)
        fn.set("name", self.global_name(c, 60))
        self._common(fn, c)
        fn.set("service_plan_id", Expr(f"azurerm_service_plan.{plan.labels[1]}.id"))
        fn.set("storage_container_type", "blobContainer")
        fn.set("storage_container_endpoint", Expr(f'"${{{sa}.primary_blob_endpoint}}${{azurerm_storage_container.{cont.labels[1]}.name}}"'))
        fn.set("storage_authentication_type", "SystemAssignedIdentity")
        fn.set("runtime_name", rt_name)
        fn.set("runtime_version", rt_version)
        fn.set("maximum_instance_count", c.int_prop("max", 40))
        fn.set("instance_memory_in_mb", c.int_prop("memory", 2048))
        settings: dict[str, Any] = {}
        fn.set("app_settings", settings)
        sub = self.subnet_of(c, create=False)
        if sub is not None and self.delegate(sub, "Microsoft.App/environments", ["Microsoft.Network/virtualNetworks/subnets/join/action"], c):
            fn.set("virtual_network_subnet_id", Expr(sub["subnet"] + ".id"))
        fn.block("site_config")
        fn.block("identity").set("type", "SystemAssigned")
        self._tags(fn)
        addr = f"azurerm_function_app_flex_consumption.{fn.labels[1]}"
        owner = self.m.resource("iam", "azurerm_role_assignment", f"{c.name}_deployment_storage")
        owner.set("scope", Expr(sa + ".id"))
        owner.set("role_definition_name", "Storage Blob Data Owner")
        owner.set("principal_id", Expr(addr + ".identity[0].principal_id"))
        self.h[c.id].update(function=addr, principal=Expr(addr + ".identity[0].principal_id"), settings=settings, fn_block=fn,
                            fqdn=Expr(addr + ".default_hostname"), in_vnet=sub is not None)
        self.info("function-code", f'"{self.label(c)}": Terraform creates the Function App. Deploy the code and declare triggers in it (func azure functionapp publish)', c)
        self.m.output(f"{c.name}_hostname", Expr(addr + ".default_hostname"), f"Hostname of {self.label(c)}.")

    # ------------------------------------------------------------------- edge

    def build_edge_load_balancer(self, c: Component) -> None:
        self.lb_targets[c.id] = []
        public = c.flag("public") if c.props.get("public") else any(
            r.target == c.id and r.verb in ("ingress", "origin", "alias") for r in self.relations
        )
        self.h[c.id].update(public=public, gateway=c.variant == "application_gateway")
        if public or self.h[c.id]["gateway"]:
            pip = self.m.resource("edge", "azurerm_public_ip", c.name, c)
            pip.set("name", template(Expr("var.name_prefix"), "-" + kebab(c.label or c.name) + "-ip"))
            self._common(pip, c)
            pip.set("allocation_method", "Static")
            pip.set("sku", "Standard")
            pip.set("domain_name_label", Expr(f'"${{var.name_prefix}}-{kebab(c.label or c.name, max_len=30)}"'))
            self._tags(pip)
            self.h[c.id]["pip"] = f"azurerm_public_ip.{pip.labels[1]}"
            self.m.output(f"{c.name}_ip", Expr(f"azurerm_public_ip.{pip.labels[1]}.ip_address"), f"Public IP of {self.label(c)}.")

    def build_edge_cdn(self, c: Component) -> None:
        self.needs("cdn")
        p = self.m.resource("edge", "azurerm_cdn_frontdoor_profile", c.name, c)
        p.set("name", self.res_name(c))
        p.set("resource_group_name", self.rg_name(c))
        p.set("sku_name", "Standard_AzureFrontDoor")
        self._tags(p)
        e = self.m.resource("edge", "azurerm_cdn_frontdoor_endpoint", c.name, c)
        e.set("name", self.global_name(c, 46))
        e.set("cdn_frontdoor_profile_id", Expr(f"azurerm_cdn_frontdoor_profile.{p.labels[1]}.id"))
        self._tags(e)
        addr = f"azurerm_cdn_frontdoor_endpoint.{e.labels[1]}"
        self.h[c.id].update(profile=f"azurerm_cdn_frontdoor_profile.{p.labels[1]}", endpoint=addr, routes=0)
        self.m.output(f"{c.name}_hostname", Expr(addr + ".host_name"), f"Hostname of {self.label(c)}.")

    def build_edge_api_gateway(self, c: Component) -> None:
        self.needs("apim")
        a = self.m.resource("edge", "azurerm_api_management", c.name, c)
        a.set("name", self.global_name(c, 50))
        self._common(a, c)
        a.set("publisher_name", self.m.variable("apim_publisher_name", "string", "Publisher name shown in API Management.", self.settings.name_prefix))
        a.set("publisher_email", self.m.variable("apim_publisher_email", "string", "Publisher email for API Management notifications.", has_default=False))
        a.set("sku_name", "Consumption_0")
        a.block("identity").set("type", "SystemAssigned")
        self._tags(a)
        addr = f"azurerm_api_management.{a.labels[1]}"
        self.h[c.id].update(apim=addr)
        self.m.output(f"{c.name}_gateway_url", Expr(addr + ".gateway_url"), f"Gateway URL of {self.label(c)}.")

    def build_edge_dns(self, c: Component) -> None:
        domain = c.props.get("domain") or _domain_in(c.label)
        z = self.m.resource("edge", "azurerm_dns_zone", c.name, c)
        if domain:
            z.set("name", domain)
        else:
            z.set("name", self.m.variable(f"{c.name}_domain", "string", f"Domain name for the {self.label(c)} zone.", has_default=False))
        z.set("resource_group_name", self.rg_name(c))
        self._tags(z)
        addr = f"azurerm_dns_zone.{z.labels[1]}"
        self.h[c.id].update(zone=addr, records=0)
        self.m.output(f"{c.name}_name_servers", Expr(addr + ".name_servers"), f"Name servers for {self.label(c)}.")

    # -------------------------------------------------------------- relations

    def _grant(self, src: Component, scope: Expr, role: str, name: str) -> bool:
        principal = self.h[src.id].get("principal")
        if principal is None:
            return False
        if self.m.has("azurerm_role_assignment", name):
            return True
        r = self.m.resource("iam", "azurerm_role_assignment", name)
        r.set("scope", scope)
        r.set("role_definition_name", role)
        r.set("principal_id", principal)
        return True

    def _setting(self, c: Component, key: str, value: Any) -> None:
        h = self.h[c.id]
        if "settings" in h:
            h["settings"][key] = value
        elif "container" in h:
            e = h["container"].block("env")
            e.set("name", key)
            e.set("value", value)

    def wire_uses(self, rel: Relation, src: Component, dst: Component) -> None:
        access = rel.props.get("access", "readwrite")
        hd = self.h[dst.id]
        nm = f"{src.name}_{dst.name}"
        if dst.kind == "storage.object":
            role = {"read": "Storage Blob Data Reader"}.get(access, "Storage Blob Data Contributor")
            ok = self._grant(src, Expr(hd["container"] + ".id"), role, nm)
            self._setting(src, self.env_name(dst, "BLOB_URL"), Expr(f'"${{{hd["account"]}.primary_blob_endpoint}}${{{hd["container"]}.name}}"'))
        elif dst.kind in ("messaging.queue", "messaging.topic"):
            target = hd.get("queue") or hd.get("topic")
            ok = True
            if access in ("write", "readwrite"):
                ok = self._grant(src, Expr(target + ".id"), "Azure Service Bus Data Sender", nm + "_send")
            if ok and access in ("read", "readwrite") and dst.kind == "messaging.queue":
                ok = self._grant(src, Expr(target + ".id"), "Azure Service Bus Data Receiver", nm + "_receive")
            role = "Service Bus data roles"
            self._setting(src, "SERVICEBUS_NAMESPACE", Expr(f'"${{{hd["ns"]}.name}}.servicebus.windows.net"'))
            self._setting(src, self.env_name(dst, "NAME"), Expr(target + ".name"))
        elif dst.kind == "database.nosql":
            principal = self.h[src.id].get("principal")
            if principal is None:
                return self.unwired(rel, "no managed identity to grant")
            ra = self.m.resource("iam", "azurerm_cosmosdb_sql_role_assignment", nm)
            ra.set("resource_group_name", Expr(hd["account"] + ".resource_group_name"))
            ra.set("account_name", Expr(hd["account"] + ".name"))
            definition = "00000000-0000-0000-0000-000000000001" if access == "read" else "00000000-0000-0000-0000-000000000002"
            ra.set("role_definition_id", Expr(f'"${{{hd["account"]}.id}}/sqlRoleDefinitions/{definition}"'))
            ra.set("principal_id", principal)
            ra.set("scope", Expr(hd["account"] + ".id"))
            self._setting(src, self.env_name(dst, "ENDPOINT"), Expr(hd["account"] + ".endpoint"))
            self.effect(rel, "Cosmos DB data-plane role assignment")
            return
        elif dst.kind == "security.secret":
            role = "Key Vault Secrets User"
            ok = self._grant(src, Expr(hd["vault"] + ".id"), role, nm)
            self._setting(src, self.env_name(dst, "VAULT_URI"), Expr(hd["vault"] + ".vault_uri"))
        elif dst.kind == "security.kms":
            role = "Key Vault Crypto User"
            ok = self._grant(src, Expr(hd["vault"] + ".id"), role, nm)
            self._setting(src, self.env_name(dst, "KEY_ID"), Expr(hd["key"] + ".id"))
        else:
            return self.unwired(rel, f"no access rule for {dst.kind}")
        if not ok:
            return self.unwired(rel, f'"{self.label(src)}" has no managed identity to grant')
        self.effect(rel, f"role assignment: {role}")

    def wire_connects(self, rel: Relation, src: Component, dst: Component) -> None:
        hd = self.h[dst.id]
        paas = src.kind in ("compute.function", "compute.container_service")
        src_sub = self.subnet_of(src, create=False) if src.kind != "compute.kubernetes" else self.subnet_of(src, create=False)
        if dst.kind == "database.sql":
            if hd["private"] and src_sub is None:
                self.warn("unreachable", f'"{self.label(src)}" connects to "{self.label(dst)}", which only has a private address. Draw "{self.label(src)}" inside a subnet of the same virtual network', src)
                return self.unwired(rel, "no VNet path")
            if not hd["private"] and paas and not self.m.has(hd["fw"], f"{dst.name}_azure_services"):
                fw = self.m.resource("data", hd["fw"], f"{dst.name}_azure_services")
                fw.set("name", "allow-azure-services")
                if hd["engine"] == "mysql":
                    fw.set("resource_group_name", Expr(hd["server"] + ".resource_group_name"))
                    fw.set("server_name", Expr(hd["server"] + ".name"))
                else:
                    fw.set("server_id", Expr(hd["server"] + ".id"))
                fw.set("start_ip_address", "0.0.0.0")
                fw.set("end_ip_address", "0.0.0.0")
                self.warn("azure-services-firewall", f'"{self.label(dst)}" allows connections from Azure services so "{self.label(src)}" can reach it. Draw both inside a virtual network for private access', dst)
            self._setting(src, self.env_name(dst, "HOST"), hd["host"])
            if hd["engine"] in ("postgres", "sqlserver"):
                self.info("entra-db-user", f'"{self.label(src)}" signs in to "{self.label(dst)}" with its managed identity. Create the matching database role inside the database', src)
            self.effect(rel, f"network path to {self.label(dst)} on port {hd['port']}")
        else:
            if src_sub is None and self.subnet_of(dst, create=False) is not None:
                self.warn("unreachable", f'"{self.label(src)}" connects to "{self.label(dst)}" through a private endpoint, so draw it inside the same virtual network', src)
                return self.unwired(rel, "no VNet path")
            self._setting(src, self.env_name(dst, "HOST"), hd["host"])
            self.info("redis-access", f'"{self.label(src)}" needs a Redis access policy assignment for its managed identity on "{self.label(dst)}"', src)
            self.effect(rel, f"network path to {self.label(dst)}")

    def wire_pulls(self, rel: Relation, src: Component, dst: Component) -> None:
        acr = self.h[dst.id]["acr"]
        hs = self.h[src.id]
        if src.kind == "compute.container_service" and "block" in hs:
            uai = self.m.resource("iam", "azurerm_user_assigned_identity", f"{src.name}_pull")
            uai.set("name", template(Expr("var.name_prefix"), "-" + kebab(src.label or src.name) + "-pull"))
            self._common(uai, src)
            self._tags(uai)
            ra = self.m.resource("iam", "azurerm_role_assignment", f"{src.name}_{dst.name}_acr_pull")
            ra.set("scope", Expr(acr + ".id"))
            ra.set("role_definition_name", "AcrPull")
            ra.set("principal_id", Expr(f"azurerm_user_assigned_identity.{uai.labels[1]}.principal_id"))
            ident: Block = hs["identity"]
            ident.set("type", "SystemAssigned, UserAssigned")
            ident.set("identity_ids", [Expr(f"azurerm_user_assigned_identity.{uai.labels[1]}.id")])
            reg = hs["block"].block("registry")
            reg.set("server", Expr(acr + ".login_server"))
            reg.set("identity", Expr(f"azurerm_user_assigned_identity.{uai.labels[1]}.id"))
            hs["block"].set("depends_on", [Expr(f"azurerm_role_assignment.{ra.labels[1]}")])
            self.effect(rel, "AcrPull through a user-assigned identity")
        elif src.kind == "compute.kubernetes":
            self._grant(src, Expr(acr + ".id"), "AcrPull", f"{src.name}_{dst.name}_acr_pull")
            self.effect(rel, "AcrPull for the kubelet identity")
        elif self._grant(src, Expr(acr + ".id"), "AcrPull", f"{src.name}_{dst.name}_acr_pull"):
            self.effect(rel, "AcrPull role assignment")
        else:
            self.unwired(rel, "no managed identity to grant")

    def wire_ingress(self, rel: Relation, src: Component, dst: Component) -> None:
        hd = self.h[dst.id]
        if dst.kind in ("compute.vm", "compute.autoscaling"):
            port = int(rel.props.get("port") or hd.get("port") or 80)
            self.allow(hd["subnet"], port, "Internet", f"{self.label(src)} to {self.label(dst)}")
            if dst.kind == "compute.autoscaling":
                self.warn("vmss-public", f'"{self.label(dst)}" receives traffic from users directly. Put a load balancer in front of a scale set', dst)
            self.effect(rel, f"public IP and NSG rule on port {port}")
        else:
            self.effect(rel, "public endpoint")

    def wire_routes(self, rel: Relation, src: Component, dst: Component) -> None:
        if src.kind == "edge.api_gateway":
            return self._api_route(rel, src, dst)
        hl = self.h[src.id]
        hd = self.h[dst.id]
        port = int(rel.props.get("port") or hd.get("port") or 80)
        if hl["gateway"]:
            if dst.kind in ("compute.container_service", "compute.function"):
                target = {"fqdn": hd["fqdn"], "port": 443, "https": True}
            elif dst.kind == "compute.vm":
                target = {"ip": Expr(hd["vm"] + ".private_ip_address"), "port": port, "https": False}
                self.allow(hd["subnet"], port, "VirtualNetwork", f"{self.label(src)} to {self.label(dst)}")
            elif dst.kind == "compute.autoscaling":
                target = {"vmss": True, "port": port, "https": False}
                self.allow(hd["subnet"], port, "VirtualNetwork", f"{self.label(src)} to {self.label(dst)}")
            else:
                return self.unwired(rel, f"Application Gateway cannot route to {dst.kind}")
        else:
            if dst.kind not in ("compute.vm", "compute.autoscaling"):
                return self.unwired(rel, "Azure Load Balancer only routes to virtual machines and scale sets. Use an Application Gateway for apps and functions")
            source = "Internet" if hl["public"] else "VirtualNetwork"
            self.allow(hd["subnet"], port, source, f"{self.label(src)} to {self.label(dst)}")
            self.allow(hd["subnet"], port, "AzureLoadBalancer", "Load balancer health probe")
            target = {"port": port}
        target.update(component=dst, path=rel.props.get("path"))
        self.lb_targets[src.id].append(target)
        self.effect(rel, f"backend on port {target['port']}")

    def _api_route(self, rel: Relation, api: Component, dst: Component) -> None:
        ha = self.h[api.id]
        hd = self.h[dst.id]
        if dst.kind not in ("compute.container_service", "compute.function"):
            return self.unwired(rel, f"API Management routes to apps and functions here, not {dst.kind}")
        path = (rel.props.get("path") or f"/{kebab(dst.label or dst.name)}").strip("/").rstrip("*").rstrip("/") or kebab(dst.label or dst.name)
        base = Expr(f'"https://${{{hd["fqdn"].text}}}"') if dst.kind == "compute.container_service" else Expr(f'"https://${{{hd["fqdn"].text}}}/api"')
        a = self.m.resource("edge", "azurerm_api_management_api", f"{api.name}_{dst.name}")
        a.set("name", kebab(dst.label or dst.name))
        a.set("resource_group_name", Expr(ha["apim"] + ".resource_group_name"))
        a.set("api_management_name", Expr(ha["apim"] + ".name"))
        a.set("revision", "1")
        a.set("display_name", self.label(dst))
        a.set("path", path)
        a.set("protocols", ["https"])
        a.set("service_url", base)
        a.set("subscription_required", False)
        for method in ("GET", "POST", "PUT", "DELETE"):
            op = self.m.resource("edge", "azurerm_api_management_api_operation", f"{api.name}_{dst.name}_{method.lower()}")
            op.set("operation_id", f"{method.lower()}-all")
            op.set("api_name", Expr(f"azurerm_api_management_api.{a.labels[1]}.name"))
            op.set("api_management_name", Expr(ha["apim"] + ".name"))
            op.set("resource_group_name", Expr(ha["apim"] + ".resource_group_name"))
            op.set("display_name", f"{method} any path")
            op.set("method", method)
            op.set("url_template", "/*")
        self.effect(rel, f"API Management API at /{path}")

    def wire_origin(self, rel: Relation, src: Component, dst: Component) -> None:
        hc = self.h[src.id]
        hd = self.h[dst.id]
        if dst.kind == "storage.object":
            host = Expr(hd["account"] + ".primary_blob_host")
            blk: Block = hd["container_block"]
            blk.set("container_access_type", "blob")
            for b in self.m.sections["data"]:
                if isinstance(b, Block) and b.labels == ["azurerm_storage_account", hd["account"].split(".", 1)[1]]:
                    b.set("allow_nested_items_to_be_public", True)
            self.warn("public-blobs", f'"{self.label(dst)}" is served by Front Door, so its blobs become publicly readable', dst)
        elif dst.kind == "edge.load_balancer" and self.h[dst.id].get("pip"):
            host = Expr(self.h[dst.id]["pip"] + ".fqdn")
        elif dst.kind in ("compute.container_service", "compute.function"):
            host = hd["fqdn"]
        else:
            return self.unwired(rel, f"Front Door cannot use {dst.kind} as an origin")
        nm = f"{src.name}_{dst.name}"
        og = self.m.resource("edge", "azurerm_cdn_frontdoor_origin_group", nm)
        og.set("name", kebab(dst.label or dst.name))
        og.set("cdn_frontdoor_profile_id", Expr(hc["profile"] + ".id"))
        lb = og.block("load_balancing")
        lb.set("sample_size", 4)
        lb.set("successful_samples_required", 3)
        hp = og.block("health_probe")
        hp.set("interval_in_seconds", 100)
        hp.set("path", "/")
        hp.set("protocol", "Https")
        hp.set("request_type", "HEAD")
        o = self.m.resource("edge", "azurerm_cdn_frontdoor_origin", nm)
        o.set("name", kebab(dst.label or dst.name))
        o.set("cdn_frontdoor_origin_group_id", Expr(f"azurerm_cdn_frontdoor_origin_group.{og.labels[1]}.id"))
        o.set("enabled", True)
        o.set("host_name", host)
        o.set("origin_host_header", host)
        o.set("certificate_name_check_enabled", True)
        o.set("http_port", 80)
        o.set("https_port", 443)
        o.set("priority", 1)
        o.set("weight", 1000)
        r = self.m.resource("edge", "azurerm_cdn_frontdoor_route", nm)
        r.set("name", kebab(dst.label or dst.name))
        r.set("cdn_frontdoor_endpoint_id", Expr(hc["endpoint"] + ".id"))
        r.set("cdn_frontdoor_origin_group_id", Expr(f"azurerm_cdn_frontdoor_origin_group.{og.labels[1]}.id"))
        r.set("cdn_frontdoor_origin_ids", [Expr(f"azurerm_cdn_frontdoor_origin.{o.labels[1]}.id")])
        path = rel.props.get("path")
        if not path and hc["routes"] > 0:
            path = f"/{kebab(dst.label or dst.name)}/*"
            self.warn("route-path", f'"{self.label(src)}" has several origins without paths, so "{self.label(dst)}" serves {path}. Put the path on the connector label', src)
        hc["routes"] += 1
        r.set("patterns_to_match", [path or "/*"])
        r.set("supported_protocols", ["Http", "Https"])
        r.set("forwarding_protocol", "HttpsOnly")
        r.set("https_redirect_enabled", True)
        r.set("link_to_default_domain", True)
        self.effect(rel, "Front Door origin and route")

    def wire_triggers(self, rel: Relation, src: Component, dst: Component) -> None:
        hd = self.h[dst.id]
        hs = self.h[src.id]
        if src.kind == "messaging.queue":
            self._grant(dst, Expr(hs["queue"] + ".id"), "Azure Service Bus Data Receiver", f"{dst.name}_{src.name}_trigger")
            self._setting(dst, "ServiceBusConnection__fullyQualifiedNamespace", Expr(f'"${{{hs["ns"]}.name}}.servicebus.windows.net"'))
            self._setting(dst, self.env_name(src, "QUEUE"), Expr(hs["queue"] + ".name"))
        elif src.kind == "messaging.topic":
            sub = self.m.resource("messaging", "azurerm_servicebus_subscription", f"{src.name}_{dst.name}")
            sub.set("name", kebab(dst.label or dst.name, max_len=50))
            sub.set("topic_id", Expr(hs["topic"] + ".id"))
            sub.set("max_delivery_count", 10)
            self._grant(dst, Expr(hs["topic"] + ".id"), "Azure Service Bus Data Receiver", f"{dst.name}_{src.name}_trigger")
            self._setting(dst, "ServiceBusConnection__fullyQualifiedNamespace", Expr(f'"${{{hs["ns"]}.name}}.servicebus.windows.net"'))
            self._setting(dst, self.env_name(src, "TOPIC"), Expr(hs["topic"] + ".name"))
            self._setting(dst, self.env_name(src, "SUBSCRIPTION"), Expr(f"azurerm_servicebus_subscription.{sub.labels[1]}.name"))
        elif src.kind == "storage.object":
            self._grant(dst, Expr(hs["account"] + ".id"), "Storage Blob Data Owner", f"{dst.name}_{src.name}_trigger")
            self._setting(dst, "BlobTrigger__blobServiceUri", Expr(hs["account"] + ".primary_blob_endpoint"))
            self._setting(dst, self.env_name(src, "CONTAINER"), Expr(hs["container"] + ".name"))
        else:
            return self.unwired(rel, f"{src.kind} cannot trigger a function here")
        _ = hd
        self.effect(rel, "identity-based trigger settings and role (declare the trigger in the function code)")

    def wire_subscribes(self, rel: Relation, src: Component, dst: Component) -> None:
        sub = self.m.resource("messaging", "azurerm_servicebus_subscription", f"{src.name}_{dst.name}")
        sub.set("name", kebab(dst.label or dst.name, max_len=50))
        sub.set("topic_id", Expr(self.h[src.id]["topic"] + ".id"))
        sub.set("max_delivery_count", 10)
        sub.set("forward_to", Expr(self.h[dst.id]["queue"] + ".name"))
        self.effect(rel, "Service Bus subscription forwarding to the queue")

    def wire_encrypts(self, rel: Relation, src: Component, dst: Component) -> None:
        self.unwired(rel, "customer managed keys are not generated for Azure yet. Set tf.* attributes on the resource to add one")

    def wire_alias(self, rel: Relation, src: Component, dst: Component) -> None:
        hz = self.h[src.id]
        domain = _domain_in(rel.label)
        zone_name = Expr(hz["zone"] + ".name")
        if domain and domain.endswith(_domain_in(src.label) or "\x00"):
            name = domain[: -len(_domain_in(src.label) or "")].rstrip(".") or "@"
        elif domain:
            name = domain.split(".")[0]
        else:
            name = "@" if hz["records"] == 0 else kebab(dst.label or dst.name)
        hz["records"] += 1
        nm = f"{src.name}_{dst.name}"
        if dst.kind == "edge.load_balancer" and self.h[dst.id].get("pip"):
            target = Expr(self.h[dst.id]["pip"] + ".id")
        elif dst.kind == "compute.vm" and self.h[dst.id].get("pip"):
            target = Expr(self.h[dst.id]["pip"] + ".id")
        elif dst.kind == "edge.cdn":
            if name == "@":
                name = "www"
            rec = self.m.resource("edge", "azurerm_dns_cname_record", nm)
            rec.set("name", name)
            rec.set("zone_name", zone_name)
            rec.set("resource_group_name", Expr(hz["zone"] + ".resource_group_name"))
            rec.set("ttl", 300)
            rec.set("record", Expr(self.h[dst.id]["endpoint"] + ".host_name"))
            self.warn("frontdoor-domain", f'"{self.label(dst)}" also needs a Front Door custom domain for this name before it serves traffic', dst)
            self.effect(rel, "CNAME record")
            return
        else:
            return self.unwired(rel, f"DNS records for {dst.kind} are not generated")
        rec = self.m.resource("edge", "azurerm_dns_a_record", nm)
        rec.set("name", name)
        rec.set("zone_name", zone_name)
        rec.set("resource_group_name", Expr(hz["zone"] + ".resource_group_name"))
        rec.set("ttl", 300)
        rec.set("target_resource_id", target)
        self.effect(rel, "A record pointing at the public IP")

    # ----------------------------------------------------------------- finish

    def finish(self) -> None:
        for c in self.of("edge.load_balancer"):
            targets = self.lb_targets.get(c.id, [])
            if not targets:
                self.warn("lb-without-targets", f'"{self.label(c)}" has no targets, so it was not generated', c)
                continue
            if self.h[c.id]["gateway"]:
                self._app_gateway(c, targets)
            else:
                self._load_balancer(c, targets)
        for c in self.of("compute.function"):
            h = self.h[c.id]
            if not h.get("settings"):
                h["fn_block"].body = [i for i in h["fn_block"].body if getattr(i, "name", None) != "app_settings"]
        for vnet in self.of("network.vpc") + ([self.implicit_vnet] if self.implicit_vnet else []):
            hv = self.h[vnet.id]
            if not hv.get("nat"):
                continue
            for info in hv["subnets"]:
                if info.get("dedicated") or (info["delegation"] or "").startswith(("Microsoft.DBfor", "Microsoft.Sql")):
                    continue
                a = self.m.resource("network", "azurerm_subnet_nat_gateway_association", info["subnet"].split(".", 1)[1])
                a.set("subnet_id", Expr(info["subnet"] + ".id"))
                a.set("nat_gateway_id", Expr(hv["nat"] + ".id"))
        self.provider.set("resource_providers_to_register", sorted(self.rp))

    def _load_balancer(self, c: Component, targets: list[dict[str, Any]]) -> None:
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
            sub = self.subnet_of(c)
            fe.set("subnet_id", Expr(sub["subnet"] + ".id"))
            fe.set("private_ip_address_allocation", "Dynamic")
        self._tags(lb)
        addr = f"azurerm_lb.{lb.labels[1]}"
        for t in targets:
            dst = t["component"]
            nm = f"{c.name}_{dst.name}"
            pool = self.m.resource("edge", "azurerm_lb_backend_address_pool", nm)
            pool.set("name", kebab(dst.label or dst.name))
            pool.set("loadbalancer_id", Expr(addr + ".id"))
            probe = self.m.resource("edge", "azurerm_lb_probe", nm)
            probe.set("name", kebab(dst.label or dst.name) + "-probe")
            probe.set("loadbalancer_id", Expr(addr + ".id"))
            probe.set("protocol", "Tcp")
            probe.set("port", t["port"])
            rule = self.m.resource("edge", "azurerm_lb_rule", nm)
            rule.set("name", kebab(dst.label or dst.name) + "-rule")
            rule.set("loadbalancer_id", Expr(addr + ".id"))
            rule.set("protocol", "Tcp")
            rule.set("frontend_port", 80 if len(targets) == 1 else t["port"])
            rule.set("backend_port", t["port"])
            rule.set("frontend_ip_configuration_name", "frontend")
            rule.set("backend_address_pool_ids", [Expr(f"azurerm_lb_backend_address_pool.{pool.labels[1]}.id")])
            rule.set("probe_id", Expr(f"azurerm_lb_probe.{probe.labels[1]}.id"))
            rule.set("disable_outbound_snat", True)
            hd = self.h[dst.id]
            if dst.kind == "compute.vm":
                a = self.m.resource("edge", "azurerm_network_interface_backend_address_pool_association", nm)
                a.set("network_interface_id", Expr(hd["nic"] + ".id"))
                a.set("ip_configuration_name", "internal")
                a.set("backend_address_pool_id", Expr(f"azurerm_lb_backend_address_pool.{pool.labels[1]}.id"))
            else:
                ipc: Block = hd["ipc"]
                existing = ipc.get("load_balancer_backend_address_pool_ids") or []
                ipc.set("load_balancer_backend_address_pool_ids", list(existing) + [Expr(f"azurerm_lb_backend_address_pool.{pool.labels[1]}.id")])
        if len(targets) > 1:
            self.info("lb-ports", f'"{self.label(c)}" has several targets, so each listens on its own port. Azure Load Balancer is layer 4 and cannot route by path', c)

    def _app_gateway(self, c: Component, targets: list[dict[str, Any]]) -> None:
        hl = self.h[c.id]
        vnet = self._vnet_of(c)
        sub = self.arch.ancestor(c, ["network.subnet"])
        if sub is not None and "subnet" in self.h[sub.id]:
            info = self.h[sub.id]
        else:
            info = self._add_subnet(vnet, f"{c.name}_subnet", None)
            self.info("gateway-subnet", f'"{self.label(c)}" needs a subnet of its own, so one was added', c)
        info["dedicated"] = True
        self.allow(info, 80, "Internet", "Public traffic to the Application Gateway")
        self.allow(info, 65200, "GatewayManager", "Application Gateway v2 infrastructure")
        for b in self.m.sections["network"]:
            if isinstance(b, Block) and b.labels and b.labels[0] == "azurerm_network_security_rule" and b.get("source_address_prefix") == "GatewayManager":
                b.set("destination_port_range", "65200-65535")
                b.set("destination_address_prefix", "*")
        ag = self.m.resource("edge", "azurerm_application_gateway", c.name, c)
        ag.set("name", self.res_name(c))
        self._common(ag, c)
        sku = ag.block("sku")
        sku.set("name", "Standard_v2")
        sku.set("tier", "Standard_v2")
        asc = ag.block("autoscale_configuration")
        asc.set("min_capacity", c.int_prop("min", 1))
        asc.set("max_capacity", c.int_prop("max", 2))
        gic = ag.block("gateway_ip_configuration")
        gic.set("name", "gateway")
        gic.set("subnet_id", Expr(info["subnet"] + ".id"))
        fp = ag.block("frontend_port")
        fp.set("name", "http")
        fp.set("port", 80)
        fic = ag.block("frontend_ip_configuration")
        fic.set("name", "public")
        fic.set("public_ip_address_id", Expr(hl["pip"] + ".id"))
        ssl = ag.block("ssl_policy")
        ssl.set("policy_type", "Predefined")
        ssl.set("policy_name", "AppGwSslPolicy20220101")
        names = []
        for t in targets:
            dst = t["component"]
            n = kebab(dst.label or dst.name)
            names.append((n, t))
            pool = ag.block("backend_address_pool")
            pool.set("name", n)
            if "fqdn" in t:
                pool.set("fqdns", [t["fqdn"]])
            elif "ip" in t:
                pool.set("ip_addresses", [t["ip"]])
            bs = ag.block("backend_http_settings")
            bs.set("name", n)
            bs.set("cookie_based_affinity", "Disabled")
            bs.set("port", t["port"])
            bs.set("protocol", "Https" if t.get("https") else "Http")
            bs.set("request_timeout", 30)
            bs.set("probe_name", n)
            if t.get("https"):
                bs.set("pick_host_name_from_backend_address", True)
            pr = ag.block("probe")
            pr.set("name", n)
            pr.set("protocol", "Https" if t.get("https") else "Http")
            pr.set("path", dst.props.get("health_path") or "/")
            pr.set("interval", 30)
            pr.set("timeout", 30)
            pr.set("unhealthy_threshold", 3)
            if t.get("https"):
                pr.set("pick_host_name_from_backend_http_settings", True)
            else:
                pr.set("host", "127.0.0.1")
            if t.get("vmss"):
                ipc: Block = self.h[dst.id]["ipc"]
                existing = ipc.get("application_gateway_backend_address_pool_ids") or []
                ipc.set("application_gateway_backend_address_pool_ids", list(existing) + [Expr(f'one([for p in azurerm_application_gateway.{ag.labels[1]}.backend_address_pool : p.id if p.name == "{n}"])')])
        listener = ag.block("http_listener")
        listener.set("name", "http")
        listener.set("frontend_ip_configuration_name", "public")
        listener.set("frontend_port_name", "http")
        listener.set("protocol", "Http")
        default = next((n for n, t in names if not t.get("path")), names[0][0])
        rule = ag.block("request_routing_rule")
        rule.set("name", "default")
        rule.set("priority", 100)
        rule.set("http_listener_name", "http")
        paths = [(n, t) for n, t in names if t.get("path") and n != default]
        if paths:
            rule.set("rule_type", "PathBasedRouting")
            rule.set("url_path_map_name", "paths")
            upm = ag.block("url_path_map")
            upm.set("name", "paths")
            upm.set("default_backend_address_pool_name", default)
            upm.set("default_backend_http_settings_name", default)
            for n, t in paths:
                pr = upm.block("path_rule")
                pr.set("name", n)
                pr.set("paths", [t["path"]])
                pr.set("backend_address_pool_name", n)
                pr.set("backend_http_settings_name", n)
        else:
            rule.set("rule_type", "Basic")
            rule.set("backend_address_pool_name", default)
            rule.set("backend_http_settings_name", default)
        self._tags(ag)
        self.info("http-only", f'"{self.label(c)}" listens on HTTP port 80. Add a certificate and HTTPS listener for production', c)


def _domain_in(text: str) -> Optional[str]:
    m = re.search(r"\b((?:[a-z0-9-]+\.)+[a-z]{2,})\b", (text or "").lower())
    if not m:
        return None
    candidate = m.group(1)
    if re.fullmatch(r"[a-z]+\d*\.(?:nano|micro|small|medium|large|xlarge|\d+xlarge|metal)", candidate):
        return None
    return candidate
