"""Every icon name Lucid publishes, and names built the same way, must be read correctly.

An icon that is not exactly a supported service has to be reported. Reading
"RDS Proxy" as a database would create the wrong infrastructure in silence.
"""

import unittest
from pathlib import Path

from drawform.classify import classify
from drawform.model import Shape

ICONS = Path(__file__).resolve().parent / "fixtures" / "lucid-icons.tsv"


def read(shape_class, library="", text=""):
    return classify(Shape(id="s", page_id="p", shape_class=shape_class, library=library, text=text))


def outcome(result):
    if result.unsupported:
        return "?"
    return result.kind or "-"


class PublishedIconTests(unittest.TestCase):
    def test_every_published_icon(self):
        rows = [ln.split("\t") for ln in ICONS.read_text().splitlines() if ln and not ln.startswith("#")]
        self.assertGreater(len(rows), 180)
        for name, cloud, expected in rows:
            with self.subTest(icon=name):
                result = read(name)
                self.assertEqual(outcome(result), expected)
                if expected not in ("-", "?", "actor.user"):
                    self.assertEqual(result.cloud, cloud)


class NearMissTests(unittest.TestCase):
    """Names that contain a supported service but are a different thing."""

    AWS = [
        "ResAmazonVPCPeeringConnection", "ResAmazonVPCEndpoints", "ResAmazonVPCRouter", "ResAmazonVPCFlowLogs", "ResAmazonVPCElasticNetworkInterface",
        "ResAmazonVPCCustomerGateway", "ResAmazonRDSProxyInstance", "ArchAmazonRDSonVMware", "ResAmazonEC2AMI", "ResAmazonEC2ElasticIPAddress",
        "ArchAmazonEC2ImageBuilder", "ResAmazonCloudFrontFunctions", "ResAmazonRoute53Resolver", "ArchAWSDatabaseMigrationService",
        "ArchAmazonSimpleStorageServiceGlacier", "ResAmazonDynamoDBStream", "ArchAWSStepFunctions", "ArchAmazonElasticKubernetesServiceAnywhere",
        "ResAmazonElastiCacheElastiCacheforMemcached", "ArchAWSTransitGateway", "ArchAmazonTimestream", "ArchAWSAppRunner",
    ]
    AZURE = [
        "VirtualNetworkGateways", "LocalNetworkGateways", "VirtualMachinesClassic", "SQLManagedInstance", "SQLElasticPools", "StorageQueue",
        "ContainerInstances", "DNSPrivateResolver", "EventGridTopics", "EventHubs", "AzureFirewallManager", "LogAnalyticsWorkspaces",
    ]
    GCP = ["CloudRunForAnthos", "CloudVPN", "CloudScheduler", "CloudRouter", "CloudArmor", "DatabaseMigrationService"]

    def test_near_misses_are_reported(self):
        names = [n + "AWS2024" for n in self.AWS] + [n + "Azure2024" for n in self.AZURE] + [f"GCP2021{n}Icon" for n in self.GCP]
        for name in names:
            with self.subTest(icon=name):
                self.assertEqual(outcome(read(name)), "?")

    def test_the_same_names_in_a_csv_export(self):
        for name, library in [("RDS Proxy", "AWS"), ("VPC peering connection", "AWS"), ("Virtual Network Gateways", "Azure 2021"),
                              ("AWS Step Functions", "AWS Architecture 2021"), ("Amazon Comprehend", "AWS"), ("Key Management Service", "Google Cloud Platform")]:
            with self.subTest(name=name):
                result = read(name, library)
                if name == "Key Management Service":
                    self.assertEqual((result.kind, result.cloud), ("security.kms", "gcp"))
                else:
                    self.assertEqual(outcome(result), "?")

    def test_resource_icons_of_a_supported_service_still_match(self):
        for name, kind in [("ResAmazonDynamoDBTable", "database.nosql"), ("ResAmazonSimpleQueueServiceQueue", "messaging.queue"),
                           ("ResAmazonSimpleNotificationServiceTopic", "messaging.topic"), ("ResAWSLambdaLambdaFunction", "compute.function"),
                           ("ResAmazonSimpleStorageServiceBucket", "storage.object"), ("ResAmazonEC2Instance", "compute.vm"), ("ResAmazonEC2T4gInstance", "compute.vm"),
                           ("ResAmazonRDSInstance", "database.sql"), ("ResAmazonAuroraMySQLInstance", "database.sql"), ("ResAmazonRoute53HostedZone", "edge.dns"),
                           ("ArchAmazonEC2AutoScaling", "compute.autoscaling"), ("ArchAmazonElasticContainerRegistry", "devops.container_registry"),
                           ("ArchAWSSecretsManager", "security.secret"), ("ArchAWSKeyManagementService", "security.kms"), ("ResUsers48Light", "actor.user")]:
            with self.subTest(icon=name):
                result = read(name + "AWS2024")
                self.assertEqual(outcome(result), kind)
                self.assertIn(result.cloud, ("aws", None))

    def test_engine_named_by_the_icon(self):
        self.assertEqual(read("ResAmazonAuroraMySQLInstanceAWS2024").props.get("engine"), "mysql")
        self.assertEqual(read("ResAmazonRDSOracleInstanceAWS2024").props.get("engine"), "oracle")

    def test_generic_pictograms_are_not_infrastructure(self):
        for name in ("ResServer48LightAWS2024", "ResTraditionalServer48LightAWS2024", "ResDatabase48LightAWS2024", "ResGear48LightAWS2024"):
            with self.subTest(icon=name):
                self.assertLess(read(name).confidence, 0.6)


class LabelTests(unittest.TestCase):
    def test_derived_services_named_in_a_plain_box(self):
        for text in ("VPC peering", "VPC endpoint", "RDS Proxy", "Database Migration Service", "Lambda@Edge", "S3 Glacier", "Event Grid topic", "App Services", "Azure Bastion", "Cloud VPN"):
            with self.subTest(text=text):
                self.assertEqual(outcome(read("RectangleBlock", text=text)), "?")

    def test_boxes_that_only_group_things(self):
        for text in ("On-premises data center", "ECS cluster", "Corporate data center"):
            with self.subTest(text=text):
                self.assertEqual(outcome(read("RectangleContainerBlock", text=text)), "-")

    def test_words_every_cloud_uses_do_not_pick_a_cloud(self):
        for text in ("Virtual machine", "NAT gateway", "Internet gateway", "Availability zone", "Load balancers", "Cloud storage", "SQL database", "DNS zone"):
            with self.subTest(text=text):
                self.assertIsNone(read("RectangleBlock", text=text).cloud)


if __name__ == "__main__":
    unittest.main()
