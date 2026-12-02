# Security Policy

## Reporting a vulnerability

Report vulnerabilities privately through GitHub private vulnerability reporting:

1. Open the repository's [**Security**](https://github.com/fullsend-ai/jira-gateway/security) tab.
2. Select **Advisories** in the left sidebar.
3. Select **Report a vulnerability**.
4. Describe the issue, the request that shows it and the impact, then submit.

This creates a private advisory that only the maintainers can see.

Maintainers: this flow works only while **Private vulnerability reporting** is enabled under the
repository's **Settings > Code security**.

**Do not** open a public issue, pull request or discussion about a vulnerability. Wait until
a fix is released and the advisory is published.

## What is in scope

The gateway verifies a CI OIDC token, checks the call against a grant and a fixed allowlist,
and forwards it to Jira Cloud with a credential only the gateway holds. Report anything that
breaks that boundary, for example:

- A token the gateway should reject is accepted: wrong issuer, audience or signature,
  expired, or with repository claims that no grant names.
- A call reaches Jira although the allowlist or the caller's grant should deny it, or
  reaches a project or issue outside the grant.
- The caller's token is forwarded upstream, or the gateway's OAuth credential appears in a
  response, a log line or an error.
- Any request writes a Jira project property, where grants are stored.
- Grant property contents or other secrets appear in logs.
- A JQL query, path or body that the parser accepts but that escapes the policy.
- A response field that should be stripped or filtered reaches the caller.
- A crash or resource exhaustion that one caller can trigger.

Out of scope: vulnerabilities in Jira Cloud or the CI provider's OIDC issuer, and deployments
whose configuration was changed to allow more than the defaults.
