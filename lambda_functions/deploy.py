"""Deploy the data_lookup and policy_retrieval Lambda functions to AWS.

Zips each function's handler.py and creates (or updates, if it already
exists) the Lambda function using the pre-provisioned execution role from
SSM. Run this script once from the repo root: `python lambda_functions/deploy.py`.
"""

import io
import zipfile
from pathlib import Path

import boto3

REGION = "us-west-2"
RUNTIME = "python3.13"
EXECUTION_ROLE_SSM_PARAM = "/app/workshop/lambda/execution-role-arn"

FUNCTIONS = [
    {
        "name": "workshop-data-lookup",
        "dir": Path(__file__).parent / "data_lookup",
        "description": "AgentCore Gateway target: order/customer/product lookups from DynamoDB",
    },
    {
        "name": "workshop-policy-retrieval",
        "dir": Path(__file__).parent / "policy_retrieval",
        "description": "AgentCore Gateway target: return policy retrieval from Bedrock Knowledge Base",
    },
]

ssm_client = boto3.client("ssm", region_name=REGION)
lambda_client = boto3.client("lambda", region_name=REGION)


def _zip_handler(function_dir: Path) -> bytes:
    """Zip handler.py into an in-memory .zip archive.

    boto3 ships with the Lambda Python runtime already, so requirements.txt
    (boto3 only) needs no separate dependency bundling here.
    """
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.write(function_dir / "handler.py", arcname="handler.py")
    return buffer.getvalue()


def deploy_function(name: str, function_dir: Path, description: str, role_arn: str) -> str:
    """Create the function if it doesn't exist, otherwise update its code. Returns the function ARN."""
    zip_bytes = _zip_handler(function_dir)

    try:
        lambda_client.get_function(FunctionName=name)
        response = lambda_client.update_function_code(FunctionName=name, ZipFile=zip_bytes)
        print(f"Updated existing function: {name}")
    except lambda_client.exceptions.ResourceNotFoundException:
        response = lambda_client.create_function(
            FunctionName=name,
            Runtime=RUNTIME,
            Role=role_arn,
            Handler="handler.lambda_handler",
            Code={"ZipFile": zip_bytes},
            Description=description,
            Timeout=30,
            MemorySize=256,
        )
        print(f"Created new function: {name}")

    return response["FunctionArn"]


def main() -> None:
    role_arn = ssm_client.get_parameter(Name=EXECUTION_ROLE_SSM_PARAM)["Parameter"]["Value"]

    arns = {}
    for function in FUNCTIONS:
        arn = deploy_function(function["name"], function["dir"], function["description"], role_arn)
        arns[function["name"]] = arn

    print("\nDeployed Lambda ARNs:")
    for name, arn in arns.items():
        print(f"  {name}: {arn}")


if __name__ == "__main__":
    main()
