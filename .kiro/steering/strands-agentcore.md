---
inclusion: always
---

# Strands Agents & AgentCore Conventions

## Documentation lookup

- Before writing or editing any Python code related to the Strands Agents SDK or AgentCore (agent setup, tools, session/memory managers, gateways, runtime), search the docs first using the `strands-agents` MCP tools (`search_docs`, `fetch_doc`) for Strands topics, and the `awslabs.aws-documentation-mcp-server` tools for AgentCore/Bedrock topics.
- Do not write Strands or AgentCore code from memory alone — confirm current patterns (constructor args, decorator signatures, session manager APIs) against the fetched docs, since these SDKs change frequently.

## Tool pattern

- Define agent tools using the Strands `@tool` decorator from `strands.tools` (or `strands_tools` for built-ins like `current_time`).
- Each custom tool function must have a docstring describing what it does — Strands uses this for tool selection.
- Keep tool functions small and focused on one operation (one lookup, one calculation, etc).

## Schema-first for AgentCore config

- `agentcore/agentcore.json` is the source of truth for agent/memory/gateway config. Don't hand-edit generated CDK output in `agentcore/cdk/` to change behavior.
- Check `agentcore/.llm-context/*.ts` for the current schema/types before editing `agentcore.json`.
- ALWAYS run `agentcore validate` after any edit to `agentcore.json`, before deploying.
- Runtime `envVars` in `agentcore.json` are arrays of `{ "name": "KEY", "value": "VALUE" }` objects, not a plain map:
  ```json
  "envVars": [{ "name": "KEY", "value": "VALUE" }]
  ```
- NEVER write `${SHELL_VARIABLE}` or `${PARAM}`-style placeholders into `agentcore.json`. The CLI does not expand environment variables in this file — placeholders propagate verbatim into the deployed CDK stack and the runtime IAM policy, producing `AccessDenied` errors at invoke time. Always resolve the value yourself first (e.g. run the relevant lookup CLI command to get the real memory ID, ARN, etc.) and write the literal resolved value into `agentcore.json`.

## Scope

- This is a workshop/demo project. Keep agent and tool code minimal and focused on demonstrating the concept being taught — avoid extra abstraction layers, config options, or error handling beyond what's needed to show the pattern working.
