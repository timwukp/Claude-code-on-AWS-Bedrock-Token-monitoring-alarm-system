# Spec: qa-broker-log-level

- **Intent:** ./intent.md
- **Author:** Claude (AI agent)
- **Accepted-by:** Tim WU (2026-12-01, relayed verbatim by the commander, the owner's team lead: "Next sprint", then "先修日志 by your another team mates")
- **Status:** signed-off

## Behaviour
1. `qa_reset_broker.py`: `LOG.setLevel(logging.INFO)` right after the logger is created.
2. `verify-qa-broker.sh` step 5:
   - after the no-lease probe, the broker's `"lease read"` INFO line must arrive in its log group within 2 minutes,
     counting across every page of `filter-log-events`;
   - exactly one metric filter on that group counts `"backstop rotated"`.

## Acceptance
- **The red test:** `BrokerLogLevelTest` runs a real backstop in a fresh interpreter, with the root at WARNING and a
  NOTSET handler. It requires `isEnabledFor(INFO)` and the "backstop rotated" and "rotated viewer" records. It is red
  on main.
- **Mutants killed:** dropping setLevel, setLevel(WARNING), and the backstop line demoted to debug.
- **The CDK test pins step 5:** the probe start time, the log-group query, the metric-filter check, and the
  per-page sum.
- **After the owner's redeploy:** verify passes, and QA's read after the next 18:30Z shows the "backstop rotated" line,
  a BackstopRotated datapoint, and the stale alarm at OK.
