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
  region = "us-west-2"
}

variable "regional_alb_arns" {
  description = "Explicit regional endpoint outputs, or an empty map to leave ingress disabled."
  type        = map(string)
  default     = {}
  nullable    = false

  validation {
    condition     = length(var.regional_alb_arns) == 0 || (toset(keys(var.regional_alb_arns)) == toset(["ap-northeast-1", "ap-northeast-3"]) && alltrue([for region, arn in var.regional_alb_arns : can(regex("^arn:aws:elasticloadbalancing:${region}:[0-9]{12}:loadbalancer/app/[A-Za-z0-9-]+/[0-9a-f]+$", arn))]))
    error_message = "Supply both Tokyo and Osaka ALB ARNs with matching Regions, or leave ingress disabled."
  }
}

resource "aws_globalaccelerator_accelerator" "probe" {
  count           = length(var.regional_alb_arns) == 0 ? 0 : 1
  name            = "stratix-http-probe"
  enabled         = true
  ip_address_type = "IPV4"
}

resource "aws_globalaccelerator_listener" "probe" {
  count           = length(aws_globalaccelerator_accelerator.probe)
  accelerator_arn = aws_globalaccelerator_accelerator.probe[0].id
  protocol        = "TCP"
  client_affinity = "NONE"

  port_range {
    from_port = 80
    to_port   = 80
  }
}

resource "aws_globalaccelerator_endpoint_group" "probe" {
  for_each                = var.regional_alb_arns
  listener_arn            = aws_globalaccelerator_listener.probe[0].id
  endpoint_group_region   = each.key
  traffic_dial_percentage = 100

  endpoint_configuration {
    endpoint_id                    = each.value
    weight                         = 128
    client_ip_preservation_enabled = true
  }
}

output "dns_name" {
  value = one(aws_globalaccelerator_accelerator.probe[*].dns_name)
}

output "endpoints" {
  value = {
    for region, endpoint in aws_globalaccelerator_endpoint_group.probe : region => {
      region   = endpoint.endpoint_group_region
      alb_arn  = one(endpoint.endpoint_configuration).endpoint_id
      preserve = one(endpoint.endpoint_configuration).client_ip_preservation_enabled
    }
  }
}
