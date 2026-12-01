import * as fs from 'fs';
import * as path from 'path';
import * as cdk from 'aws-cdk-lib';
import * as cognito from 'aws-cdk-lib/aws-cognito';
import { Template } from 'aws-cdk-lib/assertions';
import { cfg, synthApp } from './synth';
import { BACKSTOP_RULE, CI_AGENT_ROOT, LOCK_KEY, QA_BROKER_FUNCTION, QaBrokerStack } from '../lib/stacks/qa-broker-stack';

/* eslint-disable @typescript-eslint/no-explicit-any -- CloudFormation JSON */

const SPEC = JSON.parse(fs.readFileSync(path.join(CI_AGENT_ROOT, 'qa_reset_broker_spec.json'), 'utf8'));
const DEMO = 'token-monitor-demo/login-creds';

/**
 * Item 8: the broker's daily rotation backstop, and demo@'s secret as a synth-time refusal (C5).
 * The rule targets the broker itself with no input, so the native Scheduled Event (with its id) reaches backstop().
 */
describe('QaBrokerStack backstop (item 8)', () => {
  const { qaBroker } = synthApp();
  const t = Template.fromStack(qaBroker);
  const qb = cfg.qaBroker!;
  const brokerFnId = Object.entries(t.findResources('AWS::Lambda::Function'))
    .find(([, f]) => (f as any).Properties.FunctionName === QA_BROKER_FUNCTION)![0];

  it('C1: one ENABLED scheduled rule, the spec\'s cron, exactly one target = the broker, no input, no retries', () => {
    const rules = Object.values(t.findResources('AWS::Events::Rule')) as any[];
    expect(rules).toHaveLength(1);
    const r = rules[0].Properties;
    expect(r).toMatchObject({ Name: BACKSTOP_RULE, ScheduleExpression: SPEC.backstop.schedule, State: 'ENABLED' });
    expect(SPEC.backstop.schedule).toBe('cron(30 18 * * ? *)');
    expect(BACKSTOP_RULE).toBe('qa-login-reset-backstop');
    expect(r.Targets).toHaveLength(1);
    const tg = r.Targets[0];
    expect(tg.Arn).toEqual({ 'Fn::GetAtt': [brokerFnId, 'Arn'] });
    for (const k of ['Input', 'InputPath', 'InputTransformer']) expect(tg[k]).toBeUndefined(); // F3: no constant payload
    expect(tg.RetryPolicy?.MaximumRetryAttempts).toBe(0);
  });

  it('C2: the only invoke permission on the broker is EventBridge, from that rule', () => {
    const perms = (Object.values(t.findResources('AWS::Lambda::Permission')) as any[])
      .filter((p) => JSON.stringify(p.Properties.FunctionName).includes(brokerFnId));
    expect(perms).toHaveLength(1);
    expect(perms[0].Properties).toMatchObject({ Action: 'lambda:InvokeFunction', Principal: 'events.amazonaws.com' });
    const ruleId = Object.keys(t.findResources('AWS::Events::Rule'))[0];
    expect(perms[0].Properties.SourceArn).toEqual({ 'Fn::GetAtt': [ruleId, 'Arn'] });
  });

  it('C3: the broker may write and delete the lease key only, not the bucket, not /*, not /locks/*', () => {
    const mine = (Object.values(t.findResources('AWS::IAM::Policy')) as any[])
      .filter((p) => JSON.stringify(p.Properties.Roles).includes('BrokerRole'));
    const st = mine.flatMap((p) => p.Properties.PolicyDocument.Statement).find((s: any) => s.Sid === 'HoldTheLeaseForTheBackstop');
    expect([st.Action].flat().sort()).toEqual(['s3:DeleteObject', 's3:PutObject']);
    const res = JSON.stringify(st.Resource);
    expect(res).toContain(`:s3:::token-monitor-qa-reports-${cfg.account}/${LOCK_KEY}`);
    expect(res).not.toMatch(/\/\*|locks\/\*|reports-[0-9]+"$/);
  });

  it('C4: the tracked configs map no login to a protected secret, and admin is the qa-admin secret', () => {
    expect(SPEC.protectedSecretIds).toEqual([DEMO]);
    for (const f of ['ci.json', 'example.env.json']) {
      const c = JSON.parse(fs.readFileSync(path.join(__dirname, '..', 'lib', 'config', f), 'utf8'));
      for (const l of Object.values(c.qaBroker.logins) as any[]) expect(SPEC.protectedSecretIds).not.toContain(l.secretName);
      expect(c.qaBroker.logins.admin.secretName).toBe('token-monitor-demo/login-creds-qa-admin');
    }
  });

  it('C6: async invoke retries 0, and the two alarms go to the env\'s alert topic', () => {
    const cfgs = Object.values(t.findResources('AWS::Lambda::EventInvokeConfig')) as any[];
    expect(cfgs).toHaveLength(1);
    expect(cfgs[0].Properties).toMatchObject({ FunctionName: { Ref: brokerFnId }, MaximumRetryAttempts: 0 });
    const alarms = Object.values(t.findResources('AWS::CloudWatch::Alarm')) as any[];
    const byName = Object.fromEntries(alarms.map((a) => [a.Properties.AlarmName, a.Properties]));
    expect(Object.keys(byName).sort()).toEqual(['qa-login-reset-backstop-errors', 'qa-login-reset-backstop-stale']);
    const topic = `:sns:${cfg.region}:${cfg.account}:bedrock-security-alerts-${cfg.env}`;
    for (const a of Object.values(byName) as any[]) expect(JSON.stringify(a.AlarmActions)).toContain(topic);
    const err = byName['qa-login-reset-backstop-errors'];
    expect(err).toMatchObject({ MetricName: 'Errors', Namespace: 'AWS/Lambda', Period: 86400, Threshold: 1,
      ComparisonOperator: 'GreaterThanOrEqualToThreshold', TreatMissingData: 'notBreaching' });
    const stale = byName['qa-login-reset-backstop-stale'];
    expect(stale).toMatchObject({ Period: 86400, EvaluationPeriods: 3, Threshold: 1, ComparisonOperator: 'LessThanThreshold',
      TreatMissingData: 'breaching', Statistic: 'Sum' });
    const filters = Object.values(t.findResources('AWS::Logs::MetricFilter')) as any[];
    expect(filters).toHaveLength(1);
    expect(filters[0].Properties.FilterPattern).toBe('"backstop rotated"');
    const mt = filters[0].Properties.MetricTransformations[0];
    expect([mt.MetricNamespace, mt.MetricName]).toEqual([stale.Namespace, stale.MetricName]);
  });

  it('C7: the verify script checks the rule, the lease writes, and demo@\'s secret', () => {
    const sh = fs.readFileSync(path.join(__dirname, '..', '..', 'scripts', 'verify-qa-broker.sh'), 'utf8');
    const v = (name: string) => sh.match(new RegExp(`^${name}=(\\S+)`, 'm'))?.[1];
    expect([v('RULE'), v('DEMO_SECRET'), v('ADMIN_SECRET')]).toEqual([BACKSTOP_RULE, DEMO, qb.logins.admin.secretName]);
    expect(sh).toMatch(/simulate "\$BROKER_ROLE" s3:PutObject "arn:aws:s3:::\$BUCKET\/\$LOCK_KEY" allowed/);
    expect(sh).toMatch(/simulate "\$BROKER_ROLE" s3:DeleteObject "arn:aws:s3:::\$BUCKET\/\$LOCK_KEY" allowed/);
    expect(sh).toMatch(/simulate "\$BROKER_ROLE" s3:PutObject "arn:aws:s3:::\$BUCKET\/locks\/other\.json" implicitDeny/);
    expect(sh).toMatch(/simulate "\$BROKER_ROLE" secretsmanager:GetSecretValue "\$D_ARN" implicitDeny/);
    expect(sh).toMatch(/describe-rule --name "\$RULE"/);
    // The success line must REACH the log group, not only have a filter (live 2026-11-30: the broker logged 0 INFO
    // lines in 30 h, so BackstopRotated never fired). The no-lease probe logs "lease read: …" at INFO.
    expect(sh).toMatch(/PROBE_MS=/);
    expect(sh).toMatch(/filter-log-events[^\n]*--start-time "\$PROBE_MS"[^\n]*lease read/);
    expect(sh).toMatch(/describe-metric-filters[^\n]*backstop rotated/);
    // The CLI paginates filter-log-events and prints one count per page ("0 0 0"), which a string test reads as non-zero.
    expect(sh).toMatch(/lease read[^\n]*\| awk '\{n \+= \$1\} END \{print n \+ 0\}'/);
  });

  describe('C5: synth refuses a config that would let the broker reach a protected secret', () => {
    const build = (qaBroker: any, spec?: any) => {
      const app2 = new cdk.App({ context: { 'aws:cdk:bundling-stacks': [] } });
      const env = { account: cfg.account, region: cfg.region };
      const pool = new cdk.Stack(app2, 'P', { env });
      return () => new QaBrokerStack(app2, 'Q', { env, cfg: { ...cfg, qaBroker }, userPool: new cognito.UserPool(pool, 'U'), brokerSpec: spec });
    };
    const withAdmin = (secretName: string) => ({ ...qb, logins: { ...qb.logins, admin: { ...qb.logins.admin, secretName } } });

    it('a login whose secret is demo@\'s', () => expect(build(withAdmin(DEMO))).toThrow(/protected/));
    it('an extra login on demo@\'s secret', () =>
      expect(build({ ...qb, logins: { ...qb.logins, demo: { secretName: DEMO, username: 'demo' } } })).toThrow(/protected/));
    it('demo@\'s secret as an ARN', () =>
      expect(build(withAdmin(`arn:aws:secretsmanager:us-east-1:${cfg.account}:secret:${DEMO}-AbCdEf`))).toThrow(/plain secret name/));
    it('a wildcard that would match demo@\'s secret', () => {
      for (const w of ['token-monitor-demo/*', 'token-monitor-demo/login-cred?', 'token-monitor-demo/login-creds*'])
        expect(build(withAdmin(w))).toThrow(/plain secret name/);
    });
    it('a neverServe gap: the spec stops listing a protected secret in handoff.neverServe', () => {
      const gap = JSON.parse(JSON.stringify(SPEC));
      gap.handoff.neverServe = [];
      expect(build(qb, gap)).toThrow(/neverServe/);
    });
    it('a backstop that names a login the config lacks', () => {
      const { admin, ...onlyViewer } = qb.logins;
      void admin;
      expect(build({ ...qb, logins: onlyViewer })).toThrow(/backstop\.secrets/);
    });
    it('the real names pass, including the viewer secret (demo@\'s name + "-viewer", 6 characters)', () => {
      expect(build(qb)).not.toThrow();
      expect(qb.logins.viewer.secretName).toBe(`${DEMO}-viewer`);
    });
  });
});
