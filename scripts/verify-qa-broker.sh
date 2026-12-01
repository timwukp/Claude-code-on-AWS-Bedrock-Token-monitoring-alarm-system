#!/usr/bin/env bash
# Check after `cdk deploy Tums-<env>-QaBroker` (feature-53). Deploying is CDK's job. This reads, plus ONE broker invoke
# on its refusal path (step 3), which writes nothing. Run it only while no UI harness lease is held.
#
#   ./scripts/verify-qa-broker.sh [env]          # env defaults to dev; the pool is tums-<env>
#
# 1. IAM simulation: the broker role and the CI role each get exactly the decisions below (a 200 is not success),
#    including NO write on the shared demo admin's secret (the shared login people use is never rotated).
# 2. The function is Active and its last update succeeded, and its QA_BROKER_USER_POOL_ID is the tums-<env> pool.
# 3. A probe with a runId that holds no lease must answer {"ok": false, "error": "no-lease"}: the broker checks the
#    lease first, so this probe writes nothing and signs nobody in.
# 4. Item 8 (convergence 8a): the backstop rule is ENABLED on the spec's cron and has exactly one target, the broker,
#    with no input (a constant payload would make the rule pass without ever rotating). Read-only.
# 5. The broker's INFO lines REACH its log group: the no-lease probe in step 3 logs "lease read: …" at INFO, and that
#    line must arrive (live 2026-11-30: 0 INFO lines in 30 h, so BackstopRotated never fired). And the metric filter
#    that counts "backstop rotated" exists on that group. A filter with no lines to count is not a working alarm.
# Prints no account ID, no ARN and no password. Exits non-zero on the first unexpected answer.
set -euo pipefail

ENV_NAME="${1:-dev}"
REGION="${AWS_REGION:-us-east-1}"
FN=qa-login-reset                       # infra/lib/stacks/qa-broker-stack.ts: QA_BROKER_FUNCTION
BROKER_ROLE=qa-login-reset-role         # ... QA_BROKER_ROLE
CI_ROLE=GitHubActionsUITestRole         # ... qaBroker.ciRoleName in the env file
LOCK_KEY=locks/ui-harness.json          # ci-agent/harness_lock_spec.json: key
VIEWER_SECRET=token-monitor-demo/login-creds-viewer
ADMIN_SECRET=token-monitor-demo/login-creds-qa-admin
DEMO_SECRET=token-monitor-demo/login-creds   # the shared demo admin login people use: the broker must have NO grant on it
RULE=qa-login-reset-backstop            # ... BACKSTOP_RULE (item 8)
HANDOFF_BUCKET="${QA_HANDOFF_BUCKET:-tums-qa-handoff-$(aws sts get-caller-identity --query Account --output text)}"  # B4

ACCT=$(aws sts get-caller-identity --query Account --output text)
BUCKET="token-monitor-qa-reports-$ACCT"
POOL=$(aws cognito-idp list-user-pools --max-results 50 --region "$REGION" \
  --query "UserPools[?Name=='tums-$ENV_NAME'].Id" --output text)
[ -n "$POOL" ] || { echo "no user pool named tums-$ENV_NAME" >&2; exit 1; }
POOL_ARN="arn:aws:cognito-idp:$REGION:$ACCT:userpool/$POOL"
V_ARN=$(aws secretsmanager describe-secret --secret-id "$VIEWER_SECRET" --region "$REGION" --query ARN --output text)
A_ARN=$(aws secretsmanager describe-secret --secret-id "$ADMIN_SECRET" --region "$REGION" --query ARN --output text)
D_ARN=$(aws secretsmanager describe-secret --secret-id "$DEMO_SECRET" --region "$REGION" --query ARN --output text)
FN_ARN="arn:aws:lambda:$REGION:$ACCT:function:$FN"
OUT=$(mktemp "${TMPDIR:-/tmp}/verify-qa-broker.XXXXXX")
trap 'rm -f "$OUT"' EXIT

fails=0
simulate() {  # role action resource expected
  local got
  got=$(aws iam simulate-principal-policy --policy-source-arn "arn:aws:iam::$ACCT:role/$1" --action-names "$2" \
        --resource-arns "$3" --query 'EvaluationResults[0].EvalDecision' --output text)
  printf '  %-24s %-42s %-13s %s\n' "$1" "$2" "$got" "$([ "$got" = "$4" ] && echo ok || echo "EXPECTED $4")"
  [ "$got" = "$4" ] || fails=$((fails + 1))
}

echo "IAM (simulated against each role's attached policies):"
simulate "$BROKER_ROLE" cognito-idp:AdminSetUserPassword "$POOL_ARN" allowed
simulate "$BROKER_ROLE" cognito-idp:AdminUserGlobalSignOut "$POOL_ARN" allowed
simulate "$BROKER_ROLE" cognito-idp:AdminDeleteUser "$POOL_ARN" implicitDeny
simulate "$BROKER_ROLE" secretsmanager:PutSecretValue "$V_ARN" allowed
simulate "$BROKER_ROLE" secretsmanager:UpdateSecretVersionStage "$A_ARN" allowed
simulate "$BROKER_ROLE" secretsmanager:PutSecretValue "$D_ARN" implicitDeny
simulate "$BROKER_ROLE" secretsmanager:UpdateSecretVersionStage "$D_ARN" implicitDeny
simulate "$BROKER_ROLE" s3:GetObject "arn:aws:s3:::$BUCKET/$LOCK_KEY" allowed
simulate "$BROKER_ROLE" s3:PutObject "arn:aws:s3:::$BUCKET/$LOCK_KEY" allowed       # item 8: the backstop takes the lease
simulate "$BROKER_ROLE" s3:DeleteObject "arn:aws:s3:::$BUCKET/$LOCK_KEY" allowed    # ... and releases it
simulate "$BROKER_ROLE" s3:PutObject "arn:aws:s3:::$BUCKET/locks/other.json" implicitDeny
simulate "$BROKER_ROLE" secretsmanager:GetSecretValue "$D_ARN" implicitDeny
simulate "$CI_ROLE" lambda:InvokeFunction "$FN_ARN" allowed
simulate "$CI_ROLE" cognito-idp:AdminSetUserPassword "$POOL_ARN" implicitDeny
simulate "$CI_ROLE" secretsmanager:PutSecretValue "$V_ARN" implicitDeny
# B4: the broker writes, reads and deletes handoff objects; the CI role gets nothing in that bucket.
simulate "$BROKER_ROLE" s3:PutObject "arn:aws:s3:::$HANDOFF_BUCKET/handoff/x.json" allowed
simulate "$BROKER_ROLE" s3:DeleteObject "arn:aws:s3:::$HANDOFF_BUCKET/handoff/x.json" allowed
simulate "$BROKER_ROLE" s3:PutObject "arn:aws:s3:::$HANDOFF_BUCKET/other/x.json" implicitDeny
simulate "$CI_ROLE" s3:GetObject "arn:aws:s3:::$HANDOFF_BUCKET/handoff/x.json" implicitDeny
simulate "$CI_ROLE" secretsmanager:GetSecretValue "$V_ARN" implicitDeny

STATE=$(aws lambda get-function-configuration --function-name "$FN" --region "$REGION" \
  --query '[State,LastUpdateStatus,Runtime,Handler]' --output text)
echo "function: $STATE"
[ "$STATE" = "$(printf 'Active\tSuccessful\tpython3.12\tqa_reset_broker.lambda_handler')" ] || fails=$((fails + 1))
FN_POOL=$(aws lambda get-function-configuration --function-name "$FN" --region "$REGION" \
  --query 'Environment.Variables.QA_BROKER_USER_POOL_ID' --output text)
echo "function pool: $([ "$FN_POOL" = "$POOL" ] && echo "tums-$ENV_NAME (ok)" || echo "NOT tums-$ENV_NAME")"
[ "$FN_POOL" = "$POOL" ] || fails=$((fails + 1))

PROBE_MS=$(python3 -c 'import time; print(int(time.time() * 1000) - 5000)')
aws lambda invoke --function-name "$FN" --region "$REGION" --cli-binary-format raw-in-base64-out \
  --payload '{"action":"rotate","secret":"viewer","runId":"verify-probe-no-lease","signOut":false}' "$OUT" >/dev/null
echo "probe (a runId that holds no lease): $(cat "$OUT")"
python3 -c 'import json,sys; r=json.load(open(sys.argv[1])); sys.exit(0 if r == {"ok": False, "error": "no-lease"} else 1)' "$OUT" \
  || { echo "  EXPECTED {\"ok\": false, \"error\": \"no-lease\"} (a lease held now gives lease-not-yours: re-run when the harness is free)"; fails=$((fails + 1)); }

aws lambda invoke --function-name "$FN" --region "$REGION" --cli-binary-format raw-in-base64-out \
  --payload '{"action":"handoff","secret":"viewer","runId":"verify-probe-no-lease"}' "$OUT" >/dev/null
echo "handoff probe (no lease): $(cat "$OUT")"
python3 -c 'import json,sys; r=json.load(open(sys.argv[1])); sys.exit(0 if r == {"ok": False, "error": "no-lease"} else 1)' "$OUT" \
  || { echo "  EXPECTED {\"ok\": false, \"error\": \"no-lease\"}"; fails=$((fails + 1)); }

LOG_GROUP=$(aws lambda get-function-configuration --function-name "$FN" --region "$REGION" --query LoggingConfig.LogGroup --output text)
INFO_LINES=0
for _ in 1 2 3 4 5 6 7 8 9 10 11 12; do  # CloudWatch Logs delivery takes seconds to a minute
  INFO_LINES=$(aws logs filter-log-events --log-group-name "$LOG_GROUP" --region "$REGION" --start-time "$PROBE_MS" --filter-pattern '"lease read"' --query 'length(events)' --output text | awk '{n += $1} END {print n + 0}')  # one count per page: sum
  [ "$INFO_LINES" != "0" ] && break
  sleep 10
done
echo "broker INFO lines from the probe in its log group: $INFO_LINES"
[ "$INFO_LINES" != "0" ] || { echo "  EXPECTED >= 1: the broker's INFO lines don't reach its log group (is LOG.setLevel(logging.INFO) deployed?)"; fails=$((fails + 1)); }
FILTERS=$(aws logs describe-metric-filters --log-group-name "$LOG_GROUP" --region "$REGION" --query 'length(metricFilters[?filterPattern==`"\"backstop rotated\""`])' --output text)
echo "metric filters counting \"backstop rotated\": $FILTERS"
[ "$FILTERS" = "1" ] || { echo "  EXPECTED 1"; fails=$((fails + 1)); }

RULE_STATE=$(aws events describe-rule --name "$RULE" --region "$REGION" --query '[State,ScheduleExpression]' --output text)
echo "backstop rule: $RULE_STATE"
[ "$RULE_STATE" = "$(printf 'ENABLED\tcron(30 18 * * ? *)')" ] || { echo "  EXPECTED ENABLED and cron(30 18 * * ? *)"; fails=$((fails + 1)); }
TARGETS=$(aws events list-targets-by-rule --rule "$RULE" --region "$REGION" \
  --query "Targets[].[Arn=='$FN_ARN', Input==null, InputPath==null, InputTransformer==null]" --output text)
echo "backstop targets (is the broker, no input): $TARGETS"
[ "$TARGETS" = "$(printf 'True\tTrue\tTrue\tTrue')" ] || { echo "  EXPECTED exactly one target, the broker, with no input"; fails=$((fails + 1)); }

[ "$fails" -eq 0 ] && echo "verify-qa-broker: all checks passed" || { echo "verify-qa-broker: $fails check(s) failed" >&2; exit 1; }
