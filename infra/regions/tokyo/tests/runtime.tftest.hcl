mock_provider "aws" {}

variables {
  az_ids_by_slot = {
    "0" = "apne1-az1"
    "1" = "apne1-az2"
    "2" = "apne1-az3"
  }
}

run "network_only_by_default" {
  command = plan

  assert {
    condition     = output.runtime == null
    error_message = "Omitting the runtime image must leave the runtime disabled."
  }
}

run "private_http_service" {
  command = plan

  variables {
    runtime_image = "123456789012.dkr.ecr.ap-northeast-1.amazonaws.com/stratix/health@sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
  }

  assert {
    condition     = output.runtime.internal && !output.runtime.public_ip && output.runtime.target_type == "ip" && output.runtime.health_path == "/healthz" && output.runtime.task_count >= 2
    error_message = "The service must use private tasks and an internal IP-target ALB with an HTTP health check."
  }

  assert {
    condition     = output.runtime.subnet_slots == toset(["0", "1", "2"]) && output.runtime.route_slots == toset(["0", "1", "2"]) && output.runtime.endpoints == toset(["ecr.api", "ecr.dkr", "logs", "s3"])
    error_message = "The runtime must use all three network slots and the four dependencies for NAT-free image pulling and logging."
  }
}

run "foreign_region_image_rejected" {
  command = plan

  variables {
    runtime_image = "123456789012.dkr.ecr.ap-northeast-3.amazonaws.com/stratix/health@sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
  }

  expect_failures = [var.runtime_image]
}
