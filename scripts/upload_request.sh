#!/usr/bin/env bash
# Upload one registration file so that EventBridge starts the workflow.
# usage: scripts/upload_request.sh <stack-name> tests/registrations/T01_valid_registration.json [region]
set -euo pipefail
STACK="$1"; FILE="$2"; REGION="${3:-${AWS_REGION:-eu-central-1}}"
BUCKET=$(aws cloudformation describe-stacks --stack-name "$STACK" --region "$REGION" \
  --query "Stacks[0].Outputs[?OutputKey=='RequestsBucket'].OutputValue" --output text)
aws s3 cp "$FILE" "s3://$BUCKET/incoming/$(basename "$FILE")" --region "$REGION"
echo "Uploaded. Watch: Step Functions console -> ${STACK}-registration-workflow -> Executions"
