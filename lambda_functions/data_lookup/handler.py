"""AgentCore Gateway Lambda target for order, customer, and product lookups.

Backs three gateway tools against DynamoDB: order_lookup, user_lookup, and
product_lookup. The gateway invokes this single Lambda for all three; we tell
them apart via context.client_context.custom['bedrockAgentCoreToolName'].
"""

import os
from typing import Any

import boto3
from boto3.dynamodb.conditions import Key

# Pin the region explicitly rather than relying on the Lambda's ambient
# AWS_REGION, per workshop convention (all AWS operations target us-west-2).
REGION = "us-west-2"

dynamodb = boto3.resource("dynamodb", region_name=REGION)

orders_table = dynamodb.Table(os.environ.get("ORDERS_TABLE", "workshop-orders"))
customers_table = dynamodb.Table(os.environ.get("CUSTOMERS_TABLE", "workshop-customers"))
products_table = dynamodb.Table(os.environ.get("PRODUCTS_TABLE", "workshop-products"))


def order_lookup(event: dict) -> dict:
    """Look up all orders for a customer_id, or a single order if product_id is also given."""
    customer_id = event.get("customer_id")
    if not customer_id:
        return {"error": "customer_id is required"}

    product_id = event.get("product_id")
    if product_id:
        # Orders table key schema is (customer_id HASH, product_id RANGE), so a
        # single order is a direct get_item rather than a query.
        response = orders_table.get_item(Key={"customer_id": customer_id, "product_id": product_id})
        item = response.get("Item")
        if not item:
            return {"error": f"No order found for customer {customer_id} and product {product_id}"}
        return {"orders": [item]}

    # No product_id: return every order this customer has placed.
    response = orders_table.query(KeyConditionExpression=Key("customer_id").eq(customer_id))
    return {"orders": response.get("Items", [])}


def user_lookup(event: dict) -> dict:
    """Look up a customer's name and country by customer_id."""
    customer_id = event.get("customer_id")
    if not customer_id:
        return {"error": "customer_id is required"}

    response = customers_table.get_item(Key={"customer_id": customer_id})
    item = response.get("Item")
    if not item:
        return {"error": f"No customer found with ID {customer_id}"}
    return {"customer": item}


def product_lookup(event: dict) -> dict:
    """Look up a product's name, provider, and category by product_id."""
    product_id = event.get("product_id")
    if not product_id:
        return {"error": "product_id is required"}

    response = products_table.get_item(Key={"product_id": product_id})
    item = response.get("Item")
    if not item:
        return {"error": f"No product found with ID {product_id}"}
    return {"product": item}


# Maps the gateway tool name (after stripping the "${target_name}___" prefix)
# to the function that implements it.
_TOOL_HANDLERS = {
    "order_lookup": order_lookup,
    "user_lookup": user_lookup,
    "product_lookup": product_lookup,
}


def lambda_handler(event: dict, context: Any) -> dict:
    """Entry point invoked by the AgentCore Gateway Lambda target.

    The gateway passes tool arguments directly as `event` (mapped from the
    tool's inputSchema properties) and puts routing metadata, including the
    called tool name, in context.client_context.custom.
    """
    # Tool names arrive as "${target_name}___${tool_name}"; strip the prefix
    # so we can match against our handler map above.
    delimiter = "___"
    raw_tool_name = context.client_context.custom["bedrockAgentCoreToolName"]
    tool_name = raw_tool_name[raw_tool_name.index(delimiter) + len(delimiter):] if delimiter in raw_tool_name else raw_tool_name

    handler = _TOOL_HANDLERS.get(tool_name)
    if handler is None:
        return {"error": f"Unknown tool: {tool_name}"}

    return handler(event)
