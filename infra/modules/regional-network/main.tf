terraform {
  required_version = ">= 1.7, < 2.0"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.0"
    }
  }
}

variable "name" {
  type = string
}

variable "vpc_cidr" {
  type = string
}

variable "az_ids_by_slot" {
  description = "Three distinct AZ IDs in stable subnet slots; do not repurpose a slot after deployment."
  type        = map(string)
  nullable    = false

  validation {
    condition     = toset(keys(var.az_ids_by_slot)) == toset(["0", "1", "2"]) && length(distinct(values(var.az_ids_by_slot))) == 3 && alltrue([for az in values(var.az_ids_by_slot) : can(regex("^[a-z0-9]+-az[0-9]+$", az))])
    error_message = "Supply exactly slots 0, 1 and 2, each with a distinct AWS availability zone ID."
  }
}

resource "aws_vpc" "this" {
  cidr_block           = var.vpc_cidr
  enable_dns_support   = true
  enable_dns_hostnames = true

  tags = { Name = var.name }
}

resource "aws_subnet" "workload" {
  for_each = var.az_ids_by_slot

  vpc_id                  = aws_vpc.this.id
  availability_zone_id    = each.value
  cidr_block              = cidrsubnet(var.vpc_cidr, 8, tonumber(each.key))
  map_public_ip_on_launch = false

  tags = { Name = "${var.name}-workload-${each.key}" }
}

resource "aws_route_table" "workload" {
  for_each = var.az_ids_by_slot

  vpc_id = aws_vpc.this.id
  tags   = { Name = "${var.name}-workload-${each.key}" }
}

resource "aws_route_table_association" "workload" {
  for_each = var.az_ids_by_slot

  subnet_id      = aws_subnet.workload[each.key].id
  route_table_id = aws_route_table.workload[each.key].id
}

output "vpc_id" {
  value = aws_vpc.this.id
}

output "workload_subnets" {
  value = {
    for slot, subnet in aws_subnet.workload : slot => {
      id                  = subnet.id
      az_id               = subnet.availability_zone_id
      cidr                = subnet.cidr_block
      public_ip_on_launch = subnet.map_public_ip_on_launch
    }
  }
}

output "workload_route_table_ids" {
  value = { for slot, table in aws_route_table.workload : slot => table.id }
}
