"""AgentCore Gateway Lambda target for return policy retrieval.

Backs a single gateway tool, policy_retrieval, that semantically searches a
Bedrock Knowledge Base for return policy information, optionally filtered by
country.
"""

from typing import Any

import boto3

# Pin the region explicitly rather than relying on the Lambda's ambient
# AWS_REGION, per workshop convention (all AWS operations target us-west-2).
REGION = "us-west-2"

ssm_client = boto3.client("ssm", region_name=REGION)
bedrock_agent_runtime = boto3.client("bedrock-agent-runtime", region_name=REGION)

# The Knowledge Base ID is looked up once per cold start (not hardcoded),
# since the workshop provisions it separately and stores the ID in SSM.
_KNOWLEDGE_BASE_ID = None


def _get_knowledge_base_id() -> str:
    global _KNOWLEDGE_BASE_ID
    if _KNOWLEDGE_BASE_ID is None:
        parameter = ssm_client.get_parameter(Name="/app/workshop/kb/knowledge-base-id")
        _KNOWLEDGE_BASE_ID = parameter["Parameter"]["Value"]
    return _KNOWLEDGE_BASE_ID


def policy_retrieval(event: dict) -> dict:
    """Semantically search the return-policy Knowledge Base for a query, optionally scoped to a country."""
    query = event.get("query")
    if not query:
        return {"error": "query is required"}

    retrieval_configuration = {"vectorSearchConfiguration": {"numberOfResults": 5}}

    # Country metadata disambiguates otherwise-similar policy documents (the
    # KB holds US/UK/IN policies with overlapping wording), so apply an exact
    # filter whenever the caller supplies one.
    country = event.get("country")
    if country:
        retrieval_configuration["vectorSearchConfiguration"]["filter"] = {
            "equals": {"key": "country", "value": country}
        }

    response = bedrock_agent_runtime.retrieve(
        knowledgeBaseId=_get_knowledge_base_id(),
        retrievalQuery={"text": query},
        retrievalConfiguration=retrieval_configuration,
    )

    excerpts = [
        {
            "text": result["content"]["text"],
            "score": result.get("score"),
            "country": result.get("metadata", {}).get("country"),
        }
        for result in response.get("retrievalResults", [])
    ]
    return {"policy_excerpts": excerpts}


def lambda_handler(event: dict, context: Any) -> dict:
    """Entry point invoked by the AgentCore Gateway Lambda target.

    Only one tool is registered on this target, but we still read
    bedrockAgentCoreToolName for consistency with the data_lookup Lambda and
    to fail clearly if the gateway is ever pointed at the wrong tool schema.
    """
    delimiter = "___"
    raw_tool_name = context.client_context.custom["bedrockAgentCoreToolName"]
    tool_name = raw_tool_name[raw_tool_name.index(delimiter) + len(delimiter):] if delimiter in raw_tool_name else raw_tool_name

    if tool_name != "policy_retrieval":
        return {"error": f"Unknown tool: {tool_name}"}

    return policy_retrieval(event)
