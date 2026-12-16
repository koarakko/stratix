variable "runtime_image" {
  description = "Optional same-Region private ECR image pinned by digest; null leaves runtime disabled."
  type        = string
  default     = null

  validation {
    condition     = var.runtime_image == null ? true : can(regex("^[0-9]{12}\\.dkr\\.ecr\\.ap-northeast-1\\.amazonaws\\.com/[a-z0-9][a-z0-9._/-]*@sha256:[0-9a-f]{64}$", var.runtime_image))
    error_message = "Use a private ap-northeast-1 ECR image with a sha256 digest."
  }
}

module "runtime" {
  count  = var.runtime_image == null ? 0 : 1
  source = "../../modules/regional-runtime"

  name                     = "stratix-tokyo-health"
  region                   = "ap-northeast-1"
  image                    = var.runtime_image
  vpc_id                   = module.network.vpc_id
  vpc_cidr                 = "10.42.0.0/16"
  subnets                  = { for slot, subnet in module.network.workload_subnets : slot => subnet.id }
  route_tables             = module.network.workload_route_table_ids
  accelerator_client_cidrs = var.accelerator_client_cidrs
}

output "runtime" {
  value = one(module.runtime[*].plan_contract)
}

output "runtime_dns" {
  value = one(module.runtime[*].dns_name)
}

variable "accelerator_client_cidrs" {
  description = "Explicit IPv4 ranges allowed to reach the HTTP probe through Global Accelerator."
  type        = set(string)
  default     = []
  nullable    = false

  validation {
    condition     = length(var.accelerator_client_cidrs) == 0 || (var.runtime_image != null && !contains(values(var.az_ids_by_slot), "apne1-az3") && alltrue([for cidr in var.accelerator_client_cidrs : can(cidrnetmask(cidr)) && try(tonumber(split("/", cidr)[1]) > 0, false)]))
    error_message = "Ingress requires a runtime image, explicitly scoped IPv4 client CIDRs (no /0), and Tokyo AZs other than apne1-az3."
  }
}

output "accelerator_endpoint" {
  value = one(module.runtime[*].accelerator_endpoint)
}
