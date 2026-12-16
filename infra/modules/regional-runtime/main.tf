terraform {
  required_providers {
    aws = {
      source = "hashicorp/aws"
    }
  }
}

variable "name" {
  type = string
}

variable "region" {
  type = string
}

variable "image" {
  type = string
}

variable "vpc_id" {
  type = string
}

variable "subnets" {
  type = map(string)
}

variable "route_tables" {
  type = map(string)
}

variable "vpc_cidr" {
  type = string
}

locals {
  port             = 8080
  endpoint_names   = toset(["ecr.api", "ecr.dkr", "logs"])
  image_repository = split("@", join("/", slice(split("/", var.image), 1, length(split("/", var.image)))))[0]
  image_account    = split(".", var.image)[0]
  repository_arn   = "arn:aws:ecr:${var.region}:${local.image_account}:repository/${local.image_repository}"
}

resource "aws_security_group" "lb" {
  name   = "${var.name}-lb"
  vpc_id = var.vpc_id
}

resource "aws_security_group" "task" {
  name   = "${var.name}-task"
  vpc_id = var.vpc_id
}

resource "aws_security_group" "endpoint" {
  name   = "${var.name}-endpoint"
  vpc_id = var.vpc_id
}

resource "aws_vpc_security_group_ingress_rule" "lb" {
  security_group_id = aws_security_group.lb.id
  cidr_ipv4         = var.vpc_cidr
  ip_protocol       = "tcp"
  from_port         = 80
  to_port           = 80
}

resource "aws_vpc_security_group_egress_rule" "lb_to_task" {
  security_group_id            = aws_security_group.lb.id
  referenced_security_group_id = aws_security_group.task.id
  ip_protocol                  = "tcp"
  from_port                    = local.port
  to_port                      = local.port
}

resource "aws_vpc_security_group_ingress_rule" "task_from_lb" {
  security_group_id            = aws_security_group.task.id
  referenced_security_group_id = aws_security_group.lb.id
  ip_protocol                  = "tcp"
  from_port                    = local.port
  to_port                      = local.port
}

resource "aws_vpc_security_group_egress_rule" "task_to_endpoint" {
  security_group_id            = aws_security_group.task.id
  referenced_security_group_id = aws_security_group.endpoint.id
  ip_protocol                  = "tcp"
  from_port                    = 443
  to_port                      = 443
}

resource "aws_vpc_security_group_ingress_rule" "endpoint_from_task" {
  security_group_id            = aws_security_group.endpoint.id
  referenced_security_group_id = aws_security_group.task.id
  ip_protocol                  = "tcp"
  from_port                    = 443
  to_port                      = 443
}

resource "aws_vpc_endpoint" "interface" {
  for_each = local.endpoint_names

  vpc_id              = var.vpc_id
  vpc_endpoint_type   = "Interface"
  service_name        = "com.amazonaws.${var.region}.${each.key}"
  subnet_ids          = values(var.subnets)
  security_group_ids  = [aws_security_group.endpoint.id]
  private_dns_enabled = true
}

resource "aws_vpc_endpoint" "s3" {
  vpc_id            = var.vpc_id
  vpc_endpoint_type = "Gateway"
  service_name      = "com.amazonaws.${var.region}.s3"
  route_table_ids   = values(var.route_tables)
}

resource "aws_vpc_security_group_egress_rule" "task_to_s3" {
  security_group_id = aws_security_group.task.id
  prefix_list_id    = aws_vpc_endpoint.s3.prefix_list_id
  ip_protocol       = "tcp"
  from_port         = 443
  to_port           = 443
}

resource "aws_lb" "this" {
  name               = var.name
  internal           = true
  load_balancer_type = "application"
  subnets            = values(var.subnets)
  security_groups    = [aws_security_group.lb.id]
}

resource "aws_lb_target_group" "this" {
  name        = var.name
  protocol    = "HTTP"
  port        = local.port
  vpc_id      = var.vpc_id
  target_type = "ip"

  health_check {
    path    = "/healthz"
    matcher = "200"
  }
}

resource "aws_lb_listener" "http" {
  load_balancer_arn = aws_lb.this.arn
  port              = 80
  protocol          = "HTTP"

  default_action {
    type             = "forward"
    target_group_arn = aws_lb_target_group.this.arn
  }
}

resource "aws_cloudwatch_log_group" "task" {
  name              = "/ecs/${var.name}"
  retention_in_days = 7
}

resource "aws_iam_role" "execution" {
  name = "${var.name}-execution"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Action    = "sts:AssumeRole"
      Principal = { Service = "ecs-tasks.amazonaws.com" }
    }]
  })
}

resource "aws_iam_role_policy" "execution" {
  role = aws_iam_role.execution.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect   = "Allow"
        Action   = "ecr:GetAuthorizationToken"
        Resource = "*"
      },
      {
        Effect   = "Allow"
        Action   = ["ecr:BatchCheckLayerAvailability", "ecr:BatchGetImage", "ecr:GetDownloadUrlForLayer"]
        Resource = local.repository_arn
      },
      {
        Effect   = "Allow"
        Action   = ["logs:CreateLogStream", "logs:PutLogEvents"]
        Resource = "${aws_cloudwatch_log_group.task.arn}:log-stream:*"
      }
    ]
  })
}

resource "aws_ecs_cluster" "this" {
  name = var.name
}

resource "aws_ecs_task_definition" "http" {
  family                   = var.name
  requires_compatibilities = ["FARGATE"]
  network_mode             = "awsvpc"
  cpu                      = "256"
  memory                   = "512"
  execution_role_arn       = aws_iam_role.execution.arn
  container_definitions = jsonencode([{
    name         = "health"
    image        = var.image
    essential    = true
    portMappings = [{ containerPort = local.port, protocol = "tcp" }]
    environment  = [{ name = "STRATIX_REGION", value = var.region }]
    logConfiguration = {
      logDriver = "awslogs"
      options = {
        awslogs-group         = aws_cloudwatch_log_group.task.name
        awslogs-region        = var.region
        awslogs-stream-prefix = "health"
      }
    }
  }])
}

resource "aws_ecs_service" "http" {
  name                              = var.name
  cluster                           = aws_ecs_cluster.this.id
  task_definition                   = aws_ecs_task_definition.http.arn
  launch_type                       = "FARGATE"
  platform_version                  = "1.4.0"
  desired_count                     = 2
  availability_zone_rebalancing     = "ENABLED"
  health_check_grace_period_seconds = 30

  deployment_circuit_breaker {
    enable   = true
    rollback = true
  }

  network_configuration {
    subnets          = values(var.subnets)
    security_groups  = [aws_security_group.task.id]
    assign_public_ip = false
  }

  load_balancer {
    target_group_arn = aws_lb_target_group.this.arn
    container_name   = "health"
    container_port   = local.port
  }

  depends_on = [
    aws_lb_listener.http,
    aws_iam_role_policy.execution,
    aws_vpc_endpoint.interface,
    aws_vpc_security_group_egress_rule.task_to_endpoint,
    aws_vpc_security_group_egress_rule.task_to_s3,
    aws_vpc_security_group_ingress_rule.endpoint_from_task,
    aws_vpc_security_group_ingress_rule.task_from_lb,
    aws_vpc_security_group_egress_rule.lb_to_task,
  ]
}

output "plan_contract" {
  value = {
    internal     = aws_lb.this.internal
    target_type  = aws_lb_target_group.this.target_type
    health_path  = one(aws_lb_target_group.this.health_check).path
    public_ip    = one(aws_ecs_service.http.network_configuration).assign_public_ip
    task_count   = aws_ecs_service.http.desired_count
    subnet_slots = toset(keys(var.subnets))
    route_slots  = toset(keys(var.route_tables))
    endpoints    = setunion(toset(keys(aws_vpc_endpoint.interface)), toset(["s3"]))
  }
}

output "dns_name" {
  value = aws_lb.this.dns_name
}

variable "accelerator_client_cidrs" {
  description = "Explicit IPv4 client ranges for the optional accelerator ingress."
  type        = set(string)
  default     = []
}

resource "aws_internet_gateway" "accelerator" {
  count  = length(var.accelerator_client_cidrs) == 0 ? 0 : 1
  vpc_id = var.vpc_id

  tags = { Name = "${var.name}-accelerator" }
}

resource "aws_vpc_security_group_ingress_rule" "lb_accelerator_clients" {
  for_each = var.accelerator_client_cidrs

  security_group_id = aws_security_group.lb.id
  cidr_ipv4         = each.value
  ip_protocol       = "tcp"
  from_port         = 80
  to_port           = 80
}

output "accelerator_endpoint" {
  value = length(aws_internet_gateway.accelerator) == 0 ? null : {
    alb_arn        = aws_lb.this.arn
    client_cidrs   = toset(keys(aws_vpc_security_group_ingress_rule.lb_accelerator_clients))
    igw_attached   = length(aws_internet_gateway.accelerator) == 1
    internal_alb   = aws_lb.this.internal
    task_public_ip = one(aws_ecs_service.http.network_configuration).assign_public_ip
  }
}
