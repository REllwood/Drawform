# drawform

Draw your architecture in Lucidchart and get Terraform for AWS, Google Cloud or Azure.

drawform reads a Lucid diagram, works out which cloud service each icon, box and connector stands for, and writes a Terraform module per cloud. It also writes a report that gives each decision a confidence score and the evidence behind it, and lists the shapes it could not map so you can confirm them with shape data.

```bash
pip install -e .
drawform convert my-diagram.csv -o infra/
cd infra && terraform init && terraform plan
```

## Contents

- [How it works](#how-it-works)
- [Getting a diagram out of Lucid](#getting-a-diagram-out-of-lucid)
- [Command line](#command-line)
- [Python API](#python-api)
- [What gets generated](#what-gets-generated)
- [Connectors](#connectors)
- [Shape data overrides](#shape-data-overrides)
- [The report and strict mode](#the-report-and-strict-mode)
- [Accuracy and limits](#accuracy-and-limits)
- [Development](#development)

## How it works

1. **Parse.** The Lucid export (API JSON, CSV of shape data, or Standard Import) becomes a neutral list of shapes, connectors and groups.
2. **Classify.** Each shape is matched to a service. Shape data you set in Lucid wins, then the icon itself (Lucid's shape class and library, such as `ArchAmazonEC2AWS2024` or "Amazon EC2" from "AWS Architecture 2021"), then the label text. Labels that only partly name a service score lower.
3. **Place.** Containers (VPCs, subnets, availability zones, regions, resource groups, security groups, auto scaling groups) decide where resources live. Boxes may overlap, so an instance can sit in a subnet and an auto scaling group at the same time.
4. **Pick the cloud.** A shape's cloud comes from its own icon or shape data, then the boxes around it, then page or document shape data, then `--cloud`, then the rest of the diagram if it uses one cloud only. A diagram with several clouds produces one module per cloud.
5. **Wire.** Each connector is read through a fixed table of pairs (load balancer to instances, queue to function, function to table and so on). Connectors become target groups, triggers, security group rules, IAM grants and environment variables. Pairs outside the table go into the report as unwired.
6. **Generate.** A generator per cloud writes formatted HCL with safe defaults, plus `drawform-report.json`.

## Getting a diagram out of Lucid

| Source | How | Containment |
|---|---|---|
| **CSV of shape data** (recommended) | Lucidchart: File, Export, CSV of Shape Data | Yes, from the "Contained By" column |
| **Lucid REST API** | `drawform fetch <document id or URL>` or `--lucid-document`, with `LUCID_API_KEY` set | Only from containers that report their contents |
| **In-app JSON export** | File, Export, JSON | From containers that list their contents (Lucid's AWS group shapes do) |
| **Standard Import** (`.lucid` or `document.json`) | Files you build for Lucid's import API | Yes, from bounding boxes |

The Lucid API and JSON export carry no positions, so drawform cannot tell that an instance is drawn inside a subnet unless the container lists its contents. When that information is missing, drawform says so in the report. Use the CSV export, or add `parent=<container label>` shape data to each resource.

For the API, create an API key with the `DocumentReadonly` grant (or an OAuth token with `lucidchart.document.content:readonly`) and export it:

```bash
export LUCID_API_KEY=...
drawform convert --lucid-document https://lucid.app/lucidchart/<document-id>/edit -o infra/
```

The key is only sent in the `Authorization` header to `api.lucid.co` and is never written to disk or logs.

## Command line

```bash
drawform convert diagram.csv -o infra/                 # generate Terraform
drawform convert diagram.json --cloud gcp              # default cloud for generic shapes
drawform convert diagram.csv --region aws=eu-west-2    # override the region
drawform convert diagram.csv --strict                  # fail on anything uncertain
drawform analyse diagram.csv                           # show how the diagram is read, write nothing
drawform analyse diagram.csv --json                    # the full report
drawform fetch <document id or URL> -o diagram.json    # save the API response
```

Other options: `--min-confidence` (default 0.6), `--name-prefix`, `--format` to force an input format, and `--provider-version aws="~> 6.0"` to change a provider constraint.

## Python API

```python
import drawform
from drawform import Options

result = drawform.convert("diagram.csv", Options(default_cloud="aws", strict=False))
result.write("infra/")                # one folder per cloud when there are several
print(result.report.summary())

# Already have the API response as a dict?
result = drawform.convert(lucid_json_dict)

# Only classify, no Terraform
architecture, report = drawform.analyse("diagram.csv")
for shape in report.shapes:
    print(shape.label, shape.status, shape.kind, shape.cloud, shape.confidence, shape.evidence)

# Files in memory instead of on disk
files = result.files()                # {"network.tf": "...", "drawform-report.json": "...", ...}
```

## What gets generated

Each cloud gets `versions.tf`, `providers.tf`, `variables.tf` and one file per area (`network.tf`, `compute.tf`, `data.tf`, `messaging.tf`, `edge.tf`, `security.tf`, `iam.tf`, `outputs.tf`). Output matches `terraform fmt` exactly and is identical for identical input.

Provider constraints: `hashicorp/aws ~> 6.0`, `hashicorp/google ~> 8.0`, `hashicorp/azurerm ~> 5.0`.

| Diagram shape | AWS | Google Cloud | Azure |
|---|---|---|---|
| VPC / virtual network | VPC, subnets, internet gateway, route tables | VPC network, subnetworks | Virtual network, subnets |
| Subnet | Public or private subnet in an availability zone | Subnetwork | Subnet, with delegation when a service needs it |
| Security group box | Security group shared by everything inside | Network tag and firewall rules | Network security group |
| NAT gateway | Elastic IP, NAT gateway, private route tables | Cloud Router and Cloud NAT | NAT gateway and public IP |
| Virtual machine | EC2 instance with IMDSv2, encrypted gp3, SSM role | Compute Engine with Shielded VM and OS Login | Linux VM with SSH key, Trusted Launch, managed identity |
| Auto scaling group | Launch template and Auto Scaling group | Instance template, regional MIG, autoscaler | VM scale set and autoscale setting |
| Kubernetes | EKS cluster and managed node group | GKE Autopilot (Standard when size or count is set) | AKS with Azure CNI overlay |
| Containers | ECS Fargate service, task definition, logs | Cloud Run service | Container App and environment |
| Function | Lambda with a starter handler | Cloud Functions (2nd gen) with a starter handler | Function App on Flex Consumption |
| Object storage | S3 bucket, versioned, encrypted, public access blocked | Cloud Storage bucket, uniform access, public access prevented | Storage account and private container, no shared keys |
| SQL database | RDS (or Aurora), password kept in Secrets Manager | Cloud SQL with IAM database users | PostgreSQL or MySQL flexible server, or Azure SQL, Entra ID auth where possible |
| NoSQL | DynamoDB, on demand, point-in-time recovery | Firestore | Cosmos DB, serverless, local auth off |
| Cache | ElastiCache for Redis, encrypted | Memorystore for Redis | Azure Managed Redis |
| Queue | SQS | Pub/Sub topic and pull subscription (or Cloud Tasks) | Service Bus queue |
| Topic | SNS | Pub/Sub topic | Service Bus topic |
| Load balancer | ALB or NLB, target groups, listeners | Global external Application Load Balancer | Standard Load Balancer or Application Gateway v2 |
| API gateway | HTTP API with routes and integrations | API Gateway with an OpenAPI spec | API Management (Consumption) |
| CDN | CloudFront with origin access control | Cloud CDN on the load balancer | Front Door Standard |
| DNS | Route 53 zone and records | Cloud DNS zone and records | DNS zone and records |
| Secrets | Secrets Manager secret (no value) | Secret Manager secret (no value) | Key Vault with RBAC |
| Encryption key | KMS key with rotation | Cloud KMS key ring and key | Key Vault key |
| Container registry | ECR repository | Artifact Registry repository | Container Registry |

Services that look similar but are different (App Runner, EventBridge, Kinesis, BigQuery, Event Hubs, App Service and more) are reported as unsupported instead of being turned into the nearest match.

## Connectors

The arrowhead sets the direction. A connector without an arrowhead is accepted when only one reading makes sense, and reported as ambiguous otherwise.

| From | To | Result |
|---|---|---|
| Users, internet, client | Load balancer, CDN, API, VM | Public entry point, firewall or security group opened |
| DNS | Load balancer, CDN, VM | DNS record |
| CDN | Bucket, load balancer, app | CDN origin |
| Load balancer | VM, auto scaling group, containers, function, bucket | Backend, target group and the network rules it needs |
| API gateway | Function, containers, load balancer | Route and integration |
| Compute | SQL database, cache | Network access on the database port, connection details as environment variables |
| Compute | Bucket, table, queue, topic, secret, key | Least-privilege IAM or role assignment, names as environment variables |
| Compute | Container registry | Image pull permission |
| Queue, topic, bucket | Function | Trigger |
| Topic | Queue | Subscription |
| Bucket, database, queue, topic, secret | Encryption key | Encrypted with that key |

Connector labels add detail: a port (`:8080`), a path (`/api/*`) for path routing, `https`, and access words such as `reads` or `writes` that narrow IAM grants to read-only or write-only.

## Shape data overrides

In Lucid, select a shape, open Shape Data and add any of these keys. They beat anything inferred. Keys are case-insensitive and may be prefixed with `drawform.`.

| Key | Meaning | Example |
|---|---|---|
| `service` | What the shape is | `queue`, `database.sql`, `Cloud Run` |
| `cloud` | Which cloud | `aws`, `gcp`, `azure` |
| `name` | Terraform resource name | `orders_db` |
| `skip` | Ignore the shape | `true` |
| `parent` | Container, by label or shape id | `App subnet A` |
| `region`, `zone` | Placement | `eu-west-2`, `eu-west-2a` |
| `cidr` | Address range for a VPC or subnet | `10.0.1.0/24` |
| `public` | Public subnet or internet-facing load balancer | `true` |
| `size` | Instance type, machine type, VM size or SKU | `t3.small`, `e2-medium`, `Standard_B2s` |
| `engine`, `engine_version` | Database engine | `postgres`, `mysql`, `sqlserver` |
| `image` | Container image or AMI | `nginx:1.27`, `ami-0123...` |
| `runtime`, `handler` | Function runtime | `python`, `nodejs` |
| `port` | Application port | `8080` |
| `min`, `max`, `count` | Scaling | `2`, `6`, `3` |
| `multi_az` | High availability | `true` |
| `domain` | DNS zone name | `example.com` |
| `fifo` | FIFO queue or topic | `true` |
| `tf.<attribute>` | Set or override any attribute on the main resource | `tf.delay_seconds = 5` |
| `terraform_type` | Emit any resource type, with `tf.*` attributes | `aws_sfn_state_machine` |

`tf.` values are read as numbers, booleans, lists and maps where they look like them, and as quoted strings otherwise. Dotted keys create nested blocks (`tf.logging_configuration.level`). A value starting with `json:` becomes `jsonencode(...)`, for attributes that take a JSON document. A value starting with `expr:` (for example `expr:aws_iam_role.x.arn`) is written as a raw Terraform expression only when you pass `--allow-expressions` or `Options(allow_expressions=True)`. Without that switch it stays a plain string and the report says so, so a diagram cannot inject Terraform code by default.

Region and version values are checked, and values that are not a real region code or version number are reported and ignored. Page and document shape data accept `cloud` too, which sets the default for everything on that page.

## The report and strict mode

`drawform-report.json` lists every shape and connector with its status, confidence, evidence and the Terraform addresses it produced. Shape statuses are `resource`, `scope`, `actor`, `passthrough`, `ignored`, `skipped`, `below-threshold` and `unresolved`. Findings carry a level (`info`, `warning`, `error`) and a code, for example:

- `low-confidence`: a shape that might be a service, skipped until you confirm it with `service=...`
- `unknown-cloud`: a generic shape in a diagram with several clouds
- `unsupported-service`: a recognised service that drawform does not generate
- `ambiguous-direction`: a connector without an arrowhead that could mean two things
- `placement-unknown`: the API export has no containment information
- `unreachable`: for example a function that talks to a private database but is not drawn inside the network

`drawform convert` writes the files it could generate and exits with status 1 when the report contains errors, for example a shape whose cloud is unknown. `drawform analyse` does the same without writing anything.

`--strict` raises the confidence bar to 0.75 and fails the run, writing nothing, when anything in the output might not match the diagram: any error, a low-confidence match, an unsupported service or connector, an ambiguous arrow, a cross-cloud connector, an unreachable connection, unknown placement, several regions for one cloud, or a blocked `expr:` value. The full list is `drawform.STRICT_CODES`. Warnings that are advice about the infrastructure, such as a password kept in state or a bucket made public for a CDN, do not fail a strict run. Use `--strict` in CI.

## Accuracy and limits

What has been checked:

- A diagram built in Lucidchart's free plan with Lucid's own AWS shapes, exported as JSON and as CSV, gives identical Terraform from both files, with every shape and connector read. It confirmed that the JSON export uses the same class names as Lucid's Standard Import format (for example `ArchAmazonEC2AWS2024`) and that Lucid's AWS VPC and subnet shapes list their contents. The two files are in `tests/fixtures/lucid-export`.

- Nine diagrams pass `terraform validate` against hashicorp/aws 6.75.0, hashicorp/google 8.12.0 and hashicorp/azurerm 5.16.0, plus `terraform fmt -check`: the three in `examples/`, a coverage diagram per cloud that uses every supported service and connector, and a diagram per cloud with no network drawn at all. Their exact output is pinned in `tests/golden`.
- The icon matcher is tested against the class names in Lucid's Standard Import documentation (AWS 2024, Azure 2021 and 2024, GCP 2021), internal names seen in Lucid's Visio exports (AWS 2017, 2019, 2021) and the names in real CSV exports.

What has not been checked:

- No resources have been created with `terraform apply`. Validation proves the configuration matches the provider schemas, not that a cloud API accepts every value.
- Only one real export has been tested, and it uses AWS shapes. Azure and Google Cloud class names come from Lucid's documentation and its Visio exports, not from a real JSON export. Run one of your own documents through `drawform analyse` and check the report.

Known limits:

- Load balancers are generated with HTTP listeners. HTTPS needs a certificate (AWS asks for an ACM ARN when a connector or label says `https`).
- Generated functions contain a starter handler (AWS and Google Cloud) or no code (Azure). Replace it with your own.
- Placeholder container images are used until you set `image`.
- Cross-cloud connectors are reported and not wired.
- Databases with an engine a cloud does not offer (for example MariaDB on Azure) are reported and not generated.
- Customer-managed keys are not generated for Azure.
- Google Cloud load balancers are always global and external.

Values you must provide before `terraform apply`: `project_id` (Google Cloud), `ssh_public_key` and the `db_admin_*` variables (Azure, when there are VMs or databases), domain variables for DNS zones without a domain, and `apim_publisher_email` for API Management. Databases default to deletion protection on.

## Development

Python 3.10 or later, no runtime dependencies.

```bash
python -m unittest discover -s tests
```

Golden files in `tests/golden` pin the exact output. After an intended change, review the diff and refresh them:

```bash
UPDATE_GOLDEN=1 python -m unittest tests.test_generators
```

Optional checks with a real Terraform binary:

```bash
DRAWFORM_TERRAFORM=$(which terraform) python -m unittest tests.test_terraform
```

```bash
DRAWFORM_TERRAFORM=$(which terraform) DRAWFORM_VALIDATE=1 TF_PLUGIN_CACHE_DIR=~/.terraform.d/plugin-cache python -m unittest tests.test_terraform
```

The second command downloads the AWS, Google and AzureRM providers (about 1 GB) and runs `terraform validate` on every golden output.

CI runs the unit tests on Python 3.10 to 3.13, and `terraform fmt -check` and `terraform validate` on every golden output, for every pull request and every push to main.
