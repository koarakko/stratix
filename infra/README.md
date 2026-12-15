# AWS regional network baseline

Tokyo (`ap-northeast-1`, `10.42.0.0/16`) and Osaka (`ap-northeast-3`, `10.43.0.0/16`) each have a separate Terraform root and use the same network module. Each root creates a VPC, three workload subnets across separate AZs, and a dedicated route table per subnet. There are no gateways, public IPs on workload subnets, or cross-Region dependencies. The default plan is network-only. The optional regional HTTP probe below does not route traffic between Regions or fail over.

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

## Optional private HTTP probe

Set `runtime_image` in each root to enable an internal ALB and two private Fargate tasks. Supply a same-Region private ECR digest, not a tag, and pre-stage the image in each Region. The image must listen on 8080, answer HTTP 200 at `/healthz`, and can read `STRATIX_REGION` to identify the serving Region. Use an x86-64 Linux image. The sample probe is in [probe/](probe/); build it with `docker build --platform linux/amd64 -t stratix-probe infra/probe`. The repository does not push an image. Use `python3 -m unittest discover -s tests -p 'test_regional_probe.py' -v` to exercise the probe over local HTTP. A cross-account registry needs its own repository policy.

The ALB permits HTTP from the regional VPC CIDR; tasks accept the probe port only from the ALB security group. Private ECR API and registry endpoints, an S3 gateway endpoint on all workload route tables, and a Logs endpoint support image pulls and logging without NAT. A first pull-through-cache fill is not supported by this setup. A future deployment requires the ECS service-linked role and incurs AWS charges. Mocked plans never deploy or establish task health, traffic continuity, or failover.
