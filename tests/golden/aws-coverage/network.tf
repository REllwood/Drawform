resource "aws_vpc" "core" {
  cidr_block           = "10.0.0.0/16"
  enable_dns_support   = true
  enable_dns_hostnames = true
  tags = {
    Name = "${var.name_prefix}-core"
  }
}

resource "aws_subnet" "public_a" {
  vpc_id                  = aws_vpc.core.id
  cidr_block              = "10.0.0.0/24"
  availability_zone       = data.aws_availability_zones.available.names[0]
  map_public_ip_on_launch = false
  tags = {
    Name = "${var.name_prefix}-public-a"
    Tier = "public"
  }
}

data "aws_availability_zones" "available" {
  state = "available"
}

resource "aws_internet_gateway" "core" {
  vpc_id = aws_vpc.core.id
  tags = {
    Name = "${var.name_prefix}-core-igw"
  }
}

resource "aws_route_table" "core_public" {
  vpc_id = aws_vpc.core.id

  route {
    cidr_block = "0.0.0.0/0"
    gateway_id = aws_internet_gateway.core.id
  }

  tags = {
    Name = "${var.name_prefix}-core-public"
  }
}

resource "aws_route_table_association" "public_a" {
  subnet_id      = aws_subnet.public_a.id
  route_table_id = aws_route_table.core_public.id
}

resource "aws_subnet" "public_b" {
  vpc_id                  = aws_vpc.core.id
  cidr_block              = "10.0.1.0/24"
  availability_zone       = data.aws_availability_zones.available.names[1]
  map_public_ip_on_launch = false
  tags = {
    Name = "${var.name_prefix}-public-b"
    Tier = "public"
  }
}

resource "aws_route_table_association" "public_b" {
  subnet_id      = aws_subnet.public_b.id
  route_table_id = aws_route_table.core_public.id
}

resource "aws_subnet" "private_a" {
  vpc_id            = aws_vpc.core.id
  cidr_block        = "10.0.2.0/24"
  availability_zone = data.aws_availability_zones.available.names[0]
  tags = {
    Name = "${var.name_prefix}-private-a"
    Tier = "private"
  }
}

resource "aws_subnet" "private_b" {
  vpc_id            = aws_vpc.core.id
  cidr_block        = "10.0.3.0/24"
  availability_zone = data.aws_availability_zones.available.names[1]
  tags = {
    Name = "${var.name_prefix}-private-b"
    Tier = "private"
  }
}

resource "aws_eip" "nat" {
  domain = "vpc"
  tags = {
    Name = "${var.name_prefix}-nat"
  }
}

resource "aws_nat_gateway" "nat" {
  allocation_id = aws_eip.nat.id
  subnet_id     = aws_subnet.public_a.id
  tags = {
    Name = "${var.name_prefix}-nat"
  }
  depends_on = [aws_internet_gateway.core]
}

resource "aws_security_group" "ledger" {
  name        = "${var.name_prefix}-ledger"
  description = "Traffic rules for Ledger"
  vpc_id      = aws_vpc.core.id
  tags = {
    Name = "${var.name_prefix}-ledger"
  }
}

resource "aws_vpc_security_group_egress_rule" "ledger_all" {
  security_group_id = aws_security_group.ledger.id
  description       = "All outbound traffic"
  ip_protocol       = "-1"
  cidr_ipv4         = "0.0.0.0/0"
}

resource "aws_security_group" "bastion" {
  name        = "${var.name_prefix}-bastion"
  description = "Traffic rules for Bastion"
  vpc_id      = aws_vpc.core.id
  tags = {
    Name = "${var.name_prefix}-bastion"
  }
}

resource "aws_vpc_security_group_egress_rule" "bastion_all" {
  security_group_id = aws_security_group.bastion.id
  description       = "All outbound traffic"
  ip_protocol       = "-1"
  cidr_ipv4         = "0.0.0.0/0"
}

resource "aws_security_group" "checkout" {
  name        = "${var.name_prefix}-checkout"
  description = "Traffic rules for Checkout"
  vpc_id      = aws_vpc.core.id
  tags = {
    Name = "${var.name_prefix}-checkout"
  }
}

resource "aws_vpc_security_group_egress_rule" "checkout_all" {
  security_group_id = aws_security_group.checkout.id
  description       = "All outbound traffic"
  ip_protocol       = "-1"
  cidr_ipv4         = "0.0.0.0/0"
}

resource "aws_security_group" "internal_handler" {
  name        = "${var.name_prefix}-internal-handler"
  description = "Traffic rules for Internal handler"
  vpc_id      = aws_vpc.core.id
  tags = {
    Name = "${var.name_prefix}-internal-handler"
  }
}

resource "aws_vpc_security_group_egress_rule" "internal_handler_all" {
  security_group_id = aws_security_group.internal_handler.id
  description       = "All outbound traffic"
  ip_protocol       = "-1"
  cidr_ipv4         = "0.0.0.0/0"
}

resource "aws_security_group" "internal_nlb" {
  name        = "${var.name_prefix}-internal-nlb"
  description = "Traffic rules for Internal NLB"
  vpc_id      = aws_vpc.core.id
  tags = {
    Name = "${var.name_prefix}-internal-nlb"
  }
}

resource "aws_vpc_security_group_egress_rule" "internal_nlb_all" {
  security_group_id = aws_security_group.internal_nlb.id
  description       = "All outbound traffic"
  ip_protocol       = "-1"
  cidr_ipv4         = "0.0.0.0/0"
}

resource "aws_security_group" "public_alb" {
  name        = "${var.name_prefix}-public-alb"
  description = "Traffic rules for Public ALB"
  vpc_id      = aws_vpc.core.id
  tags = {
    Name = "${var.name_prefix}-public-alb"
  }
}

resource "aws_vpc_security_group_egress_rule" "public_alb_all" {
  security_group_id = aws_security_group.public_alb.id
  description       = "All outbound traffic"
  ip_protocol       = "-1"
  cidr_ipv4         = "0.0.0.0/0"
}

resource "aws_vpc_security_group_ingress_rule" "bastion_from_internet_22" {
  security_group_id = aws_security_group.bastion.id
  description       = "Users to Bastion"
  ip_protocol       = "tcp"
  from_port         = 22
  to_port           = 22
  cidr_ipv4         = "0.0.0.0/0"
}

resource "aws_vpc_security_group_ingress_rule" "checkout_from_public_alb_8080" {
  security_group_id            = aws_security_group.checkout.id
  description                  = "Public ALB to Checkout"
  ip_protocol                  = "tcp"
  from_port                    = 8080
  to_port                      = 8080
  referenced_security_group_id = aws_security_group.public_alb.id
}

resource "aws_vpc_security_group_ingress_rule" "checkout_from_internal_nlb_8080" {
  security_group_id            = aws_security_group.checkout.id
  description                  = "Internal NLB to Checkout"
  ip_protocol                  = "tcp"
  from_port                    = 8080
  to_port                      = 8080
  referenced_security_group_id = aws_security_group.internal_nlb.id
}

resource "aws_security_group" "public_api_vpc_link" {
  name        = "${var.name_prefix}-public-api-vpc-link"
  description = "Traffic rules for Public API"
  vpc_id      = aws_vpc.core.id
  tags = {
    Name = "${var.name_prefix}-public-api-vpc-link"
  }
}

resource "aws_vpc_security_group_egress_rule" "public_api_vpc_link_all" {
  security_group_id = aws_security_group.public_api_vpc_link.id
  description       = "All outbound traffic"
  ip_protocol       = "-1"
  cidr_ipv4         = "0.0.0.0/0"
}

resource "aws_vpc_security_group_ingress_rule" "ledger_from_platform_3306" {
  security_group_id            = aws_security_group.ledger.id
  description                  = "Platform to Ledger"
  ip_protocol                  = "tcp"
  from_port                    = 3306
  to_port                      = 3306
  referenced_security_group_id = aws_eks_cluster.platform.vpc_config[0].cluster_security_group_id
}

resource "aws_vpc_security_group_ingress_rule" "ledger_from_checkout_3306" {
  security_group_id            = aws_security_group.ledger.id
  description                  = "Checkout to Ledger"
  ip_protocol                  = "tcp"
  from_port                    = 3306
  to_port                      = 3306
  referenced_security_group_id = aws_security_group.checkout.id
}

resource "aws_route_table" "nat_private" {
  vpc_id = aws_vpc.core.id

  route {
    cidr_block     = "0.0.0.0/0"
    nat_gateway_id = aws_nat_gateway.nat.id
  }

  tags = {
    Name = "${var.name_prefix}-nat-private"
  }
}

resource "aws_route_table_association" "private_a" {
  subnet_id      = aws_subnet.private_a.id
  route_table_id = aws_route_table.nat_private.id
}

resource "aws_route_table_association" "private_b" {
  subnet_id      = aws_subnet.private_b.id
  route_table_id = aws_route_table.nat_private.id
}

resource "aws_vpc_security_group_ingress_rule" "internal_nlb_from_vpc_8080" {
  security_group_id = aws_security_group.internal_nlb.id
  description       = "Traffic from inside the VPC"
  ip_protocol       = "tcp"
  from_port         = 8080
  to_port           = 8080
  cidr_ipv4         = aws_vpc.core.cidr_block
}

resource "aws_vpc_security_group_ingress_rule" "internal_nlb_from_public_api_vpc_link_8080" {
  security_group_id            = aws_security_group.internal_nlb.id
  description                  = "Public API VPC link"
  ip_protocol                  = "tcp"
  from_port                    = 8080
  to_port                      = 8080
  referenced_security_group_id = aws_security_group.public_api_vpc_link.id
}

resource "aws_vpc_security_group_ingress_rule" "public_alb_from_internet_443" {
  security_group_id = aws_security_group.public_alb.id
  description       = "Public traffic"
  ip_protocol       = "tcp"
  from_port         = 443
  to_port           = 443
  cidr_ipv4         = "0.0.0.0/0"
}

resource "aws_vpc_security_group_ingress_rule" "public_alb_from_internet_80" {
  security_group_id = aws_security_group.public_alb.id
  description       = "Public traffic"
  ip_protocol       = "tcp"
  from_port         = 80
  to_port           = 80
  cidr_ipv4         = "0.0.0.0/0"
}
