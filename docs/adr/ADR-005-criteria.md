# ADR-005 criteria: one audit chain, or one per tenant

These rules were committed before anything was measured. They may not change afterwards.

## Question

Every audit entry stores the SHA-256 hash of the entry before it, so entries form a chain and any later edit
breaks it. "The entry before it" can mean two things. Which one should medoRa use?

## Candidates

1. **per_tenant**: each tenant has its own chain.
2. **global**: all tenants share one chain.

## Hard rules (failing one disqualifies)

- **H1 no forks:** after 8 connections have added entries at the same time, the verifier finds an unbroken chain
  with no missing and no repeated sequence number.
- **H2 tampering is found:** 100% of 300 random tamperings (100 edits, 100 deletions, 100 reorderings) are
  detected, including deleting the newest entry.
- **H3 private check:** a tenant can verify its own history completely while seeing only its own rows. A pharmacy
  or an inspector must be able to check one store without access to the others.

## Measured

- M1 entries added per second by 8 connections, each working for a different tenant, for 10 seconds.
- M2 the same with all 8 connections working for one tenant (the worst case for both candidates).
- M3 time to verify one tenant's history when 1,000,000 entries are spread evenly over 100 tenants (s).
- M4 time to verify all 1,000,000 entries (s).

## Decision rule

Among the candidates that pass H1 to H3, take the higher M1. If none passes, stop and report.
