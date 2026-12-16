mock_provider "aws" {}

variables {
  az_ids_by_slot = {
    "0" = "apne1-az1"
    "1" = "apne1-az2"
    "2" = "apne1-az4"
  }
}

run "runtime_only_has_no_accelerator_binding" {
  command = plan

  variables {
    runtime_image = "123456789012.dkr.ecr.ap-northeast-1.amazonaws.com/stratix/health@sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
  }

  assert {
    condition     = output.accelerator_endpoint == null
    error_message = "The private probe must not opt into Global Accelerator by default."
  }
}

run "accelerator_keeps_tasks_private" {
  command = plan

  variables {
    runtime_image            = "123456789012.dkr.ecr.ap-northeast-1.amazonaws.com/stratix/health@sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
    accelerator_client_cidrs = ["192.0.2.0/24"]
  }

  assert {
    condition     = output.accelerator_endpoint.igw_attached && output.accelerator_endpoint.internal_alb && !output.accelerator_endpoint.task_public_ip && output.accelerator_endpoint.client_cidrs == toset(["192.0.2.0/24"])
    error_message = "Attach the required IGW without making ALB or tasks public, and scope ALB ingress."
  }
}

run "reject_broad_ingress" {
  command = plan

  variables {
    runtime_image            = "123456789012.dkr.ecr.ap-northeast-1.amazonaws.com/stratix/health@sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
    accelerator_client_cidrs = ["0.0.0.0/0"]
  }

  expect_failures = [var.accelerator_client_cidrs]
}

run "rejects_unsupported_accelerator_az" {
  command = plan

  variables {
    runtime_image            = "123456789012.dkr.ecr.ap-northeast-1.amazonaws.com/stratix/health@sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
    accelerator_client_cidrs = ["192.0.2.0/24"]
    az_ids_by_slot           = {
      "0" = "apne1-az1"
      "1" = "apne1-az2"
      "2" = "apne1-az3"
    }
  }

  expect_failures = [var.accelerator_client_cidrs]
}
