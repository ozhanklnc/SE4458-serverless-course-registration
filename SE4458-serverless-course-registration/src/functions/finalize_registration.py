"""Lambda 9 - FinalizeRegistration

Receives the complete workflow state, merges every per-course decision, persists the
RegistrationItems and the final registration status, releases the student lock and
writes a copy of the result to s3://<requests-bucket>/results/ (outside the incoming/
prefix, so the EventBridge rule does NOT start a new execution for it).

Final status: APPROVED (all courses approved), PARTIALLY_APPROVED (some), REJECTED (none).
"""
import json

from common import config, locks
from common.db import now_iso, plain, s3, table
from common.step import log, lambda_step


def _merge_items(state):
    req = state["request"]
    items = list(req.get("preRejected") or [])
    checks = state.get("studentChecks") or {}
    elig, tuition = checks.get("eligibility") or {}, checks.get("tuition") or {}

    if checks and not (elig.get("passed") and tuition.get("passed")):
        reasons = list(dict.fromkeys(c["reason"] for c in (elig, tuition) if not c.get("passed") and c.get("reason")))
        details = "; ".join(c.get("details", "") for c in (elig, tuition) if not c.get("passed"))
        for c in req["courses"]:
            items.append({"courseId": c["courseId"], "sectionId": c["sectionId"], "priority": c.get("priority"),
                          "status": "REJECTED", "reason": reasons[0] if reasons else "STUDENT_NOT_ELIGIBLE",
                          "allReasons": reasons, "details": details})
        return items, reasons

    decision = state.get("decision") or {}
    items += decision.get("rejected", []) + decision.get("failed", [])
    for e in state.get("enrollments") or []:
        if e.get("enrollmentError"):
            err = e["enrollmentError"]
            items.append({"courseId": e["courseId"], "sectionId": e["sectionId"], "priority": e.get("priority"),
                          "status": "FAILED", "reason": "ENROLMENT_ERROR",
                          "details": f'{err.get("Error")}: {str(err.get("Cause", ""))[:300]}'})
        else:
            items.append(e)
    return items, []


@lambda_step("FINALIZE_REGISTRATION")
def handler(event, context=None):
    req = event["request"]
    registration_id, student_id, semester = req["registrationId"], req["studentId"], req["semester"]
    items, student_reasons = _merge_items(event)
    items.sort(key=lambda i: i.get("priority") or 0)
    now = now_iso()

    approved = [i for i in items if i["status"] == "APPROVED"]
    rejected = [i for i in items if i["status"] == "REJECTED"]
    failed = [i for i in items if i["status"] == "FAILED"]
    if items and len(approved) == len(items):
        status = "APPROVED"
    elif approved:
        status = "PARTIALLY_APPROVED"
    else:
        status = "REJECTED"

    with table(config.REGISTRATION_ITEMS_TABLE).batch_writer(overwrite_by_pkeys=["registrationId", "itemKey"]) as bw:
        for i in items:
            bw.put_item(Item={
                "registrationId": registration_id, "itemKey": f'{i["courseId"]}#{i["sectionId"]}',
                "courseId": i["courseId"], "sectionId": i["sectionId"], "studentId": student_id,
                "semester": semester, "priority": i.get("priority") or 0, "registrationStatus": i["status"],
                "rejectionReason": i.get("reason") or "", "details": i.get("details") or "",
                "credits": int(i.get("credits") or 0), "updatedAt": now,
            })

    approved_credits = sum(int(i.get("credits") or 0) for i in approved)
    update = ("SET #s = :s, processedAt = :t, approvedCount = :a, rejectedCount = :r, failedCount = :f, "
              "approvedCredits = :c, approvedCourses = :ac, notificationStatus = :n")
    values = {":s": status, ":t": now, ":a": len(approved), ":r": len(rejected), ":f": len(failed),
              ":c": approved_credits, ":ac": [f'{i["courseId"]}-{i["sectionId"]}' for i in approved], ":n": "PENDING"}
    if student_reasons:
        update += ", rejectionReason = :rr"
        values[":rr"] = ",".join(student_reasons)
    table(config.REGISTRATIONS_TABLE).update_item(
        Key={"registrationId": registration_id}, UpdateExpression=update,
        ExpressionAttributeNames={"#s": "status"}, ExpressionAttributeValues=values)

    released = locks.release(student_id, semester, registration_id)

    eligibility = (event.get("studentChecks") or {}).get("eligibility") or {}
    result = {"registrationId": registration_id, "studentId": student_id, "semester": semester,
              "studentName": eligibility.get("studentName"), "email": eligibility.get("email"),
              "status": status, "approvedCredits": approved_credits, "processedAt": now,
              "items": [{k: i.get(k) for k in ("courseId", "sectionId", "status", "reason", "details")} for i in items]}

    if config.REQUESTS_BUCKET:
        s3().put_object(Bucket=config.REQUESTS_BUCKET, Key=f"{config.RESULTS_PREFIX}{registration_id}.json",
                        Body=json.dumps(plain(result), indent=2).encode(), ContentType="application/json")
    log("REGISTRATION_FINALIZED", registrationId=registration_id, status=status, approved=len(approved),
        rejected=len(rejected), failed=len(failed), lockReleased=released)
    return result
