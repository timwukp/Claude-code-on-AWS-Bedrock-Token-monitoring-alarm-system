/**
 * Environment configuration contract for the Token Usage Monitoring System.
 *
 * Everything customer-/environment-specific lives in a JSON file under this directory
 * (e.g. dev.json) so the same CDK code deploys to any AWS account with no code changes.
 */
export interface EnvConfig {
  /** Logical environment name, e.g. "dev" | "staging" | "prod". */
  readonly env: string;
  /** Target AWS account ID. */
  readonly account: string;
  /** Target AWS Region, e.g. "ap-southeast-1". */
  readonly region: string;

  /** Raw Bedrock invocation logs land here; key prefix is appended by Bedrock. */
  readonly logBucketName: string;
  /** Curated Parquet layer produced by the Fargate ETL. */
  readonly curatedBucketName: string;
  /** Days to retain raw logs before lifecycle expiry (audit policy dependent). */
  readonly rawLogRetentionDays: number;

  /** Cognito + frontend. */
  readonly frontend: {
    /** Optional custom domain; if omitted, the CloudFront domain is used. */
    readonly domainName?: string;
    /** ACM certificate ARN (us-east-1) for the custom domain, if any. */
    readonly certificateArn?: string;
    /**
     * Enforce the Content-Security-Policy (true) or send it as Content-Security-Policy-Report-Only (false,
     * default) so a missing origin shows up in the browser console instead of a blank page. Flip to true
     * after one clean round on the environment (feature-47).
     */
    readonly cspEnforce?: boolean;
  };

  /** API options. */
  readonly api?: {
    /**
     * Allowed CORS origins for the API. In production set this to your dashboard origin(s)
     * (the CloudFront domain or custom domain). If omitted/empty, CORS falls back to "*"
     * (convenient for demo, NOT recommended for production).
     */
    readonly allowedOrigins?: string[];
  };

  /** Cost governance. */
  readonly governance: {
    /** Monthly Bedrock budget in USD. */
    readonly monthlyBudgetUsd: number;
    /** Absolute $ anomaly impact threshold for an immediate alert. */
    readonly anomalyImpactUsd: number;
    /** Email recipients for budget/anomaly summaries. */
    readonly alertEmails: string[];
  };

  /**
   * Auto-containment switch. Defaults to false (notify-only) per the Well-Architected
   * Security pillar — opt in deliberately and per tenant.
   */
  readonly enableAutoContainment: boolean;

  /**
   * Optional hard-stop enforcement config. When `budgetActionThresholdPct` is set (and
   * `enableAutoContainment` is true), a Budget Action applies a restrictive IAM policy at that
   * percent of the monthly budget. `budgetActionRoleArns` lists the role(s) the deny policy is
   * attached to — point these at scoped/test roles, NOT your admin identity, to avoid lockout.
   */
  readonly enforcement?: {
    readonly budgetActionThresholdPct?: number;
    /** Roles the deny policy may be attached to (Budget Action and auto-containment targets). Never your admin. */
    readonly budgetActionRoleArns?: string[];
    /** Principals auto-containment must never touch (admins, operators). Role or session ARNs (feature-49). */
    readonly neverContainArns?: string[];
    /** AccessDenied events from one principal inside `containmentWindowMinutes` before it is contained (default 3). */
    readonly containmentMinEvents?: number;
    readonly containmentWindowMinutes?: number;
  };

  /**
   * DORA metrics dashboard (per-repo delivery performance for human + AI-assisted repos).
   * `seedRepos` are registered on the collector's first run only; admins manage the list
   * afterwards from the dashboard. The GitHub token is read from Secrets Manager — the Dora
   * stack creates the secret with a placeholder and an operator pastes a fine-grained,
   * read-only PAT into it (never committed).
   */
  readonly dora?: {
    /** "owner/name" repos to track initially. */
    readonly seedRepos?: string[];
    /** Secrets Manager secret name holding the GitHub PAT. Default: token-monitor-demo/github-token */
    readonly githubTokenSecretName?: string;
    /** Collector schedule in hours. Default: 6 */
    readonly scheduleHours?: number;
    /** How far back to backfill merged PRs when a repo is first registered. Default: 180 */
    readonly backfillDays?: number;
  };

  /**
   * Project cost attribution (#13). Per seed project × model, CDK creates a tagged
   * application inference profile (tag project=<id>) — the IAM-enforceable, zero-client-effort
   * unit of cost attribution. The runtime registry (tums-tenants) is seeded from this list on
   * first use only; admins manage projects from the dashboard afterwards.
   */
  readonly projects?: {
    readonly seedProjects?: {
      /** Slug: ^[a-z0-9][a-z0-9-]{1,63}$ */
      readonly id: string;
      readonly name: string;
      readonly costCenter?: string;
      /** "owner/name" GitHub repos joined to the DORA registry. */
      readonly repos?: string[];
      /** Full cross-region inference-profile ids to wrap, e.g. "us.anthropic.claude-sonnet-4-6". */
      readonly models?: string[];
    }[];
    /**
     * Opt-in enforcement: create the "project profiles only" managed policy + a pilot test
     * role (attached to nothing else). Off by default (Security pillar: enforcement is a
     * deliberate step, like enableAutoContainment).
     */
    readonly enforcementPolicy?: boolean;
    /**
     * Runaway-spend guard (#14): flag any single request whose estimated cost exceeds this,
     * onto the Anomalies feed (a signal, never a gate). Default: 50. Set 0 to disable.
     */
    readonly runawayRequestUsd?: number;
  };

  /**
   * Lakehouse (bronze/silver/gold on S3 Tables). `smusDomainId` / `smusProjectId` identify the
   * SageMaker Unified Studio project the silver/gold assets are registered into; `ownerPrincipalArn`
   * is the only human principal Lake Formation lets read bronze (it holds prompt bodies).
   * `enableTransactionSearch` creates the X-Ray Transaction Search config (default false — the dev
   * account already has it enabled outside CDK; turning it on twice is harmless but noisy).
   */
  readonly lakehouse?: {
    readonly smusDomainId: string;
    readonly smusProjectId: string;
    readonly ownerPrincipalArn: string;
    readonly enableTransactionSearch?: boolean;
    /** Glue zero-ETL mirrors of the DORA and registry tables (default off; see LakehouseStack). */
    readonly enableZeroEtl?: boolean;
    /** Register the silver namespace as a DataZone/SMUS data source in the project (default off until proven on dev). */
    readonly enableSmusPublish?: boolean;
  };
  readonly logging?: {
    /** Create the CloudTrail trail + bucket (default true). Set false in accounts that already run an organisation trail. */
    readonly createTrail?: boolean;
  };
  /**
   * The QA reset broker (feature-53, QaBrokerStack): a new password for each QA login on every UI QA run. Omit it and
   * the stack is not synthesised. Keep the real usernames in your untracked env file, not in example.env.json.
   */
  readonly qaBroker?: {
    /** The role the UI QA workflow assumes (GitHub OIDC); it gets lambda:InvokeFunction on the broker, nothing else. */
    readonly ciRoleName: string;
    /** The bucket that holds the UI harness lease. Default: token-monitor-qa-reports-<account>. */
    readonly lockBucketName?: string;
    /** Request name (what the workflow passes, e.g. "viewer") -> the secret it rotates and the Cognito username. */
    readonly logins: Record<string, { readonly secretName: string; readonly username: string }>;
    /** B4: the app origins (https://host, no wildcard) the browser fetches the login handoff from (bucket CORS). */
    readonly handoffOrigins: readonly string[];
    /** B4: the handoff bucket's name. Default: tums-qa-handoff-<account>. */
    readonly handoffBucketName?: string;
    /** B4: qa-login-fixture's NAMED, non-secret sign-in objects for eval_runner (e.g. the demo page's public login,
     *  a deliberately wrong one). Exactly {email, password} each. None: no fixture function is deployed. */
    readonly fixtures?: Record<string, { readonly email: string; readonly password: string }>;
    /** B4: the principals (IAM ARNs) that may invoke qa-login-fixture. Empty by default: nobody, until the owner names them. */
    readonly fixtureInvokers?: readonly string[];
  };
}
