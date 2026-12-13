# AWS test results

* **Stack:** `course-reg`, region **eu-central-1 (Frankfurt)**, deployed with `sam deploy` from AWS CloudShell (SAM CLI 1.171.0)
* **Run:** 13 Dec 2026, 20:59-21:04 UTC, `python3 scripts/seed_database.py --stack course-reg --reset` then
  `python3 scripts/run_test_scenarios.py --stack course-reg --region eu-central-1`
* Every scenario was started the real way: the JSON file was uploaded to `s3://course-reg-requests-<account>/incoming/`,
  EventBridge started the registration workflow, and the script read the result from DynamoDB and Step Functions.

| Test | Scenario | Expected | Actual (AWS) | Result |
|---|---|---|---|---|
| T1 | Valid registration (STU-101: SE4458-01, SE3355-02, SE4402-01) | APPROVED, persisted | APPROVED; SE3355#02, SE4402#01, SE4458#01 all APPROVED; execution SUCCEEDED | PASS |
| T12 | Successful registration updates enrolment/capacity | +1 per approved section | before SE4458-01=12, SE3355-02=8, SE4402-01=3 -> after 13, 9, 4 | PASS |
| T2a | Inactive student (STU-102) | REJECTED | REJECTED (STUDENT_NOT_ELIGIBLE); SE3354#01 REJECTED; execution SUCCEEDED | PASS |
| T2b | Unknown student (STU-999) | REJECTED | REJECTED (STUDENT_NOT_FOUND); execution SUCCEEDED | PASS |
| T2c | Malformed JSON file | REJECTED (INVALID_REQUEST) | INVALID-2af3991ca214 stored as REJECTED / INVALID_REQUEST | PASS |
| T3 | Outstanding tuition (STU-103) | REJECTED (TUITION_OUTSTANDING) | REJECTED (TUITION_OUTSTANDING); SE3354#01 and SE4458#01 REJECTED; execution SUCCEEDED | PASS |
| T4 | Prerequisite not satisfied (STU-104) | SE4458 rejected, SE3354 approved | PARTIALLY_APPROVED; SE3354#01 APPROVED, SE4458#01 PREREQUISITE_NOT_SATISFIED | PASS |
| T5 | Section full (SE4475-01, 25/25) | SE4475 SECTION_FULL | PARTIALLY_APPROVED; SE3354#01 APPROVED, SE4475#01 SECTION_FULL | PASS |
| T6 | Six course lines (STU-111) | each evaluated, PARTIALLY_APPROVED | PARTIALLY_APPROVED; SE3355#01 APPROVED, SE4458#02 APPROVED, SE3355#02 DUPLICATE_COURSE_IN_REQUEST, SE4410#01 PREREQUISITE_NOT_SATISFIED, SE4475#01 SECTION_FULL, SE9999#01 COURSE_NOT_FOUND | PASS |
| T7a | Timetable conflict inside request (STU-106) | SE3308 TIMETABLE_CONFLICT | PARTIALLY_APPROVED; SE3308#01 TIMETABLE_CONFLICT, SE3354#01 and SE4458#01 APPROVED | PASS |
| T7b | Conflict with existing enrolment (STU-101 + SE3308-01) | SE3308 TIMETABLE_CONFLICT | REJECTED; SE3308#01 TIMETABLE_CONFLICT | PASS |
| T8 | Credit limit 6 exceeded (STU-107) | SE3354 CREDIT_LIMIT_EXCEEDED | PARTIALLY_APPROVED; SE4458#01, SE4402#01 APPROVED, SE3354#01 CREDIT_LIMIT_EXCEEDED | PASS |
| T9 | Temporary failure in CheckTuitionStatus (2 failing attempts) | APPROVED after retries | APPROVED; SE3354#01, SE4402#01 APPROVED; execution SUCCEEDED after Retry | PASS |
| T10 | Permanent failure in CheckTuitionStatus | FAILED, execution FAILED | registration FAILED, failedStep CHECK_TUITION; execution FAILED | PASS |
| T11 | Same registrationId uploaded twice (STU-110) | ignored, no capacity change | duplicateSubmissions = 1; SE3354-01 35 -> 35 | PASS |
| T14 | Two students, last seat of SE4410-01, uploaded simultaneously | one APPROVED, one REJECTED | A = APPROVED, B = REJECTED; SE4410-01 = 20/20 | PASS |
| T15 | Notification failure (STU-114) | APPROVED, notification FAILED | APPROVED; SE3354#01 APPROVED; notificationStatus FAILED; execution SUCCEEDED | PASS |
| T13 | Scheduled workflow (EventBridge Scheduler, rate 5 min) | report generated automatically | `reports/2026-FALL/latest.json` generatedAt 2026-12-13T21:03:32.835Z; reporting executions SUCCEEDED at 20:58:32 and 21:03:32 UTC without manual start | PASS |

**19 / 19 PASS.**

## Generated report (summary of `reports/2026-FALL/latest.json`)

```json
{"generatedAt":"2026-12-13T21:03:32.835Z",
 "registrationRequests":{"totalProcessed":16,"fullyApproved":5,"partiallyApproved":5,"rejected":5,
   "failedDueToSystemError":1,"duplicateSubmissionsIgnored":1,"notificationFailures":1},
 "fullSections":["SE4410-01","SE4475-01"],
 "totals":{"sections":11,"capacity":420,"enrolled":218,"overallOccupancyPercent":51.9}}
```
