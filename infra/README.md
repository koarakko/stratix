# AWS regional network baseline

Tokyo (`ap-northeast-1`, `10.42.0.0/16`) and Osaka (`ap-northeast-3`, `10.43.0.0/16`) each have a separate Terraform root and use the same network module. Each root creates a VPC, three workload subnets across separate AZs, and a dedicated route table per subnet. There are no gateways, public IPs on workload subnets, or cross-Region dependencies. This does not yet run an application, route traffic between Regions, or fail over.

## Verify without AWS credentials

Install [Terraform 1.17.3](https://releases.hashicorp.com/terraform/1.17.3/), the version pinned in `.terraform-version`. From the repository root:

```sh
terraform fmt -check -recursive infra
for region in tokyo osaka; do
  terraform -chdir="infra/regions/$region" init -backend=false
  terraform -chdir="infra/regions/$region" validate
  terraform -chdir="infra/regions/$region" test
done
```

Initialization downloads the provider. Tests use mocked plans and do not create AWS resources. For any future deployment, select three available standard AZ IDs in each account and Region, and supply them as `az_ids_by_slot` with keys `"0"`, `"1"`, and `"2"`. Slot numbers stabilize the subnet CIDRs; do not reassign an existing slot to another AZ without a migration. These roots use local state by default. Design separate access-controlled remote state with locking before shared deployments. Never reuse one Region's state for another.
