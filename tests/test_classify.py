import unittest

from drawform.classify import classify
from drawform.model import Shape


def shape(cls="", text="", library="", data=None):
    return Shape(id="s", page_id="p", shape_class=cls, library=library, text=text, data=data or {})


class IconClassTests(unittest.TestCase):
    """Class names taken from Lucid's Standard Import docs, VSDX exports and CSV exports."""

    CASES = [
        # Standard Import, AWS 2024
        ("ArchAmazonEC2AWS2024", "compute.vm", "aws"),
        ("ArchAWSLambdaAWS2024", "compute.function", "aws"),
        ("ArchAmazonSimpleStorageServiceAWS2024", "storage.object", "aws"),
        ("ArchAmazonRDSAWS2024", "database.sql", "aws"),
        ("ArchAmazonDynamoDBAWS2024", "database.nosql", "aws"),
        ("ArchAmazonSimpleQueueServiceAWS2024", "messaging.queue", "aws"),
        ("ArchAmazonSimpleNotificationServiceAWS2024", "messaging.topic", "aws"),
        ("ArchAmazonAPIGatewayAWS2024", "edge.api_gateway", "aws"),
        ("ArchAmazonCloudFrontAWS2024", "edge.cdn", "aws"),
        ("ArchAmazonRoute53AWS2024", "edge.dns", "aws"),
        ("ResAmazonVPCNATGatewayAWS2024", "network.nat_gateway", "aws"),
        ("ResAmazonVPCInternetGatewayAWS2024", "network.internet_gateway", "aws"),
        ("VirtualPrivateCloudVPCAWS2024", "network.vpc", "aws"),
        ("PrivateSubnetAWS2024", "network.subnet", "aws"),
        ("AvailabilityZoneAWS2024", "scope.zone", "aws"),
        ("RegionAWS2024", "scope.region", "aws"),
        ("AWSCloudAWS2024", "scope.cloud", "aws"),
        ("AWSAccountAWS2024", "scope.account", "aws"),
        ("SecurityGroupAWS2024", "network.security_group", "aws"),
        ("AutoScalingGroupAWS2024", "compute.autoscaling", "aws"),
        # Older internal names seen in VSDX exports
        ("AmazonSimpleStorageServiceS3AWS19", "storage.object", "aws"),
        ("AWSFargateAWS19", "compute.container_service", "aws"),
        ("AWSGeneral_UserAWS19", "actor.user", "aws"),
        ("AmazonEC2AutoScalingAWS2021", "compute.autoscaling", "aws"),
        ("ElasticLoadBalancingELLoadBalancer2017", "edge.load_balancer", "aws"),
        # Azure 2021 and 2024
        ("VirtualMachineAzure2021", "compute.vm", "azure"),
        ("FunctionAppsAzure2021", "compute.function", "azure"),
        ("StorageAccountsAzure2021", "storage.object", "azure"),
        ("AzureSQLAzure2021", "database.sql", "azure"),
        ("SQLDatabaseAzure2021", "database.sql", "azure"),
        ("AzureDatabasePostgreSQLServerAzure2021", "database.sql", "azure"),
        ("AzureCosmosDBAzure2021", "database.nosql", "azure"),
        ("ServiceBusAzure2021", "messaging.queue", "azure"),
        ("AzureServiceBusAzure2024", "messaging.queue", "azure"),
        ("VirtualNetworksAzure2021", "network.vpc", "azure"),
        ("LoadBalancersAzure2021", "edge.load_balancer", "azure"),
        ("ApplicationGatewaysAzure2024", "edge.load_balancer", "azure"),
        ("ResourceGroupContainerAzure2024", "scope.resource_group", "azure"),
        ("VirtualNetworkContainerAzure2024", "network.vpc", "azure"),
        ("SubnetContainerAzure2024", "network.subnet", "azure"),
        ("SubnetWithNsgContainerAzure2024", "network.subnet", "azure"),
        ("SubnetWithNetworkSecurityGroupAzure2021", "network.subnet", "azure"),
        ("NetworkSecurityGroupContainerAzure2024", "network.security_group", "azure"),
        # GCP 2021
        ("GCP2021ComputeEngineIcon", "compute.vm", "gcp"),
        ("GCP2021CloudFunctionsIcon", "compute.function", "gcp"),
        ("GCP2021CloudRunIcon", "compute.container_service", "gcp"),
        ("GCP2021CloudStorageIcon", "storage.object", "gcp"),
        ("GCP2021CloudSQLIcon", "database.sql", "gcp"),
        ("GCP2021PubsubIcon", "messaging.topic", "gcp"),
        ("GCP2021VirtualPrivateCloudIcon", "network.vpc", "gcp"),
        ("GCP2021CloudLoadBalancingIcon", "edge.load_balancer", "gcp"),
        ("GCP2021CloudNATIcon", "network.nat_gateway", "gcp"),
        ("GCP2021GoogleKubernetesEngineIcon", "compute.kubernetes", "gcp"),
        ("GCP2021FirestoreIcon", "database.nosql", "gcp"),
        ("GCP2021ContainerRegion", "scope.region", "gcp"),
        ("GCP2021ContainerSubNetwork", "network.subnet", "gcp"),
        ("GCP2021ContainerInstanceGroup", "compute.autoscaling", "gcp"),
    ]

    def test_icon_classes(self):
        for cls, kind, cloud in self.CASES:
            with self.subTest(cls=cls):
                r = classify(shape(cls))
                self.assertEqual(r.kind, kind)
                self.assertEqual(r.cloud, cloud)
                self.assertGreaterEqual(r.confidence, 0.9)

    def test_variants(self):
        self.assertEqual(classify(shape("ResElasticLoadBalancingNetworkLoadBalancerAWS2024")).variant, "network")
        self.assertEqual(classify(shape("ResElasticLoadBalancingApplicationLoadBalancerAWS2024")).variant, "application")
        self.assertEqual(classify(shape("ArchAmazonAuroraAWS2024")).variant, "aurora")
        self.assertEqual(classify(shape("ApplicationGatewaysAzure2024")).variant, "application_gateway")
        self.assertEqual(classify(shape("SubnetWithNsgContainerAzure2024")).variant, "with_nsg")

    def test_public_and_private_subnet_icons(self):
        self.assertEqual(classify(shape("PublicSubnetAWS2024")).props["public"], "true")
        self.assertEqual(classify(shape("PrivateSubnetAWS2024")).props["public"], "false")

    def test_csv_display_names_with_library(self):
        cases = [
            ("Amazon EC2", "AWS Architecture 2021", "compute.vm", "aws"),
            ("Amazon Simple Storage Service (S3)", "AWS Architecture 2019", "storage.object", "aws"),
            ("AWS Lambda", "AWS Architecture 2019", "compute.function", "aws"),
            ("Amazon Elastic Kubernetes Service", "AWS Architecture 2021", "compute.kubernetes", "aws"),
            ("Region", "AWS Architecture 2021", "scope.region", "aws"),
            ("AWS General Users", "AWS Architecture 2019", "actor.user", "aws"),
            ("Virtual machine", "Azure 2015", "compute.vm", "azure"),
        ]
        for name, lib, kind, cloud in cases:
            with self.subTest(name=name):
                r = classify(shape(name, library=lib))
                self.assertEqual((r.kind, r.cloud), (kind, cloud))

    def test_decorative_groups_are_ignored(self):
        for name in ("Server Contents", "Corporate Data Center", "GenericGroupAWS2024", "CorporateDataCenterContainer2017"):
            with self.subTest(name=name):
                self.assertIsNone(classify(shape(name, library="AWS Architecture 2021")).kind)


class LabelTests(unittest.TestCase):
    def test_cloud_specific_label(self):
        r = classify(shape("DefaultSquareBlock", "Amazon S3"))
        self.assertEqual((r.kind, r.cloud), ("storage.object", "aws"))
        self.assertGreaterEqual(r.confidence, 0.75)

    def test_generic_label_has_no_cloud(self):
        r = classify(shape("RectangleBlock", "Load balancer"))
        self.assertEqual((r.kind, r.cloud), ("edge.load_balancer", None))

    def test_partial_label_scores_lower(self):
        exact = classify(shape("", "PostgreSQL")).confidence
        partial = classify(shape("", "Billing reconciliation service using PostgreSQL")).confidence
        self.assertLess(partial, exact)

    def test_label_hints(self):
        r = classify(shape("ArchAmazonEC2AWS2024", "Web server\nt3.large\n10.0.1.0/24 :8080"))
        self.assertEqual(r.props["size"], "t3.large")
        self.assertEqual(r.props["cidr"], "10.0.1.0/24")
        self.assertEqual(r.props["port"], "8080")

    def test_region_code_sets_cloud(self):
        r = classify(shape("", "Database (eu-west-2)"))
        self.assertEqual(r.cloud, "aws")
        r = classify(shape("", "Database europe-west2"))
        self.assertEqual(r.cloud, "gcp")

    def test_unsupported_services_are_flagged(self):
        for text in ("Amazon EventBridge", "Kinesis Data Streams", "BigQuery", "Azure Event Hubs", "Storage queue"):
            with self.subTest(text=text):
                r = classify(shape("", text))
                self.assertIsNotNone(r.unsupported)
                self.assertIsNone(r.kind)

    def test_sql_server_is_a_database_not_a_vm(self):
        r = classify(shape("", "SQL Server"))
        self.assertEqual(r.kind, "database.sql")
        self.assertEqual(r.props.get("engine"), "sqlserver")


class ShapeDataTests(unittest.TestCase):
    def test_explicit_service_wins(self):
        r = classify(shape("ArchAmazonEC2AWS2024", "x", data={"service": "queue", "cloud": "gcp"}))
        self.assertEqual((r.kind, r.cloud, r.confidence), ("messaging.queue", "gcp", 1.0))

    def test_service_accepts_phrases_and_kind_ids(self):
        self.assertEqual(classify(shape(data={"Service": "Cloud Run"})).kind, "compute.container_service")
        self.assertEqual(classify(shape(data={"drawform.service": "database.nosql"})).kind, "database.nosql")

    def test_skip(self):
        self.assertTrue(classify(shape("ArchAmazonEC2AWS2024", data={"skip": "yes"})).skip)

    def test_terraform_type_passthrough(self):
        r = classify(shape(data={"terraform_type": "aws_sfn_state_machine", "tf.name": "x"}))
        self.assertEqual((r.kind, r.cloud, r.terraform_type), ("passthrough", "aws", "aws_sfn_state_machine"))
        self.assertEqual(r.passthrough, {"name": "x"})

    def test_bad_values_are_reported(self):
        r = classify(shape(data={"service": "flux capacitor", "cloud": "ibm"}))
        self.assertEqual(len(r.errors), 2)

    def test_key_aliases(self):
        r = classify(shape("ArchAmazonEC2AWS2024", data={"Instance Type": "m7g.large", "AZ": "us-east-1b"}))
        self.assertEqual(r.props["size"], "m7g.large")
        self.assertEqual(r.props["zone"], "us-east-1b")


if __name__ == "__main__":
    unittest.main()
