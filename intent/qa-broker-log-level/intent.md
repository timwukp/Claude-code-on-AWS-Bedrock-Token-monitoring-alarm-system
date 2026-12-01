# Intent: the broker's success lines reach its log group, so the backstop's stale alarm can clear

- **Slug:** qa-broker-log-level
- **Author:** Claude (AI agent)
- **Date:** 2026-12-01
- **Accepted-by:** Tim WU (2026-12-01, relayed verbatim by the commander, the owner's team lead: "Next sprint", then "先修日志 by your another team mates")
- **Status:** accepted

## Problem
- **The backstop works, but nothing records that it worked.** Its first fire (2026-11-30 18:30:36Z) rotated viewer
  and qa-admin correctly.
- **Its "backstop rotated" line never reached the log group.** `qa_reset_broker` logs every success line at INFO
  with no level of its own, and the Lambda LoggingConfig (Text, no ApplicationLogLevel) leaves the root at WARNING.
  QA measured 0 INFO lines in 30 h, 6 WARNING.
- **So the stale alarm stays ALARM.** BackstopRotated never gets a datapoint.
- **Why the tests didn't catch it:** they all use `assertLogs`, which lowers the logger's level while it runs.

## Desired outcome
- **The broker logs at INFO under the runtime's default:** `LOG.setLevel(logging.INFO)`, keeping Text logs so the
  metric filter's pattern stays valid.
- **A test without assertLogs proves it.**
- **`verify-qa-broker.sh` proves the line ARRIVES in the log group,** not only that the filter exists.

## Non-goals
- JSON logging, any other function's logger, and the alarm's design.
