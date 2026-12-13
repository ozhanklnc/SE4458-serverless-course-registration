"""Small DynamoDB / S3 helpers shared by all Lambda functions."""
import json
from datetime import datetime, timezone
from decimal import Decimal

import boto3
from boto3.dynamodb.conditions import Key

_dynamodb = None
_s3 = None


def dynamodb():
    global _dynamodb
    if _dynamodb is None:
        _dynamodb = boto3.resource("dynamodb")
    return _dynamodb


def s3():
    global _s3
    if _s3 is None:
        _s3 = boto3.client("s3")
    return _s3


def table(name):
    return dynamodb().Table(name)


def now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def plain(value):
    """Convert DynamoDB Decimals (and nested structures) into JSON-friendly int/float."""
    if isinstance(value, list):
        return [plain(v) for v in value]
    if isinstance(value, dict):
        return {k: plain(v) for k, v in value.items()}
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, set):
        return sorted(plain(v) for v in value)
    return value


def query_all(tbl, **kwargs):
    """Query with automatic pagination."""
    items = []
    while True:
        resp = tbl.query(**kwargs)
        items.extend(resp.get("Items", []))
        lek = resp.get("LastEvaluatedKey")
        if not lek:
            return items
        kwargs["ExclusiveStartKey"] = lek


def query_pk(tbl, pk_name, pk_value, **kwargs):
    return query_all(tbl, KeyConditionExpression=Key(pk_name).eq(pk_value), **kwargs)


def to_json(obj):
    return json.dumps(plain(obj), indent=2, ensure_ascii=False)
