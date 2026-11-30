import * as fs from 'fs';
import * as path from 'path';
import * as cdk from 'aws-cdk-lib';
import * as cloudwatch from 'aws-cdk-lib/aws-cloudwatch';
import * as cwActions from 'aws-cdk-lib/aws-cloudwatch-actions';
import * as cognito from 'aws-cdk-lib/aws-cognito';
import * as events from 'aws-cdk-lib/aws-events';
import * as targets from 'aws-cdk-lib/aws-events-targets';
import * as iam from 'aws-cdk-lib/aws-iam';
import * as lambda from 'aws-cdk-lib/aws-lambda';
import * as logs from 'aws-cdk-lib/aws-logs';
import * as s3 from 'aws-cdk-lib/aws-s3';
import * as sns from 'aws-cdk-lib/aws-sns';
import { Construct } from 'constructs';
import { EnvConfig } from '../config';

/** The broker's code lives with the agents that call it (ci-agent/), not in backend/. */
export const CI_AGENT_ROOT = path.join(__dirname, '..', '..', '..', 'ci-agent');
/** Exactly what the Lambda ships: the broker, the lease module it reads the lease with, and their two specs. */
export const BROKER_FILES = ['qa_reset_broker.py', 'qa_reset_broker_spec.json', 'harness_lock.py', 'harness_lock_spec.json', 'handoff_store.py'];
/** B4: qa-login-fixture ships its handler, the shared handoff store, and the broker spec the store reads its limits from. */
export const FIXTURE_FILES = ['qa_login_fixture.py', 'handoff_store.py', 'qa_reset_broker_spec.json'];
export const QA_FIXTURE_FUNCTION = 'qa-login-fixture';
/** The name the UI QA workflow and qa_agent.py call (their default; QA_BROKER_FUNCTION overrides it). */
export const QA_BROKER_FUNCTION = 'qa-login-reset';
export const QA_BROKER_ROLE = 'qa-login-reset-role';
export const CI_INVOKE_POLICY = 'QaResetBrokerInvoke';
/** B4: where the login handoff objects go (qa_login_handoff_spec.json keyPattern), and their backstop expiry. */
export const HANDOFF_PREFIX = 'handoff/';

/** The lease key, read from the lock spec so the stack and the lock code cannot disagree. */
export const LOCK_KEY: string = JSON.parse(fs.readFileSync(path.join(CI_AGENT_ROOT, 'harness_lock_spec.json'), 'utf8')).key;
/** The broker's rules (protectedSecretIds, handoff.neverServe, backstop), read so the stack and the broker can't disagree. */
export const BROKER_SPEC = JSON.parse(fs.readFileSync(path.join(CI_AGENT_ROOT, 'qa_reset_broker_spec.json'), 'utf8'));
/** Item 8: the daily backstop rule (convergence 8a finds it with list-rule-names-by-target). */
export const BACKSTOP_RULE = 'qa-login-reset-backstop';
/** A secret name as IAM's `${name}-??????` needs it: no ARN, no wildcard. */
const PLAIN_SECRET_NAME = /^[A-Za-z0-9/_+=.@-]+$/;

/**
 * Item 8 (C5): refuse any config through which the broker could reach a protected secret (demo@'s). The grant is
 * `${secretName}-??????`, which matches a protected secret's ARN exactly when the name equals it, or when the name is an
 * ARN or a wildcard; so: plain names only, none of them protected, and the spec's neverServe must cover every
 * protected id. Also: the backstop rotates only logins this config has.
 */
export function checkProtectedSecrets(logins: Record<string, { secretName: string }>, spec: any = BROKER_SPEC): void {
  const protectedIds: string[] = spec.protectedSecretIds ?? [];
  if (protectedIds.length === 0) throw new Error('qa_reset_broker_spec.json protectedSecretIds is empty: demo@\'s secret must be listed');
  const neverServe: string[] = spec.handoff?.neverServe ?? [];
  const gap = protectedIds.filter((id) => !neverServe.includes(id));
  if (gap.length) throw new Error(`qa_reset_broker_spec.json handoff.neverServe misses protected secret(s): ${gap.join(', ')}`);
  for (const [name, l] of Object.entries(logins)) {
    if (!PLAIN_SECRET_NAME.test(l.secretName) || l.secretName.startsWith('arn:')) {
      throw new Error(`cfg.qaBroker.logins.${name}.secretName must be a plain secret name (no ARN, no wildcard): ${l.secretName}`);
    }
    if (protectedIds.includes(l.secretName)) {
      throw new Error(`cfg.qaBroker.logins.${name}.secretName is a protected secret (${l.secretName}): the broker never rotates or serves it`);
    }
  }
  const missing = (spec.backstop?.secrets ?? []).filter((n: string) => !(n in logins));
  if (missing.length) throw new Error(`qa_reset_broker_spec.json backstop.secrets names login(s) the config lacks: ${missing.join(', ')}`);
}

interface Props extends cdk.StackProps {
  cfg: EnvConfig;
  /** The dev app's pool (AuthStack). The broker resets passwords in this pool only. */
  userPool: cognito.IUserPool;
  /** Tests only: the spec the synth checks read (the Lambda always ships the real file). */
  brokerSpec?: any;
}

/**
 * The QA reset broker (feature-53): gives the two QA logins of the shared dev app a new password for every UI QA run.
 *
 * Its role (ci-agent/qa_reset_broker_spec.json has the rules):
 * - resets a password and signs a user out, in this pool only;
 * - reads and writes the two QA login secrets;
 * - reads the UI harness lease; writes and deletes it only for its own daily backstop (item 8), which takes the lease
 *   like any caller, then rotates viewer and admin. A rule fires it at the spec's schedule; two alarms watch it.
 * - never reaches a protected secret (demo@'s): synth refuses such a config (checkProtectedSecrets).
 *
 * The CI role that runs the UI QA workflow may invoke it, and has no Cognito or secret-write rights of its own.
 * The usernames come from the untracked env config (`qaBroker.logins`), never from a request.
 */
export class QaBrokerStack extends cdk.Stack {
  public readonly fn: lambda.Function;
  public readonly handoffBucket: s3.Bucket;

  constructor(scope: Construct, id: string, props: Props) {
    super(scope, id, props);
    const qb = props.cfg.qaBroker;
    if (!qb) throw new Error('QaBrokerStack needs cfg.qaBroker (see example.env.json)');
    const names = Object.keys(qb.logins);
    if (names.length === 0) throw new Error('cfg.qaBroker.logins is empty: the broker would have nothing to rotate');
    for (const [name, l] of Object.entries(qb.logins)) {
      if (!l.secretName || !l.username) throw new Error(`cfg.qaBroker.logins.${name} needs secretName and username`);
    }
    checkProtectedSecrets(qb.logins, props.brokerSpec ?? BROKER_SPEC);
    // B4: the browser fetches the handoff cross-origin, so the bucket's CORS names the app's exact origins.
    const origins = qb.handoffOrigins;
    if (!Array.isArray(origins) || origins.length === 0 || origins.some((o) => !/^https:\/\/[a-z0-9.-]+(:\d+)?$/.test(o))) {
      throw new Error('cfg.qaBroker.handoffOrigins must list the app origins as https://host, with no wildcard');
    }
    const bucket = qb.lockBucketName ?? `token-monitor-qa-reports-${props.cfg.account}`;
    // A secret's ARN ends in a random 6-character suffix; `-??????` matches exactly that, and no longer name.
    const secretArns = Object.values(qb.logins).map((l) =>
      `arn:${cdk.Aws.PARTITION}:secretsmanager:${this.region}:${this.account}:secret:${l.secretName}-??????`);

    const role = new iam.Role(this, 'BrokerRole', {
      roleName: QA_BROKER_ROLE,
      description: 'feature-53 QA reset broker',
      assumedBy: new iam.ServicePrincipal('lambda.amazonaws.com', { conditions: { StringEquals: { 'aws:SourceAccount': this.account } } }),
    });
    role.addToPolicy(new iam.PolicyStatement({
      sid: 'ResetOnlyInThisPool',
      actions: ['cognito-idp:AdminSetUserPassword', 'cognito-idp:AdminUserGlobalSignOut'],
      resources: [props.userPool.userPoolArn],
    }));
    role.addToPolicy(new iam.PolicyStatement({
      sid: 'TheQaLoginSecrets',
      actions: ['secretsmanager:GetSecretValue', 'secretsmanager:PutSecretValue', 'secretsmanager:UpdateSecretVersionStage'],
      resources: secretArns,
    }));
    role.addToPolicy(new iam.PolicyStatement({
      sid: 'ReadTheLease',
      actions: ['s3:GetObject'],
      resources: [`arn:${cdk.Aws.PARTITION}:s3:::${bucket}/${LOCK_KEY}`],
    }));
    // Item 8: the backstop acquires (IfNoneMatch / IfMatch) and releases (IfMatch) the lease itself. The lease key only.
    role.addToPolicy(new iam.PolicyStatement({
      sid: 'HoldTheLeaseForTheBackstop',
      actions: ['s3:PutObject', 's3:DeleteObject'],
      resources: [`arn:${cdk.Aws.PARTITION}:s3:::${bucket}/${LOCK_KEY}`],
    }));

    // B4: the login handoff bucket. One small object per pass, read once by a presigned GET within 300 s and deleted
    // by the run; the 1-day expiry is the backstop. No public access, TLS only, no versioning (no old copies).
    this.handoffBucket = new s3.Bucket(this, 'HandoffBucket', {
      bucketName: qb.handoffBucketName ?? `tums-qa-handoff-${props.cfg.account}`,
      blockPublicAccess: s3.BlockPublicAccess.BLOCK_ALL,
      encryption: s3.BucketEncryption.S3_MANAGED,
      enforceSSL: true,
      versioned: false,
      cors: [{ allowedMethods: [s3.HttpMethods.GET], allowedOrigins: [...origins], maxAge: 60 }],
      lifecycleRules: [{ prefix: HANDOFF_PREFIX, expiration: cdk.Duration.days(1) }],
      removalPolicy: cdk.RemovalPolicy.DESTROY,
    });

    // B4 option B: the broker writes each handoff, signs its presigned GET (so it needs GetObject itself), and
    // deletes it on release-handoff. handoff/* only, in its own bucket.
    role.addToPolicy(new iam.PolicyStatement({
      sid: 'TheHandoffObjects',
      actions: ['s3:PutObject', 's3:PutObjectTagging', 's3:GetObject', 's3:GetObjectTagging', 's3:DeleteObject'],
      resources: [this.handoffBucket.arnForObjects(`${HANDOFF_PREFIX}*`)],
    }));

    const logGroup = new logs.LogGroup(this, 'BrokerLogs', { retention: logs.RetentionDays.THREE_MONTHS, removalPolicy: cdk.RemovalPolicy.DESTROY });
    logGroup.grantWrite(role);

    this.fn = new lambda.Function(this, 'Broker', {
      functionName: QA_BROKER_FUNCTION,
      description: 'feature-53: per-run passwords for the QA logins; rotates only for the holder of the UI harness lease (item 8: and a daily backstop)',
      runtime: lambda.Runtime.PYTHON_3_12,
      handler: 'qa_reset_broker.lambda_handler',
      // Everything in ci-agent/ is excluded except the four files the handler imports or reads.
      code: lambda.Code.fromAsset(CI_AGENT_ROOT, { exclude: ['*', '.*', ...BROKER_FILES.map((f) => `!${f}`)] }),
      role,
      timeout: cdk.Duration.seconds(30),
      memorySize: 256,
      logGroup,
      environment: {
        // From the pool ARN (arn:...:userpool/<id>): AuthStack already exports the ARN, and importing its Ref too would
        // add an export, which would mean redeploying AuthStack before this stack.
        QA_BROKER_USER_POOL_ID: cdk.Fn.select(1, cdk.Fn.split('/', props.userPool.userPoolArn)),
        QA_BROKER_LOCK_BUCKET: bucket,
        QA_BROKER_HANDOFF_BUCKET: this.handoffBucket.bucketName,
        QA_BROKER_SECRET_MAP: JSON.stringify(Object.fromEntries(Object.entries(qb.logins).map(
          ([name, l]) => [name, { secretId: l.secretName, username: l.username }]))),
      },
    });

    // Item 8: the daily backstop. The rule sends the native Scheduled Event (no input, so its id reaches backstop()).
    // No retries anywhere: a failure alarms once instead of rotating three times.
    const spec = BROKER_SPEC;
    new events.Rule(this, 'BackstopSchedule', {
      ruleName: BACKSTOP_RULE,
      description: 'item 8: daily rotation of the QA logins when no UI harness lease is held',
      schedule: events.Schedule.expression(spec.backstop.schedule),
      enabled: true,
      targets: [new targets.LambdaFunction(this.fn, { retryAttempts: 0 })],
    });
    this.fn.configureAsyncInvoke({ retryAttempts: 0 });
    const alerts = sns.Topic.fromTopicArn(this, 'Alerts',
      `arn:${cdk.Aws.PARTITION}:sns:${this.region}:${this.account}:bedrock-security-alerts-${props.cfg.env}`);
    new cloudwatch.Alarm(this, 'BackstopErrors', {
      alarmName: `${BACKSTOP_RULE}-errors`,
      alarmDescription: 'qa-login-reset failed (a backstop that did not rotate both logins, or any unhandled broker error)',
      metric: this.fn.metricErrors({ period: cdk.Duration.days(1), statistic: 'Sum' }),
      threshold: 1, evaluationPeriods: 1,
      comparisonOperator: cloudwatch.ComparisonOperator.GREATER_THAN_OR_EQUAL_TO_THRESHOLD,
      treatMissingData: cloudwatch.TreatMissingData.NOT_BREACHING,
    }).addAlarmAction(new cwActions.SnsAction(alerts));
    const rotated = new logs.MetricFilter(this, 'BackstopRotated', {
      logGroup, filterPattern: logs.FilterPattern.literal('"backstop rotated"'),
      metricNamespace: 'TUMS/QaBroker', metricName: 'BackstopRotated', metricValue: '1',
    });
    new cloudwatch.Alarm(this, 'BackstopStale', {
      alarmName: `${BACKSTOP_RULE}-stale`,
      alarmDescription: 'no backstop rotation in 3 days (rule disabled, or skipped every night by a held lease)',
      metric: rotated.metric({ period: cdk.Duration.days(1), statistic: 'Sum' }),
      threshold: 1, evaluationPeriods: 3,
      comparisonOperator: cloudwatch.ComparisonOperator.LESS_THAN_THRESHOLD,
      treatMissingData: cloudwatch.TreatMissingData.BREACHING,
    }).addAlarmAction(new cwActions.SnsAction(alerts));

    // The CI role is created outside this app (GitHub OIDC). Attach one named policy to it: invoke this function.
    const ciRole = iam.Role.fromRoleName(this, 'CiRole', qb.ciRoleName);
    new iam.Policy(this, 'CiInvokeBroker', {
      policyName: CI_INVOKE_POLICY,
      roles: [ciRole],
      statements: [new iam.PolicyStatement({ sid: 'InvokeTheResetBroker', actions: ['lambda:InvokeFunction'], resources: [this.fn.functionArn] })],
    });

    // B4: qa-login-fixture. Named, non-secret fixtures for eval_runner's golden tests, through the same handoff shape.
    // Its role has no Secrets Manager and no Cognito grant; it checks no lease. Invocation: named principals only.
    if (qb.fixtures) {
      for (const [name, f] of Object.entries(qb.fixtures)) {
        if (!name || !f || Object.keys(f).sort().join(',') !== 'email,password' || !f.email || !f.password) {
          throw new Error(`cfg.qaBroker.fixtures.${name} must be exactly {email, password}, non-empty`);
        }
      }
      for (const p of qb.fixtureInvokers ?? []) {
        if (!/^arn:aws:iam::\d{12}:(role|user)\/[A-Za-z0-9+=,.@_\/-]+$/.test(p)) {
          throw new Error(`cfg.qaBroker.fixtureInvokers must be IAM role or user ARNs, no wildcard: ${p}`);
        }
      }
      const fxRole = new iam.Role(this, 'FixtureRole', {
        description: 'B4 qa-login-fixture: writes named non-secret fixtures to the handoff bucket',
        assumedBy: new iam.ServicePrincipal('lambda.amazonaws.com', { conditions: { StringEquals: { 'aws:SourceAccount': this.account } } }),
      });
      fxRole.addToPolicy(new iam.PolicyStatement({
        sid: 'TheHandoffObjects',
        actions: ['s3:PutObject', 's3:PutObjectTagging', 's3:GetObject', 's3:GetObjectTagging', 's3:DeleteObject'],
        resources: [this.handoffBucket.arnForObjects(`${HANDOFF_PREFIX}*`)],
      }));
      const fxLogs = new logs.LogGroup(this, 'FixtureLogs', { retention: logs.RetentionDays.THREE_MONTHS, removalPolicy: cdk.RemovalPolicy.DESTROY });
      fxLogs.grantWrite(fxRole);
      const fixtureFn = new lambda.Function(this, 'Fixture', {
        functionName: QA_FIXTURE_FUNCTION,
        description: 'B4: named, non-secret sign-in fixtures for eval_runner, via the login handoff',
        runtime: lambda.Runtime.PYTHON_3_12,
        handler: 'qa_login_fixture.lambda_handler',
        code: lambda.Code.fromAsset(CI_AGENT_ROOT, { exclude: ['*', '.*', ...FIXTURE_FILES.map((f) => `!${f}`)] }),
        role: fxRole,
        timeout: cdk.Duration.seconds(15),
        memorySize: 128,
        logGroup: fxLogs,
        environment: { QA_FIXTURE_BUCKET: this.handoffBucket.bucketName, QA_FIXTURES: JSON.stringify(qb.fixtures) },
      });
      (qb.fixtureInvokers ?? []).forEach((principal, i) => fixtureFn.addPermission(`FixtureInvoker${i}`, {
        principal: new iam.ArnPrincipal(principal), action: 'lambda:InvokeFunction',
      }));
    }

    new cdk.CfnOutput(this, 'BrokerFunctionName', { value: this.fn.functionName });
    new cdk.CfnOutput(this, 'HandoffBucketName', { value: this.handoffBucket.bucketName });
  }
}
