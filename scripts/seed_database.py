#!/usr/bin/env python3
"""Load the fictional sample data from database/seed/*.json into DynamoDB.

usage:
  python scripts/seed_database.py --stack course-reg [--region eu-central-1] [--reset]

--reset additionally deletes all registrations, registration items, enrolments and
student term status rows, and restores every section's enrolledCount to its seed
value - handy before recording the demo video.
"""
import argparse
import json
import pathlib
from decimal import Decimal

import boto3

SEED_DIR = pathlib.Path(__file__).resolve().parent.parent / "database" / "seed"
SEED_TABLES = ["Students", "Courses", "CoursePrerequisites", "CourseSections", "AcademicHistory"]
RUNTIME_TABLES = {
    "Registrations": ["registrationId"],
    "RegistrationItems": ["registrationId", "itemKey"],
    "Enrollments": ["studentTerm", "courseId"],
    "StudentTermStatus": ["studentId", "semester"],
}


def load(name):
    return json.loads((SEED_DIR / f"{name}.json").read_text(encoding="utf-8"), parse_float=Decimal)


def wipe(ddb, table_name, keys):
    table = ddb.Table(table_name)
    scan_kwargs = {"ProjectionExpression": ", ".join(f"#k{i}" for i in range(len(keys))),
                   "ExpressionAttributeNames": {f"#k{i}": k for i, k in enumerate(keys)}}
    deleted = 0
    with table.batch_writer() as bw:
        while True:
            resp = table.scan(**scan_kwargs)
            for item in resp["Items"]:
                bw.delete_item(Key={k: item[k] for k in keys})
                deleted += 1
            if "LastEvaluatedKey" not in resp:
                break
            scan_kwargs["ExclusiveStartKey"] = resp["LastEvaluatedKey"]
    return deleted


def main(argv=None, session=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--stack", required=True, help="CloudFormation stack name (table prefix)")
    parser.add_argument("--region", default=None)
    parser.add_argument("--reset", action="store_true", help="also clear runtime tables")
    args = parser.parse_args(argv)

    ddb = (session or boto3.session.Session(region_name=args.region)).resource("dynamodb")
    if args.reset:
        for name, keys in RUNTIME_TABLES.items():
            print(f"cleared {wipe(ddb, f'{args.stack}-{name}', keys):4d} items from {args.stack}-{name}")
    for name in SEED_TABLES:
        items = load(name)
        with ddb.Table(f"{args.stack}-{name}").batch_writer() as bw:
            for item in items:
                bw.put_item(Item=item)
        print(f"loaded  {len(items):4d} items into {args.stack}-{name}")


if __name__ == "__main__":
    main()
