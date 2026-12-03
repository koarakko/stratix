mock_provider "aws" {}

variables {
  az_ids_by_slot = {
    "0" = "apne3-az1"
    "1" = "apne3-az2"
    "2" = "apne3-az3"
  }
}

run "isolated_workload_subnets" {
  command = plan

  assert {
    condition     = output.network.region == "ap-northeast-3" && length(output.network.workload_subnets) == 3 && length(output.network.workload_route_table_ids) == 3
    error_message = "The region must have a workload subnet and a dedicated route table in each of three slots."
  }

  assert {
    condition     = alltrue([for slot, subnet in output.network.workload_subnets : subnet.az_id == var.az_ids_by_slot[slot] && subnet.cidr == "10.43.${slot}.0/24" && !subnet.public_ip_on_launch])
    error_message = "Workload subnets must use stable, private, per-AZ address ranges."
  }
}

run "duplicate_az_is_rejected" {
  command = plan

  variables {
    az_ids_by_slot = {
      "0" = "apne3-az1"
      "1" = "apne3-az1"
      "2" = "apne3-az3"
    }
  }

  expect_failures = [var.az_ids_by_slot]
}
