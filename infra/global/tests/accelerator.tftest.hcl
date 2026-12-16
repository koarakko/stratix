mock_provider "aws" {}

run "disabled_by_default" {
  command = plan

  assert {
    condition     = length(aws_globalaccelerator_accelerator.probe) == 0 && length(aws_globalaccelerator_listener.probe) == 0 && length(output.endpoints) == 0
    error_message = "No accelerator, listener or endpoint groups should be planned by default."
  }
}

run "binds_both_regional_albs" {
  command = plan

  variables {
    regional_alb_arns = {
      ap-northeast-1 = "arn:aws:elasticloadbalancing:ap-northeast-1:123456789012:loadbalancer/app/stratix-tokyo-health/0123456789abcdef"
      ap-northeast-3 = "arn:aws:elasticloadbalancing:ap-northeast-3:123456789012:loadbalancer/app/stratix-osaka-health/0123456789abcdef"
    }
  }

  assert {
    condition     = length(output.endpoints) == 2 && alltrue([for region, ep in output.endpoints : ep.region == region && ep.alb_arn == var.regional_alb_arns[region] && ep.preserve])
    error_message = "Each endpoint group must use the matching ALB and preserve client IP."
  }
}

run "rejects_wrong_region" {
  command = plan

  variables {
    regional_alb_arns = {
      ap-northeast-1 = "arn:aws:elasticloadbalancing:ap-northeast-3:123456789012:loadbalancer/app/wrong/0123456789abcdef"
      ap-northeast-3 = "arn:aws:elasticloadbalancing:ap-northeast-3:123456789012:loadbalancer/app/stratix-osaka-health/0123456789abcdef"
    }
  }

  expect_failures = [var.regional_alb_arns]
}
