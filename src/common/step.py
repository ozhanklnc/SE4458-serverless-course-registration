"""Decorator applied to every Lambda handler.

* structured logging of input / output (visible in CloudWatch Logs),
* optional fault injection for test scenarios T9 / T10 / notification failure,
* classification of AWS SDK errors into TransientServiceError (retried by the
  workflow) or PermanentServiceError (caught by the workflow).
"""
import functools
import json
import logging

from botocore.exceptions import BotoCoreError, ClientError, ConnectionError as BotoConnectionError

from . import config
from .db import plain, table
from .errors import PermanentServiceError, TransientServiceError

logger = logging.getLogger()
logger.setLevel(logging.INFO)

TRANSIENT_AWS_CODES = {
    "ProvisionedThroughputExceededException",
    "ThrottlingException",
    "RequestLimitExceeded",
    "InternalServerError",
    "ServiceUnavailable",
    "SlowDown",
    "LimitExceededException",
}


def log(event_type, **fields):
    logger.info(json.dumps({"event": event_type, **plain(fields)}, default=str, ensure_ascii=False))


def maybe_inject_fault(step_name, event, error_cls=TransientServiceError, scope=""):
    """Simulate a dependency failure when the request carries testOptions.

    testOptions = {"failAt": "<STEP>", "failureType": "TRANSIENT"|"PERMANENT", "failCount": 2}

    TRANSIENT: the first `failCount` attempts fail, later attempts succeed. The attempt
    counter is stored on the registration record so it survives Lambda retries.
    Only active when ENABLE_FAULT_INJECTION=true.
    """
    if not config.fault_injection_enabled():
        return
    opts = (event or {}).get("testOptions") or {}
    if opts.get("failAt") != step_name:
        return
    failure_type = str(opts.get("failureType", "TRANSIENT")).upper()
    registration_id = event.get("registrationId")
    if failure_type == "PERMANENT":
        raise PermanentServiceError(f"[{step_name}] Simulated permanent failure of a dependent service")

    fail_count = int(opts.get("failCount", 2))
    attr = f"faultAttempts_{step_name}" + (f"_{scope}" if scope else "")
    resp = table(config.REGISTRATIONS_TABLE).update_item(
        Key={"registrationId": registration_id},
        UpdateExpression="ADD #a :one",
        ExpressionAttributeNames={"#a": attr},
        ExpressionAttributeValues={":one": 1},
        ReturnValues="UPDATED_NEW",
    )
    attempt = int(resp["Attributes"][attr])
    if attempt <= fail_count:
        log("FAULT_INJECTED", step=step_name, attempt=attempt, failCount=fail_count, registrationId=registration_id)
        raise error_cls(f"[{step_name}] Simulated temporary failure (attempt {attempt} of {fail_count} failing attempts)")
    log("FAULT_RECOVERED", step=step_name, attempt=attempt, registrationId=registration_id)


def lambda_step(step_name, fault_error=TransientServiceError, fault_scope_key=None):
    def decorator(fn):
        @functools.wraps(fn)
        def wrapper(event, context=None):
            log("STEP_STARTED", step=step_name, input=event)
            try:
                scope = ""
                if fault_scope_key:
                    scope = str(((event or {}).get(fault_scope_key) or {}).get("courseId", ""))
                maybe_inject_fault(step_name, event, fault_error, scope)
                result = plain(fn(event, context))
            except ClientError as exc:
                code = exc.response.get("Error", {}).get("Code", "")
                log("STEP_AWS_ERROR", step=step_name, code=code, message=str(exc))
                if code in TRANSIENT_AWS_CODES:
                    raise TransientServiceError(f"[{step_name}] {code}: {exc}") from exc
                raise PermanentServiceError(f"[{step_name}] {code}: {exc}") from exc
            except (BotoConnectionError, BotoCoreError) as exc:
                log("STEP_AWS_ERROR", step=step_name, message=str(exc))
                raise TransientServiceError(f"[{step_name}] {exc}") from exc
            except Exception as exc:  # noqa: BLE001 - logged and re-raised for Step Functions
                log("STEP_FAILED", step=step_name, errorType=type(exc).__name__, message=str(exc))
                raise
            log("STEP_COMPLETED", step=step_name, output=result)
            return result

        return wrapper

    return decorator
