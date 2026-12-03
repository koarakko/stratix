terraform {
  required_version = "= 1.17.3"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.0"
    }
  }
}

provider "aws" {
  region = "ap-northeast-1"

  default_tags {
    tags = { Project = "stratix", Region = "ap-northeast-1" }
  }
}

variable "az_ids_by_slot" {
  description = "Three distinct AZ IDs in stable subnet slots; do not repurpose a slot after deployment."
  type        = map(string)
  nullable    = false

  validation {
    condition     = toset(keys(var.az_ids_by_slot)) == toset(["0", "1", "2"]) && length(distinct(values(var.az_ids_by_slot))) == 3 && alltrue([for az in values(var.az_ids_by_slot) : can(regex("^apne1-az[0-9]+$", az))])
    error_message = "Supply exactly slots 0, 1 and 2, each with a distinct ap-northeast-1 availability zone ID."
  }
}

module "network" {
  source = "../../modules/regional-network"

  name           = "stratix-tokyo"
  vpc_cidr       = "10.42.0.0/16"
  az_ids_by_slot = var.az_ids_by_slot
}

output "network" {
  value = {
    region                   = "ap-northeast-1"
    vpc_id                   = module.network.vpc_id
    workload_subnets         = module.network.workload_subnets
    workload_route_table_ids = module.network.workload_route_table_ids
  }
}
