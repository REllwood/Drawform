"""The service catalog: which diagram words and icons mean which cloud service.

Every entry maps a phrase to a cloud-neutral kind, optionally tied to one
cloud and a variant. A phrase tied to a cloud (such as "Lambda") identifies
both the service and the cloud. A neutral phrase (such as "load balancer")
identifies only the service, and the cloud then comes from context.

Only phrases whose generated Terraform matches the drawn service are listed.
Services the generators do not build (for example App Runner or EventBridge)
are listed in UNSUPPORTED so they are reported instead of being mapped to
something that looks similar.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Callable, Optional

# ---------------------------------------------------------------------------
# Kinds


@dataclass(frozen=True)
class Kind:
    id: str
    title: str
    category: str
    """File the resources go into: network, compute, data, messaging, edge, security."""
    container: bool = False
    """Can enclose other shapes (VPC, subnet, region, security group...)."""
    resource: bool = True
    """False for scopes and actors, which shape the output but are not resources."""


KINDS: dict[str, Kind] = {
    k.id: k
    for k in [
        Kind("scope.cloud", "Cloud boundary", "scope", container=True, resource=False),
        Kind("scope.account", "Account, project or subscription", "scope", container=True, resource=False),
        Kind("scope.region", "Region", "scope", container=True, resource=False),
        Kind("scope.zone", "Availability zone", "scope", container=True, resource=False),
        Kind("scope.resource_group", "Resource group", "network", container=True),
        Kind("network.vpc", "Virtual network", "network", container=True),
        Kind("network.subnet", "Subnet", "network", container=True),
        Kind("network.security_group", "Security group", "network", container=True),
        Kind("network.internet_gateway", "Internet gateway", "network"),
        Kind("network.nat_gateway", "NAT gateway", "network"),
        Kind("compute.autoscaling", "Auto scaling group", "compute", container=True),
        Kind("compute.vm", "Virtual machine", "compute"),
        Kind("compute.kubernetes", "Kubernetes cluster", "compute"),
        Kind("compute.container_service", "Container service", "compute"),
        Kind("compute.function", "Serverless function", "compute"),
        Kind("storage.object", "Object storage", "data"),
        Kind("database.sql", "SQL database", "data"),
        Kind("database.nosql", "NoSQL database", "data"),
        Kind("database.cache", "Cache", "data"),
        Kind("messaging.queue", "Queue", "messaging"),
        Kind("messaging.topic", "Topic", "messaging"),
        Kind("edge.load_balancer", "Load balancer", "edge"),
        Kind("edge.api_gateway", "API gateway", "edge"),
        Kind("edge.cdn", "CDN", "edge"),
        Kind("edge.dns", "DNS zone", "edge"),
        Kind("security.secret", "Secret store", "security"),
        Kind("security.kms", "Encryption key", "security"),
        Kind("devops.container_registry", "Container registry", "compute"),
        Kind("actor.user", "Users or internet", "actor", resource=False),
    ]
}

COMPUTE_KINDS = (
    "compute.vm",
    "compute.autoscaling",
    "compute.kubernetes",
    "compute.container_service",
    "compute.function",
)
CONTAINER_KINDS = tuple(k.id for k in KINDS.values() if k.container)


# ---------------------------------------------------------------------------
# Phrases
#
# (kind, cloud or None, variant or None, [phrases]). Phrases are matched as
# whole-token sequences after normalisation, so "s3" never matches "s30".


_PHRASES: list[tuple[str, Optional[str], Optional[str], list[str]]] = [
    # Scopes
    ("scope.cloud", "aws", None, ["aws cloud", "amazon web services", "aws"]),
    ("scope.cloud", "gcp", None, ["google cloud", "google cloud platform", "gcp"]),
    ("scope.cloud", "azure", None, ["microsoft azure", "azure", "azure cloud"]),
    ("scope.account", "aws", None, ["aws account"]),
    ("scope.account", "gcp", None, ["gcp project", "google cloud project"]),
    ("scope.account", "azure", None, ["azure subscription"]),
    ("scope.account", None, None, ["subscription"]),
    ("scope.account", None, None, ["account", "project", "project zone cloud service provider"]),
    ("scope.region", None, None, ["region", "aws region", "gcp region", "azure region"]),
    ("scope.zone", None, None, ["availability zone", "availability zones", "zone", "az"]),
    ("scope.resource_group", "azure", None, ["resource group", "resource groups"]),
    # Network
    ("network.vpc", "aws", None, ["amazon vpc", "aws vpc"]),
    ("network.vpc", "gcp", None, ["vpc network", "gcp vpc", "google vpc"]),
    ("network.vpc", None, None, ["virtual private cloud", "virtual private cloud vpc"]),
    ("network.vpc", "azure", None, ["vnet", "azure virtual network"]),
    ("network.vpc", None, None, ["vpc", "virtual network", "virtual networks"]),
    ("network.subnet", None, None, ["subnet", "subnets", "subnetwork", "public subnet", "private subnet"]),
    ("network.subnet", "azure", "with_nsg", ["subnet with network security group", "subnet with nsg"]),
    ("network.security_group", "azure", None, ["network security group", "network security groups", "nsg"]),
    ("network.security_group", None, None, ["security group", "security groups"]),
    ("network.internet_gateway", "aws", None, ["amazon vpc internet gateway", "igw"]),
    ("network.internet_gateway", None, None, ["internet gateway"]),
    ("network.nat_gateway", "aws", None, ["amazon vpc nat gateway"]),
    ("network.nat_gateway", "gcp", None, ["cloud nat"]),
    ("network.nat_gateway", "azure", None, ["azure nat gateway"]),
    ("network.nat_gateway", None, None, ["nat gateway", "nat gateways", "nat"]),
    # Compute
    ("compute.vm", "aws", None, ["ec2", "amazon ec2", "ec2 instance", "ec2 instances", "elastic compute cloud"]),
    ("compute.vm", "gcp", None, ["compute engine", "gce", "vm instance", "google compute engine"]),
    ("compute.vm", "azure", None, ["azure virtual machine", "azure vm"]),
    ("compute.vm", None, None, ["virtual machine", "virtual machines", "vm", "server", "web server", "app server", "application server", "instance", "virtual server"]),
    ("compute.autoscaling", "aws", None, ["auto scaling group", "auto scaling", "autoscaling group", "asg", "amazon ec2 auto scaling", "ec2 auto scaling"]),
    ("compute.autoscaling", "gcp", None, ["managed instance group", "managed instance groups", "mig", "instance group", "instance groups"]),
    ("compute.autoscaling", "azure", None, ["virtual machine scale set", "virtual machine scale sets", "vm scale set", "vm scale sets", "vmss", "scale set"]),
    ("compute.kubernetes", "aws", None, ["eks", "amazon eks", "elastic kubernetes service", "amazon elastic kubernetes service"]),
    ("compute.kubernetes", "gcp", None, ["gke", "kubernetes engine", "google kubernetes engine"]),
    ("compute.kubernetes", "azure", None, ["aks", "azure kubernetes service", "kubernetes services"]),
    ("compute.kubernetes", None, None, ["kubernetes", "k8s", "kubernetes cluster"]),
    ("compute.container_service", "aws", "fargate", ["ecs", "amazon ecs", "elastic container service", "fargate", "aws fargate", "ecs fargate", "ecs service"]),
    ("compute.container_service", "gcp", None, ["cloud run", "google cloud run", "cloud run service"]),
    ("compute.container_service", "azure", None, ["container apps", "container app", "azure container apps"]),
    ("compute.container_service", None, None, ["container service"]),
    ("compute.function", "aws", None, ["lambda", "aws lambda", "lambda function", "lambda functions"]),
    ("compute.function", "gcp", None, ["cloud functions", "cloud function", "cloud run functions", "google cloud functions"]),
    ("compute.function", "azure", None, ["azure functions", "azure function", "function app", "function apps"]),
    ("compute.function", None, None, ["function", "functions", "serverless function", "faas"]),
    ("devops.container_registry", "aws", None, ["ecr", "amazon ecr", "elastic container registry"]),
    ("devops.container_registry", "gcp", None, ["artifact registry", "google container registry", "gcr"]),
    ("devops.container_registry", "azure", None, ["azure container registry", "container registries", "acr"]),
    ("devops.container_registry", None, None, ["container registry", "docker registry", "image registry"]),
    # Data
    ("storage.object", "aws", None, ["s3", "amazon s3", "s3 bucket", "s3 buckets", "simple storage service", "amazon simple storage service"]),
    ("storage.object", "gcp", None, ["gcs", "google cloud storage", "gcs bucket"]),
    ("storage.object", "azure", None, ["blob storage", "storage account", "storage accounts", "azure storage", "azure blob storage", "blob container"]),
    ("storage.object", None, None, ["cloud storage", "bucket", "buckets", "object storage", "object store"]),
    ("database.sql", "aws", None, ["rds", "amazon rds", "relational database service", "rds instance", "db instance"]),
    ("database.sql", "aws", "aurora", ["aurora", "amazon aurora", "aurora cluster"]),
    ("database.sql", "gcp", None, ["cloud sql", "google cloud sql"]),
    ("database.sql", "azure", "postgresql", ["azure database for postgresql", "azure database for postgresql flexible server", "postgresql flexible server"]),
    ("database.sql", "azure", "mysql", ["azure database for mysql", "azure database for mysql flexible server", "mysql flexible server"]),
    ("database.sql", "azure", "mssql", ["azure sql", "azure sql database"]),
    # "SQL Database" is Azure's product name. The variant only matters there.
    ("database.sql", None, "mssql", ["sql database", "sql databases"]),
    ("database.sql", None, None, ["sql server database", "database", "databases", "db", "rdbms", "relational database", "postgres", "postgresql", "mysql", "mariadb", "sql server", "sql"]),
    ("database.nosql", "aws", None, ["dynamodb", "amazon dynamodb", "dynamo db", "dynamodb table"]),
    ("database.nosql", "gcp", None, ["firestore", "cloud firestore"]),
    ("database.nosql", "azure", None, ["cosmos db", "cosmosdb", "azure cosmos db"]),
    ("database.nosql", None, None, ["nosql", "nosql database", "key value store", "document database"]),
    ("database.cache", "aws", None, ["elasticache", "amazon elasticache", "elasticache for redis"]),
    ("database.cache", "gcp", None, ["memorystore", "memorystore for redis", "cloud memorystore"]),
    ("database.cache", "azure", None, ["azure cache for redis", "cache redis", "redis caches"]),
    ("database.cache", None, None, ["redis", "cache", "redis cache"]),
    # Messaging
    ("messaging.queue", "aws", None, ["sqs", "amazon sqs", "simple queue service", "sqs queue"]),
    ("messaging.queue", "gcp", "tasks", ["cloud tasks"]),
    ("messaging.queue", "azure", None, ["service bus", "azure service bus", "service bus queue", "service bus queues"]),
    ("messaging.queue", None, None, ["queue", "queues", "message queue"]),
    ("messaging.topic", "aws", None, ["sns", "amazon sns", "simple notification service", "sns topic"]),
    ("messaging.topic", "gcp", None, ["pub sub", "pubsub", "cloud pub sub", "google cloud pub sub", "pub sub topic"]),
    ("messaging.topic", "azure", None, ["service bus topic", "service bus topics"]),
    ("messaging.topic", None, None, ["topic", "topics"]),
    # Edge
    ("edge.load_balancer", "aws", "application", ["alb", "application load balancer"]),
    ("edge.load_balancer", "aws", None, ["elastic load balancing", "elb", "amazon elb"]),
    ("edge.load_balancer", "aws", "network", ["nlb", "network load balancer"]),
    ("edge.load_balancer", "gcp", None, ["cloud load balancing", "google cloud load balancing"]),
    ("edge.load_balancer", "azure", "application_gateway", ["application gateway", "application gateways", "app gateway"]),
    ("edge.load_balancer", "azure", None, ["azure load balancer"]),
    ("edge.load_balancer", None, None, ["load balancers", "load balancer", "lb", "load balancing"]),
    ("edge.api_gateway", "aws", None, ["amazon api gateway", "aws api gateway"]),
    ("edge.api_gateway", "gcp", None, ["google api gateway", "gcp api gateway"]),
    ("edge.api_gateway", "azure", None, ["api management", "api management services", "apim", "azure api management"]),
    ("edge.api_gateway", None, None, ["api gateway"]),
    ("edge.cdn", "aws", None, ["cloudfront", "amazon cloudfront"]),
    ("edge.cdn", "gcp", None, ["cloud cdn", "google cloud cdn"]),
    ("edge.cdn", "azure", None, ["front door", "front doors", "azure front door", "front door and cdn profiles", "cdn profiles", "azure cdn"]),
    ("edge.cdn", None, None, ["cdn", "content delivery network"]),
    ("edge.dns", "aws", None, ["route 53", "route53", "amazon route 53", "hosted zone"]),
    ("edge.dns", "gcp", None, ["cloud dns", "google cloud dns"]),
    ("edge.dns", "azure", None, ["azure dns"]),
    ("edge.dns", None, None, ["dns zones", "dns zone", "dns"]),
    # Security
    ("security.secret", "aws", None, ["secrets manager", "aws secrets manager"]),
    ("security.secret", "gcp", None, ["secret manager", "google secret manager"]),
    ("security.secret", "azure", None, ["key vault", "key vaults", "azure key vault"]),
    ("security.secret", None, None, ["secrets", "secret store"]),
    ("security.kms", "aws", None, ["kms", "aws kms", "key management service"]),
    ("security.kms", "gcp", None, ["cloud kms", "cloud key management service", "key management service"]),
    ("security.kms", None, None, ["encryption key", "kms key"]),
    # Actors
    ("actor.user", None, None, [
        "user", "users", "client", "clients", "customer", "customers", "end user", "end users",
        "browser", "web browser", "mobile", "mobile app", "mobile client", "internet", "the internet",
        "public internet", "web client", "phone", "laptop", "laptop computer", "desktop", "general user",
        "general users",
    ]),
]

# Services a label may name that contain a supported word but are something
# else ("RDS Proxy", "VPC peering"). They are reported, never mapped to the
# nearest match. Icons need no such list: an icon counts as a supported service
# only when every word of its name is explained (see classify.py).
UNSUPPORTED: list[tuple[Optional[str], list[str]]] = [
    ("aws", ["app runner", "eventbridge", "event bridge", "step functions", "kinesis", "redshift", "documentdb",
             "neptune", "memorydb", "elastic beanstalk", "lightsail", "aws batch", "aws glue", "athena", "opensearch",
             "cognito", "waf", "aws shield", "efs", "elastic file system", "fsx", "msk", "amazon mq",
             "global accelerator", "transit gateway", "direct connect", "vpn gateway", "appsync", "amplify",
             "spot fleet", "cloudtrail", "cloudwatch", "cloudformation", "certificate manager", "identity and access management",
             "vpc peering", "vpc endpoint", "vpc endpoints", "privatelink", "rds proxy", "database migration service", "dms",
             "lambda edge", "s3 glacier", "ec2 image builder", "site to site vpn", "client vpn", "elastic ip", "route table",
             "network acl", "dynamodb accelerator", "dynamodb streams", "ecs ec2", "sagemaker", "bedrock", "guardduty",
             "systems manager", "parameter store", "codepipeline", "codebuild", "codedeploy", "simple email service", "amazon ses",
             "timestream", "firehose", "storage gateway", "aws backup", "aws config", "amazon connect", "cloudfront functions",
             "iot core", "iot greengrass", "cloud map", "network firewall", "api gateway logs"]),
    ("gcp", ["bigquery", "bigtable", "spanner", "dataflow", "dataproc", "app engine", "cloud build", "cloud armor",
             "filestore", "apigee", "eventarc", "cloud workflows", "cloud composer", "vertex ai", "alloydb", "cloud vpn",
             "cloud interconnect", "cloud router", "cloud scheduler", "cloud logging", "cloud monitoring", "persistent disk",
             "cloud endpoints", "identity aware proxy", "cloud run for anthos", "anthos", "cloud datastore", "cloud run jobs"]),
    ("azure", ["event grid", "event hubs", "event hub", "logic apps", "logic app", "app service", "app services", "web app", "web apps",
               "static web app", "container instances", "synapse", "data factory", "azure files", "file shares", "storage queue",
               "queue storage", "table storage", "azure firewall", "azure bastion", "virtual network gateway", "expressroute", "express route",
               "sql managed instance", "traffic manager", "private endpoint", "private link", "azure monitor", "application insights",
               "log analytics", "azure active directory", "entra id", "azure devops", "azure openai", "azure batch", "databricks",
               "notification hubs", "signalr", "stream analytics", "iot hub", "managed disk", "network interface", "application security group"]),
    (None, ["memcached", "memcache", "elasticsearch", "kafka", "rabbitmq", "firewall", "vpn"]),
]

# Shapes that only group or decorate. They enclose other shapes but create
# nothing, so they are ignored rather than matched.
IGNORED = [
    "server contents", "corporate data center", "generic group", "data center", "on premises", "logo container",
    "app service plan", "app service plan container", "ecs cluster", "container apps environment", "container apps environments",
    "external data sources", "external infrastructure", "external saas providers", "infrastructure system", "logical grouping",
    "logical groups", "optional component", "replica pool", "colo dc", "container pod", "container system", "arch category", "custom group",
]

# Words in an icon's class name that say nothing about the service: Lucid's
# prefixes, sizes and styles, and words for one instance of the service.
ICON_NOISE = {
    "arch", "res", "icon", "container", "light", "dark", "alt", "alternate", "service", "services", "instance", "instances",
    "server", "servers", "cluster", "table", "bucket", "buckets", "with", "objects", "queue", "topic", "distribution",
    "repository", "default", "purple", "group", "logo", "contents",
}

# Generic pictograms from the AWS library's "general resources". A picture of a
# server is as often an on-premises machine as an EC2 instance.
PICTOGRAMS = {"server", "servers", "database", "generic", "traditional"}

CLOUD_WORDS = {
    "aws": "aws",
    "amazon": "aws",
    "gcp": "gcp",
    "google": "gcp",
    "azure": "azure",
    "microsoft": "azure",
}


# ---------------------------------------------------------------------------
# Normalisation

_CAMEL_1 = re.compile(r"([a-z])([A-Z])")
_CAMEL_2 = re.compile(r"([A-Z]+)([A-Z][a-z])")
_YEAR_SUFFIX = re.compile(r"([A-Za-z])((?:19|20)\d\d)(?![0-9])")
_DIGIT_WORD = re.compile(r"(\d)([A-Za-z]{2,})")
_CLOUD_SUFFIX = re.compile(r"^(aws|gcp|azure)(\d+|v\d+)$")
_NON_ALNUM = re.compile(r"[^a-z0-9]+")
_STOPWORDS = {"the", "a", "an", "of", "and", "for", "&"}
_VOCAB: set[str] = set()
_PAIRS: set[tuple[str, str]] = set()


def _vocab() -> set[str]:
    """Every word used by a phrase. Built lazily, after the phrase tables exist."""
    if not _VOCAB:
        for _, _, _, phrases in _PHRASES:
            for p in phrases:
                _VOCAB.update(_basic_tokens(p))
        for _, phrases in UNSUPPORTED:
            for p in phrases:
                _VOCAB.update(_basic_tokens(p))
        for p in IGNORED:
            _VOCAB.update(_basic_tokens(p))
        _VOCAB.update({"aws", "gcp", "azure", "amazon", "google", "microsoft"})
        for _, _, _, phrases in _PHRASES:
            for p in phrases:
                words = _basic_tokens(p)
                _PAIRS.update(zip(words, words[1:]))
    return _VOCAB


def _basic_tokens(text: str) -> list[str]:
    text = text.replace("/", " ").replace("&", " ")
    return [t for t in _NON_ALNUM.sub(" ", text.lower()).split() if t and t not in _STOPWORDS]


def _split_glued(word: str, vocab: set[str], parts: int = 3) -> Optional[list[str]]:
    """Split "awswafaws" into known words, using as few as possible."""
    for allowed in range(2, parts + 1):
        for i in range(2, len(word) - 1):
            if word[:i] in vocab:
                rest = [word[i:]] if word[i:] in vocab else _split_glued(word[i:], vocab, allowed - 1) if allowed > 2 else None
                if rest:
                    return [word[:i], *rest]
    return None


def _repair(words: list[str]) -> list[str]:
    """Fix camelCase splits using the phrase vocabulary.

    Lucid class names glue acronyms together ("VPCNATGateway") and split
    product names apart ("PostgreSQL" -> "Postgre", "SQL"). Words that only
    make sense joined are joined, and unknown runs of known words are split.
    """
    vocab = _vocab()
    out: list[str] = []
    for w in words:
        m = _CLOUD_SUFFIX.match(w)
        if m:
            out.append(m.group(1))
            continue
        if w in vocab or w.isdigit() or len(w) < 5:
            out.append(w)
            continue
        # A size or variant number glued to a word: "Users48" -> "users", "48".
        m = re.match(r"^([a-z]{3,})(\d+)$", w)
        if m and m.group(1) in vocab:
            out.extend([m.group(1), m.group(2)])
            continue
        out.extend(_split_glued(w, vocab) or [w])
    merged: list[str] = []
    i = 0
    while i < len(out):
        # Join only when the two words are not already a phrase of their own,
        # so "Auto" "Scaling" stays two words but "Cloud" "Front" becomes one.
        if i + 1 < len(out) and (out[i] + out[i + 1]) in vocab and (out[i], out[i + 1]) not in _PAIRS:
            merged.append(out[i] + out[i + 1])
            i += 2
            continue
        merged.append(out[i])
        i += 1
    return merged


def tokens(text: str, camel: bool = False) -> list[str]:
    """Split text into lowercase word tokens.

    With camel=True, camelCase and PascalCase identifiers (Lucid shape class
    names) are split as well: "ArchAmazonEC2AWS2024" becomes
    ["arch", "amazon", "ec2", "aws", "2024"].
    """
    if camel:
        text = _YEAR_SUFFIX.sub(r"\1 \2", text)
        text = _CAMEL_1.sub(r"\1 \2", text)
        text = _CAMEL_2.sub(r"\1 \2", text)
        text = _DIGIT_WORD.sub(r"\1 \2", text)
        text = text.replace("_", " ")
        return _repair(_basic_tokens(text))
    return _basic_tokens(text)


@dataclass(frozen=True)
class Phrase:
    kind: str
    cloud: Optional[str]
    variant: Optional[str]
    text: str
    words: tuple[str, ...]


def _build_phrases() -> list[Phrase]:
    out = []
    for kind, cloud, variant, phrases in _PHRASES:
        for p in phrases:
            out.append(Phrase(kind, cloud, variant, p, tuple(tokens(p))))
    # Longest phrases first, so "service bus topic" wins over "service bus".
    out.sort(key=lambda ph: (-len(ph.words), ph.text))
    return out


PHRASES = _build_phrases()
UNSUPPORTED_PHRASES = [
    (cloud, p, tuple(tokens(p))) for cloud, phrases in UNSUPPORTED for p in phrases
]
UNSUPPORTED_PHRASES.sort(key=lambda item: -len(item[2]))


def find_sequence(haystack: list[str], needle: tuple[str, ...]) -> int:
    """Index of `needle` as a contiguous run inside `haystack`, or -1."""
    n = len(needle)
    if n == 0 or n > len(haystack):
        return -1
    for i in range(len(haystack) - n + 1):
        if tuple(haystack[i : i + n]) == needle:
            return i
    return -1


def match_phrases(words: list[str], cloud: Optional[str] = None) -> list[tuple[Phrase, int]]:
    """All non-overlapping phrase matches, longest first.

    With `cloud`, phrases that belong to another cloud are left out.
    """
    used = [False] * len(words)
    found = []
    for phrase in PHRASES:
        if cloud and phrase.cloud and phrase.cloud != cloud:
            continue
        start = 0
        while True:
            idx = find_sequence(words[start:], phrase.words)
            if idx < 0:
                break
            idx += start
            span = range(idx, idx + len(phrase.words))
            if not any(used[i] for i in span):
                for i in span:
                    used[i] = True
                found.append((phrase, idx))
            start = idx + 1
    return found


IGNORED_PHRASES = sorted(((p, tuple(tokens(p))) for p in IGNORED), key=lambda item: -len(item[1]))


def match_ignored(words: list[str]) -> Optional[str]:
    for text, needle in IGNORED_PHRASES:
        if find_sequence(words, needle) >= 0:
            return text
    return None


def match_unsupported(words: list[str]) -> Optional[tuple[Optional[str], str]]:
    for cloud, text, needle in UNSUPPORTED_PHRASES:
        if find_sequence(words, needle) >= 0:
            return cloud, text
    return None


def cloud_words(words: list[str]) -> set[str]:
    return {CLOUD_WORDS[w] for w in words if w in CLOUD_WORDS}


# ---------------------------------------------------------------------------
# Hints read from free text (labels): regions, sizes, CIDRs, engines...

AWS_REGION = re.compile(
    r"\b((?:us|eu|ap|sa|ca|me|af|il|mx|cn)(?:-gov)?-(?:north|south|east|west|central|northeast|southeast|northwest|southwest)-\d)([a-f])?\b"
)
GCP_REGION = re.compile(
    r"\b((?:us|europe|asia|australia|northamerica|southamerica|me|africa)-(?:north|south|east|west|central|northeast|southeast|northwest|southwest)\d{1,2})(?:-([a-f]))?\b"
)
# Azure region names, written as Azure displays them. "UK South" and "uksouth" both match.
_AZURE_DISPLAY = """East US|East US 2|West US|West US 2|West US 3|Central US|North Central US|South Central US|West Central US|Canada Central
Canada East|Brazil South|Brazil Southeast|North Europe|West Europe|UK South|UK West|France Central|France South|Germany West Central|Germany North
Norway East|Norway West|Sweden Central|Switzerland North|Switzerland West|Poland Central|Italy North|Spain Central|Austria East|Belgium Central
Denmark East|Australia East|Australia Southeast|Australia Central|Australia Central 2|East Asia|Southeast Asia|Japan East|Japan West|Korea Central|Korea South
Central India|South India|West India|Jio India West|UAE North|UAE Central|South Africa North|South Africa West|Qatar Central|Israel Central
Mexico Central|Chile Central|Malaysia West|Indonesia Central|New Zealand North"""
AZURE_REGIONS = {"".join(name.lower().split()) for name in re.split(r"[|\n]", _AZURE_DISPLAY)}
# The names AWS shows next to its region codes.
AWS_REGION_NAMES = {
    "n virginia": "us-east-1", "north virginia": "us-east-1", "ohio": "us-east-2", "n california": "us-west-1", "oregon": "us-west-2",
    "ireland": "eu-west-1", "london": "eu-west-2", "paris": "eu-west-3", "frankfurt": "eu-central-1", "zurich": "eu-central-2",
    "stockholm": "eu-north-1", "milan": "eu-south-1", "spain": "eu-south-2", "sydney": "ap-southeast-2", "melbourne": "ap-southeast-4",
    "singapore": "ap-southeast-1", "tokyo": "ap-northeast-1", "seoul": "ap-northeast-2", "osaka": "ap-northeast-3", "mumbai": "ap-south-1",
    "hyderabad": "ap-south-2", "jakarta": "ap-southeast-3", "hong kong": "ap-east-1", "bahrain": "me-south-1", "uae": "me-central-1",
    "cape town": "af-south-1", "sao paulo": "sa-east-1", "montreal": "ca-central-1", "calgary": "ca-west-1", "tel aviv": "il-central-1",
}
CIDR = re.compile(r"\b(\d{1,3}(?:\.\d{1,3}){3}/\d{1,2})\b")
AWS_INSTANCE = re.compile(
    r"\b((?:db\.|cache\.)?[a-z][a-z0-9]*\d[a-z0-9-]*\.(?:nano|micro|small|medium|large|xlarge|\d+xlarge|metal))\b"
)
GCP_MACHINE = re.compile(
    r"\b((?:e2|n1|n2|n2d|n4|c2|c2d|c3|c3d|c4|t2a|t2d|m1|m2|m3|a2|a3|g2)-(?:standard|highmem|highcpu|micro|small|medium)(?:-\d+)?)\b"
)
GCP_SQL_TIER = re.compile(r"\b(db-(?:f1-micro|g1-small|custom-\d+-\d+|perf-optimized-n-\d+))\b")
AZURE_SIZE = re.compile(r"\b(Standard_[A-Za-z0-9_]+)\b")
_PORT = re.compile(r"(?:\bport\s*:?\s*|\b(?:tcp|udp|https?)\s*[/:( ]\s*|:)(\d{2,5})\b(?!\.\d)", re.IGNORECASE)
_CLOCK = re.compile(r"\b\d{1,2}:\d{2}(?::\d{2})?\b(?!\d)")
_SHORT_PORTS = {20, 21, 22, 23, 25, 53, 80, 88}
ENGINES = [
    ("sqlserver", ("sql", "server")),
    ("sqlserver", ("mssql",)),
    ("sqlserver", ("sqlserver",)),
    ("postgres", ("postgresql",)),
    ("postgres", ("postgres",)),
    ("mysql", ("mysql",)),
    ("mariadb", ("mariadb",)),
    ("oracle", ("oracle",)),
    ("memcached", ("memcached",)),
    ("valkey", ("valkey",)),
]


def port_in(text: str) -> Optional[int]:
    """A port such as ":8080", "port 5432" or "TCP/443". Clock times are not ports."""
    for m in _PORT.finditer(_CLOCK.sub(" ", text)):
        port = int(m.group(1))
        if port in _SHORT_PORTS or 100 <= port <= 65535:
            return port
    return None


def engine_in(words: list[str]) -> Optional[str]:
    return next((engine for engine, needle in ENGINES if find_sequence(words, needle) >= 0), None)


def regions_in(text: str) -> list[tuple[str, str, Optional[str]]]:
    """(cloud, region, zone letter) for every region code found in text."""
    out: list[tuple[str, str, Optional[str]]] = []
    lowered = text.lower()
    for m in AWS_REGION.finditer(lowered):
        out.append(("aws", m.group(1), m.group(2)))
    for m in GCP_REGION.finditer(lowered):
        out.append(("gcp", m.group(1), m.group(2)))
    words = _NON_ALNUM.sub(" ", lowered).split()
    i = 0
    while i < len(words):
        # Longest name first, so "East US 2" is not read as "East US".
        size = next((n for n in (4, 3, 2, 1) if "".join(words[i : i + n]) in AZURE_REGIONS and i + n <= len(words)), 0)
        if size:
            out.append(("azure", "".join(words[i : i + size]), None))
        i += size or 1
    return out


def aws_region_named(text: str) -> Optional[str]:
    """The region for a place name such as "Europe (Ireland)"."""
    text = " " + " ".join(tokens(text)) + " "
    return next((code for name, code in AWS_REGION_NAMES.items() if f" {name} " in text), None)


def label_hints(text: str) -> dict[str, str]:
    """Options a label states plainly, such as a CIDR, size, engine or port."""
    hints: dict[str, str] = {}
    words = tokens(text)
    if m := CIDR.search(text):
        hints["cidr"] = m.group(1)
    if m := AWS_INSTANCE.search(text.lower()):
        hints["size"] = m.group(1)
    elif m := GCP_SQL_TIER.search(text.lower()):
        hints["size"] = m.group(1)
    elif m := GCP_MACHINE.search(text.lower()):
        hints["size"] = m.group(1)
    elif m := AZURE_SIZE.search(text):
        hints["size"] = m.group(1)
    if engine := engine_in(words):
        hints["engine"] = engine
    if port := port_in(text):
        hints["port"] = str(port)
    # The first word wins: "Private subnet (no public access)" is private.
    exposure = next((w for w in words if w in ("public", "private", "internal")), None)
    if exposure or "internet facing" in " ".join(words):
        hints["public"] = "false" if exposure in ("private", "internal") else "true"
    if "fifo" in words:
        hints["fifo"] = "true"
    if "https" in words:
        hints["protocol"] = "https"
    for cloud, region, zone in regions_in(text):
        hints.setdefault("region", region)
        hints.setdefault("region_cloud", cloud)
        if zone:
            hints.setdefault("zone", region + zone if cloud == "aws" else f"{region}-{zone}")
    return hints


# ---------------------------------------------------------------------------
# Shape data keys

PROP_ALIASES = {
    "cloud": ["cloud", "cloud_provider"],
    "service": ["service", "service_type", "cloud_service"],
    "variant": ["variant", "flavour", "flavor"],
    "name": ["name", "tf_name", "terraform_name", "identifier"],
    "resource_name": ["resource_name", "cloud_name", "display_name"],
    "skip": ["skip", "ignore", "exclude"],
    "region": ["region", "location"],
    "zone": ["zone", "az", "availability_zone"],
    "cidr": ["cidr", "cidr_block", "address_space", "ip_range", "ip_cidr_range"],
    "public": ["public", "internet_facing", "is_public"],
    "engine": ["engine", "db_engine", "database_engine"],
    "engine_version": ["engine_version", "db_version", "database_version"],
    "size": ["size", "instance_type", "machine_type", "vm_size", "sku", "instance_class", "node_type"],
    "storage_gb": ["storage_gb", "disk_gb", "allocated_storage", "disk_size_gb", "storage"],
    "port": ["port", "container_port", "target_port", "listen_port"],
    "image": ["image", "container_image", "docker_image", "ami"],
    "runtime": ["runtime"],
    "handler": ["handler", "entry_point", "entrypoint"],
    "memory": ["memory", "memory_mb", "memory_size"],
    "min": ["min", "min_size", "min_instances", "min_count", "min_replicas"],
    "max": ["max", "max_size", "max_instances", "max_count", "max_replicas"],
    "count": ["count", "desired_count", "desired_capacity", "replicas", "node_count"],
    "version": ["version", "kubernetes_version", "k8s_version"],
    "fifo": ["fifo"],
    "domain": ["domain", "domain_name", "zone_name", "dns_name", "hostname"],
    "multi_az": ["multi_az", "ha", "high_availability"],
    "terraform_type": ["terraform_type", "tf_type", "resource_type"],
    "health_path": ["health_path", "health_check_path", "health_check"],
    "role": ["subnet_role"],
    "parent": ["parent", "contained_by"],
    "hash_key": ["hash_key", "partition_key"],
    "cpu": ["cpu", "vcpu"],
    "protocol": ["protocol", "listener_protocol"],
}
TEMPLATE_OPTIONS = ("size", "image", "port", "storage_gb", "health_path")
"""What the servers of an auto scaling group have in common."""
PLACEMENT_OPTIONS = {"cloud", "service", "name", "resource_name", "skip", "region", "zone", "variant", "parent", "terraform_type", "role", "cidr"}
"""Options that placement and naming use before any generator runs."""
_PROP_LOOKUP = {alias: canonical for canonical, aliases in PROP_ALIASES.items() for alias in aliases}
_PREFIXES = ("drawform.", "drawform:", "drawform_", "terraform.", "terraform:")


def normalise_data(data: dict[str, str]) -> tuple[dict[str, str], dict[str, str], list[str]]:
    """Split shape data into known options, `tf.` passthrough attributes and unknown keys."""
    props: dict[str, str] = {}
    passthrough: dict[str, str] = {}
    unknown: list[str] = []
    for raw_key, raw_value in data.items():
        value = "" if raw_value is None else str(raw_value).strip()
        key = raw_key.strip()
        lowered = key.lower()
        if lowered.startswith("tf.") or lowered.startswith("tf:"):
            attr = key[3:].strip()
            if attr:
                passthrough[attr] = value
            continue
        for prefix in _PREFIXES:
            if lowered.startswith(prefix):
                lowered = lowered[len(prefix):]
                break
        canonical_key = re.sub(r"[\s\-]+", "_", lowered)
        canonical = _PROP_LOOKUP.get(canonical_key)
        if canonical:
            props[canonical] = value
        else:
            unknown.append(key)
    return props, passthrough, unknown


_QUANTITY = re.compile(r"^(\d+(?:\.\d+)?)\s*(m|mb|mi|mib|g|gb|gi|gib|t|tb|ti|tib)?$", re.IGNORECASE)
_IN_MB = {"m": 1, "g": 1024, "t": 1024 * 1024}
_YES, _NO = {"1", "true", "yes", "y", "on"}, {"0", "false", "no", "n", "off"}
_DOMAIN = re.compile(r"^(?=.{4,253}$)(?:[a-z0-9_](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]*[a-z0-9]$")


def _megabytes(value: str, bare: Callable[[float], str]) -> int:
    """A quantity in MB, or 0. `bare` names the unit of a number without one."""
    m = _QUANTITY.fullmatch(value)
    return round(float(m.group(1)) * _IN_MB[(m.group(2) or bare(float(m.group(1))))[0].lower()]) if m else 0


def check_value(key: str, value: str) -> Optional[str]:
    """One option in its standard form, or None when the value makes no sense."""
    if key in ("fifo", "multi_az", "public", "skip"):
        low = value.lower()
        return "true" if low in _YES else "false" if low in _NO else None
    if key in ("port", "min", "max", "count"):
        low, high = (1, 65535) if key == "port" else (0, 1000)
        return str(int(value)) if re.fullmatch(r"\d{1,6}", value) and low <= int(value) <= high else None
    if key == "memory":
        # A bare 512 is MB, and a bare 2 can only be GB.
        mb = _megabytes(value, lambda n: "m" if n >= 64 else "g")
        return str(mb) if mb else None
    if key == "storage_gb":
        mb = _megabytes(value, lambda n: "g")
        return str(max(1, -(-mb // 1024))) if mb else None
    if key == "cpu":
        m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*(?:v?cpus?)?", value, re.IGNORECASE)
        cpu = float(m.group(1)) if m else 0
        return f"{cpu / 1024 if cpu >= 64 else cpu:g}" if cpu else None
    if key == "domain":
        domain = re.sub(r"^[a-z]+://", "", value.lower()).strip("/. ")
        return domain if _DOMAIN.fullmatch(domain) else None
    if key == "health_path":
        return "/" + value.lstrip("/") if not re.search(r"\s", value) else None
    if key == "version":
        return value.lstrip("vV") if re.fullmatch(r"[vV]?\d+(\.\d+)*", value) else None
    if key in ("image", "size", "engine_version", "hash_key"):
        return value if re.fullmatch(r"[\w.:/@+-]+", value) else None
    return value


def resolve_service(value: str) -> Optional[Phrase]:
    """Resolve a `service` shape data value, given as a kind id or any phrase."""
    v = value.strip().lower()
    if v in KINDS:
        return Phrase(v, None, None, v, tuple(tokens(v)))
    short = {k.split(".", 1)[1]: k for k in KINDS}
    if v.replace("-", "_").replace(" ", "_") in short:
        kind = short[v.replace("-", "_").replace(" ", "_")]
        return Phrase(kind, None, None, v, tuple(tokens(v)))
    words = tokens(v)
    for phrase in PHRASES:
        if tuple(words) == phrase.words:
            return phrase
    return None


def normalise_cloud(value: Optional[str]) -> Optional[str]:
    if not value:
        return None
    v = value.strip().lower()
    table = {
        "aws": "aws", "amazon": "aws", "amazon web services": "aws",
        "gcp": "gcp", "google": "gcp", "google cloud": "gcp", "google cloud platform": "gcp",
        "azure": "azure", "microsoft azure": "azure", "microsoft": "azure",
    }
    return table.get(v)
