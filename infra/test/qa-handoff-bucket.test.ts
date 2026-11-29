import * as cdk from 'aws-cdk-lib';
import * as cognito from 'aws-cdk-lib/aws-cognito';
import { Template } from 'aws-cdk-lib/assertions';
import { cfg, synthApp } from './synth';
import { HANDOFF_PREFIX, QaBrokerStack } from '../lib/stacks/qa-broker-stack';

/* eslint-disable @typescript-eslint/no-explicit-any -- CloudFormation JSON */

/**
 * B4 (qa-login-handoff): the bucket the QA login is handed to the browser through. It holds one small object per pass
 * for at most a few minutes; a presigned GET is the only way in. Proposal test 5 (the bucket half).
 */
describe('QA login handoff bucket (B4)', () => {
  const { qaBroker } = synthApp();
  const t = Template.fromStack(qaBroker);
  const buckets = () => Object.entries(t.findResources('AWS::S3::Bucket')) as Array<[string, { Properties: any }]>;

  it('is one bucket with every public access block on, S3-managed encryption, and a 1-day expiry on the handoff prefix', () => {
    expect(buckets()).toHaveLength(1);
    const p = buckets()[0][1].Properties;
    expect(p.PublicAccessBlockConfiguration).toEqual({
      BlockPublicAcls: true, BlockPublicPolicy: true, IgnorePublicAcls: true, RestrictPublicBuckets: true,
    });
    expect(p.BucketEncryption.ServerSideEncryptionConfiguration).toEqual([
      { ServerSideEncryptionByDefault: { SSEAlgorithm: 'AES256' } },
    ]);
    expect(p.LifecycleConfiguration.Rules).toEqual([
      expect.objectContaining({ Status: 'Enabled', ExpirationInDays: 1, Prefix: HANDOFF_PREFIX }),
    ]);
    expect(HANDOFF_PREFIX).toBe('handoff/');
    expect(p.VersioningConfiguration).toBeUndefined(); // no old versions of a login to outlive the expiry
  });

  it('allows CORS GET from the configured app origins only, never *', () => {
    const p = buckets()[0][1].Properties;
    expect(p.CorsConfiguration.CorsRules).toEqual([
      expect.objectContaining({ AllowedMethods: ['GET'], AllowedOrigins: cfg.qaBroker!.handoffOrigins }),
    ]);
    expect(JSON.stringify(p.CorsConfiguration)).not.toContain('*');
    expect(cfg.qaBroker!.handoffOrigins.length).toBeGreaterThan(0);
  });

  it('denies any request that is not over TLS', () => {
    const policy = Object.values(t.findResources('AWS::S3::BucketPolicy'))[0] as any;
    const deny = policy.Properties.PolicyDocument.Statement.find((s: any) => s.Effect === 'Deny');
    expect(deny).toMatchObject({ Action: 's3:*', Condition: { Bool: { 'aws:SecureTransport': 'false' } } });
  });

  it('refuses to synthesise without origins, or with a wildcard origin', () => {
    for (const bad of [undefined, [], ['*'], ['https://*.example.test'], ['http://dev.example.test']]) {
      const app = new cdk.App();
      const auth = new cdk.Stack(app, 'Auth', { env: { account: cfg.account, region: cfg.region } });
      const pool = new cognito.UserPool(auth, 'P');
      const qb = { ...cfg.qaBroker!, handoffOrigins: bad as any };
      expect(() => new QaBrokerStack(app, `Q${Math.random().toString(36).slice(2, 8)}`, {
        cfg: { ...cfg, qaBroker: qb }, userPool: pool, env: { account: cfg.account, region: cfg.region },
      })).toThrow(/handoffOrigins/);
    }
  });
});
