variable "runtime_image" {
  description = "Optional same-Region private ECR image pinned by digest; null leaves runtime disabled."
  type        = string
  default     = null

  validation {
    condition     = var.runtime_image == null ? true : can(regex("^[0-9]{12}\\.dkr\\.ecr\\.ap-northeast-3\\.amazonaws\\.com/[a-z0-9][a-z0-9._/-]*@sha256:[0-9a-f]{64}$", var.runtime_image))
    error_message = "Use a private ap-northeast-3 ECR image with a sha256 digest."
  }
}

module "runtime" {
  count  = var.runtime_image == null ? 0 : 1
  source = "../../modules/regional-runtime"

  name         = "stratix-osaka-health"
  region       = "ap-northeast-3"
  image        = var.runtime_image
  vpc_id       = module.network.vpc_id
  vpc_cidr     = "10.43.0.0/16"
  subnets      = { for slot, subnet in module.network.workload_subnets : slot => subnet.id }
  route_tables = module.network.workload_route_table_ids
}

output "runtime" {
  value = one(module.runtime[*].plan_contract)
}

output "runtime_dns" {
  value = one(module.runtime[*].dns_name)
}
