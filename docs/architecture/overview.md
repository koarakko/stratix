# Stratix reference architecture (draft)

Status: **regional network baseline**. Service failover and write continuity are not yet implemented or measured.

## Scope

Stratix researches whether an AWS-based digital asset exchange can keep serving through the complete loss of one Region. Terraform defines the infrastructure; the exchange application provides an end-to-end workload that tests ordered, consistent writes under failure. No real funds, credentials, or production traffic belong here.

## Logical components

```text
Clients
  -> Global ingress / health-aware routing
  -> Regional API / order gateways (stateless)
  -> Sequencer / matching engine (single writer per market)
  -> Durable ordered command log
  -> Double-entry ledger (idempotent postings)
  -> Read models / market data / reporting

Separate trust boundary:
  Wallet and custody services (not part of the initial executable scope)
```

## Regional topology

- Tokyo and Osaka: both serving in the target architecture, each sized for the full load. The separate three-AZ [network roots](../../infra/README.md) are implemented; application routing is not.
- Seoul: candidate third voting site for state that must survive a Region loss. It is not a deployed participant.

A region is a failure domain; an Availability Zone is a smaller failure domain. API active-active **does not imply** matching or ledger multi-writer. A proposed five-member quorum (2/2/1) can tolerate loss of either two-member region only if the surviving three members remain mutually reachable. WAN round-trip latency directly impacts synchronous commit throughput and tail latency. Do not claim RPO=0 until every externally acknowledged transaction is durably replicated to a surviving quorum and recovery tests prove it.

## Required invariants

1. Each market has at most one fenced, authoritative order sequencer at a time.
2. Acknowledged order acceptance is durably recorded before success is returned.
3. Every trade has a unique execution ID and deterministic replay outcome.
4. Ledger postings balance for each asset; retries cannot post twice.
5. If quorum or authoritative ownership cannot be proven, **reject new writes** rather than risk split brain.
6. Failover must never silently accept orders against stale balances.
7. A failed or timed-out request is **unknown**, not automatically rejected; clients use idempotency keys to reconcile.
8. Replay, failover and restore tests must compare order state, fills, balances and audit history.

## Delivery and failure testing

1. Build regional networks with separate Terraform roots and non-overlapping address space.
2. Keep an ECS service running in both Regions. Evaluate Global Accelerator for health-based routing and [ARC Region switch](https://docs.aws.amazon.com/r53recovery/latest/dg/region-switch.html) for orchestrated drills and recovery. Disaster handling must not depend on running Terraform.
3. Make API retries use a stable request ID and allow callers to reconcile an unknown result. For each market, benchmark a quorum-backed log with a single fenced writer and deterministic replay. Evaluate [DynamoDB MRSC](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/V2globaltables_HowItWorks.html) for state that fits its model rather than assuming it replaces the matching log.
4. Remove one Region under load. Measure failed requests, dropped connections, latency, time to restore reads and writes separately, and any acknowledged data loss. Also test partition, duplicate retry and stale-leader return. If write ownership or quorum cannot be established, preserve correctness, keep safe functions available and count the write outage explicitly.

## Non-goals for initial milestones

- Production-ready exchange or custody system
- Real-money deposits, withdrawals, or signing
- Claims of zero downtime or zero data loss without measured evidence
- Automatically deploying paid AWS infrastructure in CI

See [ADR-0001](../adr/0001-consistency-before-availability.md) for the consistency policy.
