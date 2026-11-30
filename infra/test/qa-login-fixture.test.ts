import * as fs from 'fs';
import * as path from 'path';
import * as cdk from 'aws-cdk-lib';
import * as cognito from 'aws-cdk-lib/aws-cognito';
import { Template } from 'aws-cdk-lib/assertions';
import { cfg, synthApp } from './synth';
import { FIXTURE_FILES, QA_FIXTURE_FUNCTION, QaBrokerStack } from '../lib/stacks/qa-broker-stack';

/* eslint-disable @typescript-eslint/no-explicit-any -- CloudFormation JSON */

/**
 * B4: qa-login-fixture serves eval_runner's named, non-secret sign-in objects through the same handoff bucket. It must
 * never be able to read a secret or touch Cognito, and nobody may invoke it until the owner names principals.
 */
describe('qa-login-fixture (B4)', () => {
  const { app, qaBroker } = synthApp();
  const t = Template.fromStack(qaBroker);
  const fn = () => Object.values(t.findResources('AWS::Lambda::Function')).find((f: any) => f.Properties.FunctionName === QA_FIXTURE_FUNCTION) as any;

  it('is a python3.12 function on the handoff bucket with the configured fixtures', () => {
    expect(fn().Properties).toMatchObject({ Runtime: 'python3.12', Handler: 'qa_login_fixture.lambda_handler' });
    const env = fn().Properties.Environment.Variables;
    expect(Object.keys(env).sort()).toEqual(['QA_FIXTURES', 'QA_FIXTURE_BUCKET']);
    expect(env.QA_FIXTURE_BUCKET).toEqual({ Ref: Object.keys(t.findResources('AWS::S3::Bucket'))[0] });
    expect(JSON.parse(env.QA_FIXTURES)).toEqual(cfg.qaBroker!.fixtures);
  });

  it('its role can only put, read, tag and delete handoff objects (no secret, no Cognito)', () => {
    const roleRef = fn().Properties.Role['Fn::GetAtt'][0];
    const mine = (Object.values(t.findResources('AWS::IAM::Policy')) as any[]).filter((p) => JSON.stringify(p.Properties.Roles).includes(roleRef));
    expect(mine).toHaveLength(1);
    const st = mine[0].Properties.PolicyDocument.Statement as any[];
    const all = JSON.stringify(st);
    expect(all).not.toMatch(/secretsmanager|cognito/i);
    const s3st = st.find((x) => x.Sid === 'TheHandoffObjects');
    expect([s3st.Action].flat().sort()).toEqual(['s3:DeleteObject', 's3:GetObject', 's3:GetObjectTagging', 's3:PutObject', 's3:PutObjectTagging']);
    expect(JSON.stringify(s3st.Resource)).toMatch(/HandoffBucket.*\/handoff\/\*/);
    expect((t.findResources('AWS::IAM::Role')[roleRef] as any).Properties.ManagedPolicyArns).toBeUndefined();
  });

  it('nobody may invoke it by default: no resource policy until the owner names principals', () => {
    expect(cfg.qaBroker!.fixtureInvokers ?? []).toEqual([]);
    // item 8: the broker has its own EventBridge permission; none may name the fixture function
    const onFixture = (Object.values(t.findResources('AWS::Lambda::Permission')) as any[])
      .filter((p) => JSON.stringify(p.Properties.FunctionName).includes('Fixture'));
    expect(onFixture).toHaveLength(0);
  });

  const build = (extra: any) => {
    const app2 = new cdk.App({ context: { 'aws:cdk:bundling-stacks': [] } });
    const env = { account: cfg.account, region: cfg.region };
    const pool = new cdk.Stack(app2, 'P', { env });
    return () => new QaBrokerStack(app2, 'Q', { env, cfg: { ...cfg, qaBroker: { ...cfg.qaBroker!, ...extra } }, userPool: new cognito.UserPool(pool, 'U') });
  };

  it('names exactly the configured principals, and refuses a wildcard', () => {
    const principal = `arn:aws:iam::${cfg.account}:role/OwnerEvalOperator`;
    const t2 = Template.fromStack(build({ fixtureInvokers: [principal] })());
    const perms = (Object.values(t2.findResources('AWS::Lambda::Permission')) as any[])
      .filter((p) => p.Properties.Principal !== 'events.amazonaws.com'); // item 8: the broker's backstop rule
    expect(perms).toHaveLength(1);
    expect(perms[0].Properties).toMatchObject({ Action: 'lambda:InvokeFunction', Principal: principal });
    expect(JSON.stringify(perms[0].Properties.FunctionName)).toMatch(/Fixture/);
    for (const bad of [['*'], ['arn:aws:iam::*:root'], ['']]) expect(build({ fixtureInvokers: bad })).toThrow(/fixtureInvokers/);
  });

  it('refuses a fixture that is not exactly {email, password}', () => {
    expect(build({ fixtures: { x: { email: 'a' } } })).toThrow(/fixtures/);
    expect(build({ fixtures: { x: { email: 'a', password: 'b', extra: 'c' } } })).toThrow(/fixtures/);
  });

  it('ships exactly the fixture handler, the shared store and the broker spec it reads', () => {
    const asm = app.synth();
    const manifest = JSON.parse(fs.readFileSync(path.join(asm.directory, `${qaBroker.artifactId}.assets.json`), 'utf8'));
    const asset = manifest.files[fn().Properties.Code.S3Key.replace(/\.zip$/, '')];
    const files = fs.readdirSync(path.join(asm.directory, asset.source.path)).sort();
    expect(files).toEqual([...FIXTURE_FILES].sort());
    expect([...FIXTURE_FILES].sort()).toEqual(['handoff_store.py', 'qa_login_fixture.py', 'qa_reset_broker_spec.json']);
  });
});
