resource "aws_vpc" "virtual_private_cloud_vpc" {
  cidr_block           = "10.0.0.0/16"
  enable_dns_support   = true
  enable_dns_hostnames = true
  tags = {
    Name = "${var.name_prefix}-virtual-private-cloud-vpc"
  }
}

resource "aws_subnet" "public_subnet" {
  vpc_id                  = aws_vpc.virtual_private_cloud_vpc.id
  cidr_block              = "10.0.0.0/24"
  availability_zone       = data.aws_availability_zones.available.names[0]
  map_public_ip_on_launch = false
  tags = {
    Name = "${var.name_prefix}-public-subnet"
    Tier = "public"
  }
}

data "aws_availability_zones" "available" {
  state = "available"
}

resource "aws_internet_gateway" "virtual_private_cloud_vpc" {
  vpc_id = aws_vpc.virtual_private_cloud_vpc.id
  tags = {
    Name = "${var.name_prefix}-virtual-private-cloud-vpc-igw"
  }
}

resource "aws_route_table" "virtual_private_cloud_vpc_public" {
  vpc_id = aws_vpc.virtual_private_cloud_vpc.id

  route {
    cidr_block = "0.0.0.0/0"
    gateway_id = aws_internet_gateway.virtual_private_cloud_vpc.id
  }

  tags = {
    Name = "${var.name_prefix}-virtual-private-cloud-vpc-public"
  }
}

resource "aws_route_table_association" "public_subnet" {
  subnet_id      = aws_subnet.public_subnet.id
  route_table_id = aws_route_table.virtual_private_cloud_vpc_public.id
}

resource "aws_subnet" "private_subnet" {
  vpc_id            = aws_vpc.virtual_private_cloud_vpc.id
  cidr_block        = "10.0.1.0/24"
  availability_zone = data.aws_availability_zones.available.names[0]
  tags = {
    Name = "${var.name_prefix}-private-subnet"
    Tier = "private"
  }
}

resource "aws_subnet" "amazon_rds_private_secondary" {
  vpc_id            = aws_vpc.virtual_private_cloud_vpc.id
  cidr_block        = "10.0.2.0/24"
  availability_zone = data.aws_availability_zones.available.names[1]
  tags = {
    Name = "${var.name_prefix}-amazon-rds-private-secondary"
    Tier = "private"
  }
}

resource "aws_security_group" "amazon_rds" {
  name        = "${var.name_prefix}-amazon-rds"
  description = "Traffic rules for Amazon RDS"
  vpc_id      = aws_vpc.virtual_private_cloud_vpc.id
  tags = {
    Name = "${var.name_prefix}-amazon-rds"
  }
}

resource "aws_vpc_security_group_egress_rule" "amazon_rds_all" {
  security_group_id = aws_security_group.amazon_rds.id
  description       = "All outbound traffic"
  ip_protocol       = "-1"
  cidr_ipv4         = "0.0.0.0/0"
}

resource "aws_security_group" "amazon_ec2" {
  name        = "${var.name_prefix}-amazon-ec2"
  description = "Traffic rules for Amazon EC2"
  vpc_id      = aws_vpc.virtual_private_cloud_vpc.id
  tags = {
    Name = "${var.name_prefix}-amazon-ec2"
  }
}

resource "aws_vpc_security_group_egress_rule" "amazon_ec2_all" {
  security_group_id = aws_security_group.amazon_ec2.id
  description       = "All outbound traffic"
  ip_protocol       = "-1"
  cidr_ipv4         = "0.0.0.0/0"
}

resource "aws_subnet" "application_load_balancer_public_secondary" {
  vpc_id                  = aws_vpc.virtual_private_cloud_vpc.id
  cidr_block              = "10.0.3.0/24"
  availability_zone       = data.aws_availability_zones.available.names[1]
  map_public_ip_on_launch = false
  tags = {
    Name = "${var.name_prefix}-application-load-balancer-public-seconda"
    Tier = "public"
  }
}

resource "aws_route_table_association" "application_load_balancer_public_secondary" {
  subnet_id      = aws_subnet.application_load_balancer_public_secondary.id
  route_table_id = aws_route_table.virtual_private_cloud_vpc_public.id
}

resource "aws_security_group" "application_load_balancer" {
  name        = "${var.name_prefix}-application-load-balancer"
  description = "Traffic rules for Application Load Balancer"
  vpc_id      = aws_vpc.virtual_private_cloud_vpc.id
  tags = {
    Name = "${var.name_prefix}-application-load-balancer"
  }
}

resource "aws_vpc_security_group_egress_rule" "application_load_balancer_all" {
  security_group_id = aws_security_group.application_load_balancer.id
  description       = "All outbound traffic"
  ip_protocol       = "-1"
  cidr_ipv4         = "0.0.0.0/0"
}

resource "aws_vpc_security_group_ingress_rule" "amazon_ec2_from_application_load_balancer_80" {
  security_group_id            = aws_security_group.amazon_ec2.id
  description                  = "Application Load Balancer to Amazon EC2"
  ip_protocol                  = "tcp"
  from_port                    = 80
  to_port                      = 80
  referenced_security_group_id = aws_security_group.application_load_balancer.id
}

resource "aws_vpc_security_group_ingress_rule" "amazon_rds_from_amazon_ec2_5432" {
  security_group_id            = aws_security_group.amazon_rds.id
  description                  = "Amazon EC2 to Amazon RDS"
  ip_protocol                  = "tcp"
  from_port                    = 5432
  to_port                      = 5432
  referenced_security_group_id = aws_security_group.amazon_ec2.id
}

resource "aws_vpc_security_group_ingress_rule" "application_load_balancer_from_internet_80" {
  security_group_id = aws_security_group.application_load_balancer.id
  description       = "Public traffic"
  ip_protocol       = "tcp"
  from_port         = 80
  to_port           = 80
  cidr_ipv4         = "0.0.0.0/0"
}
