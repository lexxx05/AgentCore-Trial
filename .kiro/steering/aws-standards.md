---
inclusion: always
---

# AWS Standards

This project is a Returns & Refunds assistant built with the Strands Agents SDK and deployed via the AgentCore CLI.

## Documentation lookup

- Before writing or modifying any code that touches AWS services (Bedrock, AgentCore, Lambda, DynamoDB, IAM, Cognito, etc.), use the `awslabs.aws-documentation-mcp-server` MCP tools (`search_documentation`, `read_documentation`) to confirm current APIs, parameters, and behavior.
- Do not rely on internal/trained knowledge for AWS service details — it can be stale. Always verify against the MCP documentation tools first, even if you're confident.
- If a doc lookup contradicts what's already in the code, flag the discrepancy before changing anything.

## Region

- All AWS operations (SDK calls, CLI commands, CDK/CloudFormation resources, boto3 clients) target `us-west-2` unless the user explicitly says otherwise.
- Never hardcode a different region or fall back to a default region silently.

## AWS CLI usage

- Every AWS CLI command run from a terminal must include `--no-cli-pager`.
- Example: `aws dynamodb query --table-name workshop-orders --region us-west-2 --no-cli-pager`

## General AWS best practices

- Follow least-privilege IAM: scope policies to specific resources (ARNs) and actions, never use `*` unless there's no alternative.
- Never hardcode credentials, secrets, or access keys in code — use environment variables, `.env.local` (gitignored), or AWS-native secret storage.
- Use boto3 clients/resources with explicit region configuration rather than relying on ambient defaults.
- Prefer AWS-managed services and official SDKs/CLIs over reimplementing functionality.
