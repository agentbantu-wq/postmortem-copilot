# Postmortem: checkout-api latency (sample)

Synthetic example for `pmc eval`, grounded in
`examples/sample-timeline.json`. Not a real incident.

## Summary

Checkout latency degraded for about 27 min after a deploy; rolling back
restored normal latency. No failed payments were observed.

## Impact

Checkout p99 latency exceeded 2s for 5 min or more, starting around
13:58. Error rate stayed below 0.1%. The number of affected users is
(unknown), and whether any payments failed is not known beyond the
status-page note that none were observed.

## Timeline

- 13:57 — checkout-api v2.14.3 deployed to prod-us.
- 13:58 — latency spike begins (inferred from dashboard).
- 14:02 — CheckoutLatencyHigh fires: p99 latency > 2s for 5 min.
- 14:05 — on-call acknowledges; error rate still < 0.1%.
- 14:11 — deploy of v2.14.3 at 13:57 identified.
- 14:16 — pricing-cache TTL change (300s to 30s) found; cache hit ratio
  dropped from 98% to 41%.
- 14:19 — rollback to v2.14.2; latency recovering.
- 14:24 — alert resolves, p99 back under 400ms.
- 14:31 — status page updated: resolved, about 27 min degraded.

## Root Cause Analysis

The likely trigger was the pricing-cache TTL reduction from 300s to 30s
in v2.14.3, which appears to have caused a cache stampede on the pricing
database (inferred — the timeline records the hit-ratio drop from 98% to
41%, not database load). Why the TTL change shipped without a load test
is (unknown).

## Contributing Factors

- A cache TTL change shipped in a routine deploy with no guardrail.
- Detection relied on a latency alert rather than a cache hit-ratio alert.

## What Went Well

- The on-call engineer correlated the spike with the 13:57 deploy quickly.
- Rollback to v2.14.2 restored latency without a forward fix.

## Action Items

| Action | Owner | Priority | Type |
|---|---|---|---|
| Add a pre-deploy guardrail blocking cache TTL reductions below 60s without a load-test result | release engineering | P1 | Prevent |
| Alert on pricing-cache hit ratio dropping below 80% for 5 min | observability | P1 | Detect |
| Add a rollback runbook entry for cache-configuration deploys | checkout-api on-call | P2 | Mitigate |

## Lessons Learned

- Cache configuration is a capacity change, not a routine config tweak.
- Hit ratio is a leading indicator worth alerting on directly.
