# Test Reports

Per-feature test reports: unit tests, build/synth gates, and real-AWS end-to-end validation
results. One report per feature (mapped to a GitHub issue / PR).

| Feature | Issue | PR | Report | Result |
|---|---|---|---|---|
| Cost Anomaly Detection as code | #1 | #11 | [feature-01](./feature-01-cost-anomaly-detection.md) | PASS |
| Bedrock token-quota / throttle monitoring | #2 | #12 | [feature-02](./feature-02-token-quota-monitoring.md) | PASS |
| Prompt-cache savings KPI | #3 | #10 | [feature-03](./feature-03-cache-savings-kpi.md) | PASS |
| Budget Action hard-stop + per-principal enforcement | #4, #5 | #15 | [feature-04-05](./feature-04-05-controls.md) | PASS |
| Request-metadata tagging helper | #6 | #13 | [feature-06](./feature-06-enforce-tagging.md) | PASS |
| Per-project pre-aggregation (DynamoDB) | #7 | #16 | [feature-07](./feature-07-project-preaggregation.md) | PASS |
| Fargate ETL implementation | #8 | #14 | [feature-08](./feature-08-fargate-etl.md) | PASS |
| CORS lockdown + custom domain + mapping-upload UX | #9 | #17 | [feature-09](./feature-09-cors-domain.md) | PASS |
| Web UI completion (By-Project toggle + Governance page) | — | #18 | [feature-10](./feature-10-web-ui-completion.md) | PASS |
| Quota panel accuracy | — | #24 | [feature-11](./feature-11-quota-panel-accuracy.md) | PASS |
| DORA metrics dashboard (human + AI-assisted delivery) | — | #37 | [feature-12](./feature-12-dora-metrics.md) | PASS |
| Project cost attribution × DORA join | — | #39 | [feature-13](./feature-13-project-cost-attribution.md) | PASS |
| AI-coding ROI page (cost × DORA × manpower) | — | #40 | [feature-14](./feature-14-roi-page.md) | PASS |
| Canonical DORA labels (say what is measured) | — | #42 | [feature-15](./feature-15-dora-canonical-labels.md) | PASS |
| DORA copy density (one card, one measurement) | — | #43 | [feature-16](./feature-16-dora-copy-density.md) | PASS |
| Athena attribution parity (Full view sees the profile tier) | — | #44 | [feature-17](./feature-17-athena-attribution-parity.md) | PASS |
| Live ROI model diagram (measured · assumed · refused, per project) | — | #45 | [feature-19](./feature-19-roi-model-diagram.md) | PASS |
| UX foundation (tokens, icons, tiles, help panel, dark theme) | — | #46 | [feature-20](./feature-20-ux-foundation.md) | PASS |
| Global time range (one control, URL-synced, every page states its period) | — | #48 | [feature-21](./feature-21-global-time-range.md) | PASS |
| Anomaly table key-shape drift (one key definition + one-off row repair) | — | #50 | [feature-22](./feature-22-anomaly-key-shape.md) | PASS |
| Model-hop latency (measured hops only, fleet scope stated) | — | #52 | [feature-18](./feature-18-latency-observability.md) | PASS |
| Model-hop latency — inference-profile ids resolved to model names (qa F-PR52-002) | — | #53 | [feature-18b](./feature-18b-latency-profile-labels.md) | PASS |
| Projects / ROI follow-ups (F-1706 cent drift, F-1707 refusal scope) | — | #49 | [feature-21b](./feature-21b-projects-roi-followups.md) | PASS |
| Overview landing page + `/v1/overview` (spend vs prior period, budget status, anomalies, delivery) | — | #51 | [feature-23](./feature-23-overview-page.md) | PASS |
| ROI + Cost tables (one table + one chart; merged model rows, totals, folded noise) | — | #54 | [feature-24](./feature-24-roi-cost-tables.md) | PASS |
| Settings page (admin registry + DORA repos out of the monitoring pages) | — | #55 | [feature-25](./feature-25-settings-and-format.md) | PASS |
| QA loop honesty (the check colour matches the report; the bot stays inside the plan) | — | #56 | [feature-26](./feature-26-qa-loop-honesty.md) | PASS |
| Cost page windowing (Cost follows the global time range; `/v1/overview.byModel.cacheSavingsUsd`; Budget-tile source note; one Anomalies control) | — | #57 | [feature-27](./feature-27-cost-windowing.md) | PASS |
| ROI model diagram layout (footnotes no longer under the result box; owner-reported) | — | #59 | [feature-19b](./feature-19b-roi-diagram-layout.md) | PASS (gates + local render) |

| Latency per project (invocation-log rollups; bucket estimates beside exact fleet figures; guarded backfill) | — | #61 | [feature-28](./feature-28-latency-per-project.md) | PASS |
| PROJDAY one-day repair (2026-09-17 over-count) + qa disclosure rule | — | #62 | [feature-30](./feature-30-projday-repair-qa-disclosure.md) | PASS |
| Chart \| Table twin on the four chart panels (Usage, DORA ×2, AI ROI) — table view with the same figures as the tooltip | — | #63 | [feature-29](./feature-29-chart-table-toggle.md) | PASS (gates + local render) |
| /latency fleet-vs-per-model series disclosure (qa F-PR63-001) | — | #64 | [feature-31](./feature-31-latency-series-disclosure.md) | PASS |
| qa empty-run honesty (UNKNOWN never becomes PASS; exploration evidence; per-PR concurrency) | — | #65 | [feature-32a](./feature-32a-qa-empty-run-honesty.md) | PASS |
| DORA tables open on their top rows (top 10 + "Show all N"; repositories by merged PRs, projects by spend) | — | #66 | [feature-33](./feature-33-dora-tables-topn.md) | PASS (gates + local render) |
| Every figure reconciles with the one beside it (/roi day-count, /latency ranked rows + remainder + account-vs-tenant, rate card 5.x rows, /dora label, /projects Full − Fast) | — | #67 | [feature-34](./feature-34-numbers-reconcile.md) | PASS (gates + live Lambda + served bundle; qa pending) |
| Cost page id consistency (one definition of model/id for rows, tile and footer; qa F-PR66-001/006, F-PR67-001) | — | #68 | [feature-35](./feature-35-cost-id-consistency.md) | PASS (gates + local render) |
| Prompt-cache writes priced (1.25×/2× input by logged TTL; all four rollups + guarded backfill; Nova Micro + untagged-profile pricing, qa F-PR68-002; `rollupsLastRunAt`) | — | #69 | [feature-36](./feature-36-cache-write-pricing.md) | PASS (gates + bill reconciliation + live) |
| Cache-cost truth (copy + docs corrected; RCA; pricing-completeness + rollup-fields tests; Price List drift script; payer reconciliation runbook) | — | #70 | [feature-37](./feature-37-cache-cost-truth.md) | PASS (gates) |
| Standard route priced (×1.1 on us./geo, inference-profile and direct calls; Athena parity; lower-bound caveats removed) | — | #71 | [feature-38](./feature-38-standard-route.md) | PASS (gates + bill reconciliation +0.02%) |
| qa leftovers (/dora one-unit axis; /usage time axis zero-filled; /v1/quotas 6–11 s → 0.3–0.6 s) | — | #72 | [feature-39](./feature-39-qa-leftovers.md) | PASS (gates + live measurement) |
| Mantle visibility (daily bill collector; billed vs logged per model; Mantle counts on /costs, /overview, /latency) | — | #73 | [feature-40](./feature-40-mantle-visibility.md) | PASS (gates + live: unlogged $1,096.96 = Mantle) |
| OpenAI rates from model cards + longest-key matchRate; unpricedModels on three endpoints; billedZero in the bill panel; role-prefix identity hints | — | #74 | [feature-41](./feature-41-openai-rates-and-unpriced.md) | PASS (gates + local live: gpt-5.6-sol $103.25, three endpoints agree) |
| Cache churn per project; one bill panel; unpriced badges; drift script covers Astra/Nova/gpt-oss + allow-list; 404 page; copy fixes | — | [#75](https://github.com/timwukp/Claude-code-on-AWS-Bedrock-Token-monitoring-alarm-system/pull/75) | [feature-42](./feature-42-unpriced-visibility-and-churn.md) | PASS (gates) |
| Lakehouse P0: Full view reads curated Parquet (CDK table, source adapter); ETL image platform + failure alarm + incremental watermark; infra jest harness | — | [#76](https://github.com/timwukp/Claude-code-on-AWS-Bedrock-Token-monitoring-alarm-system/pull/76) | [feature-43](./feature-43-lakehouse-p0-stabilise.md) | PASS (gates) |
| Full view freshness copy: curated Parquet "through <day>", lags rollups; byProject all-time again + data_through column | — | [#77](https://github.com/timwukp/Claude-code-on-AWS-Bedrock-Token-monitoring-alarm-system/pull/77) | [feature-44](./feature-44-full-view-freshness-copy.md) | PASS (gates) |
| Lakehouse P1 bronze: S3 Tables bronze tables from spec; Firehose from the CloudWatch Logs destination (+ aws/spans); Metric Streams; CUR 2.0; zero-ETL; Lake Formation; AIP script; deploy pre-flight | — | [#79](https://github.com/timwukp/Claude-code-on-AWS-Bedrock-Token-monitoring-alarm-system/pull/79) | [feature-45](./feature-45-lakehouse-p1-bronze.md) | PASS (gates) |
| Mantle counts persisted per model per day; row-level inconsistency flag; 30m cache-write usage type; loading ≠ failed footer | — | #80 | [feature-46](./feature-46-mantle-counts-persisted.md) | PASS (gates + dry run: opus 5,816 by name, sum == fleet) |
| Hardening 1: idempotent aggregator + per-tenant index + userSet cap + safeCount; tenant-bound query polling; CI trust boundary (no PR code with creds, derived verdict, confined diffs, SHA pins); CloudFront headers, Cognito hardening, sessionStorage tokens, Node 22 | — | #84 | [feature-47](./feature-47-hardening-1-pipeline-and-isolation.md) | PASS (gates + 14 infra invariants; live after deploys) |
| Dependabot tamed: grouped weekly minor/patch PRs, no automatic majors; QA agent skips dependabot PRs | — | #108 | [feature-48](./feature-48-ci-dependabot-tamed.md) | PASS (actionlint + gate; behaviour verified on the next weekly run) |
| Lakehouse P2 silver: canonical `silver.invocations` (OTel GenAI vocabulary, no bodies), per-vendor adapters + fixtures, attribution/tenant recompute SQL, `dim_model`, `bill_daily` from CUR, OTel dedupe, quality gates, registry snapshot; Logging custom resource | — | [#112](https://github.com/timwukp/Claude-code-on-AWS-Bedrock-Token-monitoring-alarm-system/pull/112) | [feature-49](./feature-49-lakehouse-p2-silver.md) | PASS (gates) |
| Hardening 2: API throttling + Athena bytes cutoff + usage bounds; registry redaction/caps; lifecycle, 90-day logs, alarms, CloudFront logs; gate from base; containment rewrite | — | TBD | [feature-49](./feature-49-hardening-2-limits-and-visibility.md) | PASS (gates + 45 infra invariants; live after deploys) |
| QA personas: non-admin explores, admin read-only pass, prompt safety rules, read-only audit from the agent's stream | #121 | [#122](https://github.com/timwukp/Claude-code-on-AWS-Bedrock-Token-monitoring-alarm-system/pull/122) | [feature-50](./feature-50-qa-persona-split.md) | PASS (32 unit tests, 24/24 mutants; live run 2: non-admin explored 10 pages, admin pass read-only, shared data unchanged) |
| QA CI boundaries: workflow/SECURITY.md claims corrected (Phase 0 not applied); target-URL origin allow-list before any agent call | #129 | [#130](https://github.com/timwukp/Claude-code-on-AWS-Bedrock-Token-monitoring-alarm-system/pull/130) | [feature-51](./feature-51-qa-ci-boundaries.md) | PASS (43 unit tests, mutation pass; live refusal before any agent call) |
| QA prompt matches the skill: secret read and S3 upload from `shell`; a password rule the agent can keep | #131 | [#132](https://github.com/timwukp/Claude-code-on-AWS-Bedrock-Token-monitoring-alarm-system/pull/132) | [feature-52](./feature-52-qa-prompt-matches-skill.md) | PASS (44 unit tests, mutation pass; live run: shell before any code interpreter) |
Each report records: scope, unit-test results, build/synth gates, real-AWS validation evidence,
any defect found+fixed during validation, and a verdict. Reports are written before opening the
PR; a feature is only PR-ready when all gates are green.

> Two items are 🟡 in [`../ROADMAP.md`](../ROADMAP.md) — the live Budget Action freeze (#4/#5) and
> the Fargate Parquet run (#8) — implemented and deploy-validated, with their live action
> deliberately deferred (risk-managed). These are planned roadmap items, not defects.
| QA reset broker as code: the `Tums-<env>-QaBroker` CDK stack, its role pinned by assertion tests; nothing calls it yet | #133 | [#134](https://github.com/timwukp/Claude-code-on-AWS-Bedrock-Token-monitoring-alarm-system/pull/134) | [feature-53a](./feature-53a-qa-reset-broker-infra.md) | PASS offline (deploy after merge) |
| QA run lock + per-run passwords: one lease from deploy to rotate-after; the reset broker rotates both logins before and after every run | #135 | [#136](https://github.com/timwukp/Claude-code-on-AWS-Bedrock-Token-monitoring-alarm-system/pull/136) | [feature-53](./feature-53-qa-run-lock-and-rotation.md) | PASS offline (live window after merge) |
| QA session id the harness accepts: a 48-char id, a preflight against InvokeHarness's constraints before the lease, a call refused before sending is not held | #137 | [#138](https://github.com/timwukp/Claude-code-on-AWS-Bedrock-Token-monitoring-alarm-system/pull/138) | [feature-53b](./feature-53b-qa-session-id-fix.md) | PASS offline (live window = this PR's own run) |
| QA login handoff: the agent signs in through a 300 s presigned fixed script; the broker issues it; the audit reddens any other route | #139 | [#140](https://github.com/timwukp/Claude-code-on-AWS-Bedrock-Token-monitoring-alarm-system/pull/140) | [feature-57](./feature-57-qa-login-handoff.md) | PASS (live run 46330665249, with v3) |
| QA login handoff v3: the sign-in script submits and clears the field itself; a read after it finds nothing | #141 | [#142](https://github.com/timwukp/Claude-code-on-AWS-Bedrock-Token-monitoring-alarm-system/pull/142) | [feature-57b](./feature-57b-qa-login-handoff-v3.md) | PASS (offline, 4a, live run 46330665249: 0 hits) |
| QA broker backstop: synth refuses demo@'s secret; a daily scheduled rotation takes the lease itself and rotates viewer and admin | #147 | [#148](https://github.com/timwukp/Claude-code-on-AWS-Bedrock-Token-monitoring-alarm-system/pull/148) | [feature-58](./feature-58-qa-broker-backstop.md) | PASS offline (deploy, then 8a/8b/8c) |
| QA broker log level: the broker's INFO success lines reach its log group, so BackstopRotated can count the backstop | #153 | [#154](https://github.com/timwukp/Claude-code-on-AWS-Bedrock-Token-monitoring-alarm-system/pull/154) | [feature-58b](./feature-58b-qa-broker-log-level.md) | PASS offline (redeploy, then QA after 18:30Z) |
