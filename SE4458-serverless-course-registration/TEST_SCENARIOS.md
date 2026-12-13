# Test scenarios, inputs, expected and actual results

* **Inputs:** `tests/registrations/*.json` (uploaded to `s3://<requests-bucket>/incoming/`).
* **Seed data:** `database/seed/*.json` (load with `scripts/seed_database.py --stack <name> --reset`).
* **Actual results on AWS:** `scripts/run_test_scenarios.py` uploads every file, waits for the
  workflow, reads DynamoDB and writes `tests/results/aws-test-results.md`.
* **Actual results locally:** `pytest tests/local` runs the *same* ASL definitions and Lambda code
  against mocked DynamoDB/S3 and writes `tests/results/local-test-results.md` (20/20 passing,
  including the state path each execution took).

Run the scenarios in the order below on a freshly seeded database (T7b and T11b depend on T1/T11).

| Test | Input file | Scenario | Expected result | Final workflow state |
|---|---|---|---|---|
| T1 | `T01_valid_registration.json` (STU-101: SE4458-01, SE3355-02, SE4402-01) | Valid registration request | Registration `APPROVED`, 3 items `APPROVED`, 9 credits, persisted in `Registrations` + `RegistrationItems` + `Enrollments` | `RegistrationCompleted` |
| T2a | `T02a_inactive_student.json` (STU-102) | Ineligible (INACTIVE) student | `REJECTED`, reason `STUDENT_NOT_ELIGIBLE`, every course rejected, no capacity used | `RegistrationCompleted` |
| T2b | `T02b_unknown_student.json` (STU-999) | Student does not exist | `REJECTED`, reason `STUDENT_NOT_FOUND` | `RegistrationCompleted` |
| T2c | `T02c_malformed_request.json` | Invalid file (broken JSON) | Stored as `INVALID-<hash>`, `REJECTED`, reason `INVALID_REQUEST` | `InvalidRequestRejected` |
| T3 | `T03_outstanding_tuition.json` (STU-103) | Outstanding tuition | `REJECTED`, reason `TUITION_OUTSTANDING`, no capacity used | `RegistrationCompleted` |
| T4 | `T04_prerequisite_not_satisfied.json` (STU-104) | Prerequisite SE2224 was FAILED | SE4458-01 `REJECTED` (`PREREQUISITE_NOT_SATISFIED`), SE3354-01 `APPROVED`, registration `PARTIALLY_APPROVED` | `RegistrationCompleted` |
| T5 | `T05_section_full.json` (STU-105) | SE4475-01 is 25/25 | SE4475-01 `REJECTED` (`SECTION_FULL`), SE3354-01 `APPROVED`, SE4475 count unchanged | `RegistrationCompleted` |
| T6 | `T06_multiple_courses.json` (STU-111, 6 lines) | Several courses with different outcomes | Each line evaluated: SE4458-02 and SE3355-01 `APPROVED`; SE4410-01 `PREREQUISITE_NOT_SATISFIED`; SE4475-01 `SECTION_FULL`; SE9999-01 `COURSE_NOT_FOUND`; SE3355-02 `DUPLICATE_COURSE_IN_REQUEST` -> `PARTIALLY_APPROVED` | `RegistrationCompleted` |
| T7a | `T07a_timetable_conflict_in_request.json` (STU-106) | SE4458-01 (MON 09:00-11:50) and SE3308-01 (MON 10:00-12:50) in the same request | Higher priority SE4458-01 `APPROVED`, SE3308-01 `REJECTED` (`TIMETABLE_CONFLICT`), SE3354-01 `APPROVED` | `RegistrationCompleted` |
| T7b | `T07b_timetable_conflict_with_existing.json` (STU-101, after T1) | New request overlaps an existing enrolment | SE3308-01 `REJECTED` (`TIMETABLE_CONFLICT` with SE4458-01) | `RegistrationCompleted` |
| T8 | `T08_credit_limit_exceeded.json` (STU-107, max 6 credits) | 3 x 3 credits requested | First two `APPROVED` (6 credits), SE3354-01 `REJECTED` (`CREDIT_LIMIT_EXCEEDED`) | `RegistrationCompleted` |
| T9 | `T09_transient_failure_retry.json` (STU-108, `failAt: CHECK_TUITION`, `failCount: 2`) | Temporary service failure | CheckTuitionStatus fails twice with `TransientServiceError`, 3rd attempt succeeds; registration `APPROVED`; `faultAttempts_CHECK_TUITION = 3` | `RegistrationCompleted` |
| T10 | `T10_permanent_failure.json` (STU-109, `failureType: PERMANENT`) | Permanent service failure | `PermanentServiceError` is not retried, caught -> HandleFailure; registration `FAILED`, `failedStep = CHECK_TUITION`, lock released; execution status **Failed** | `RegistrationFailed` |
| T11 | `T11_duplicate_request.json` uploaded twice (STU-110) | Duplicate registration request | 1st: `APPROVED`. 2nd: `DuplicateRequestIgnored`, `duplicateSubmissions = 1`, SE3354-01 count unchanged | `DuplicateRequestIgnored` |
| T11b | new id `REG-1111`, same course (local test) | Same content, new registrationId | SE3354-01 `REJECTED` (`ALREADY_ENROLLED`), count unchanged | `RegistrationCompleted` |
| T12 | (checked with T1) | Successful registration updates data | `enrolledCount` +1 for SE4458-01, SE3355-02, SE4402-01; `Enrollments` rows created; `StudentTermStatus.registeredCredits = 9` | - |
| T13 | EventBridge Scheduler, `rate(5 minutes)` | Scheduled workflow execution | New `reports/2026-FALL/<date>/registration-summary-*.json`, `section-occupancy-*.csv` and `latest.json` in the reports bucket, without manual start | `ReportGenerated` / `ReportGeneratedNoNewActivity` |
| T14 | `T14a_*` + `T14b_*` uploaded together | Two students, last seat of SE4410-01 (19/20) | Exactly one `APPROVED`, the other `REJECTED` (`SECTION_FULL`); count 20/20, never 21 | `RegistrationCompleted` |
| T15 | `T15_notification_failure.json` (STU-114) | Notification provider fails | Registration stays `APPROVED`; `notificationStatus = FAILED`; enrolment not repeated | `RegistrationCompletedNotificationFailed` |

## Actual results

* Local run: see [`tests/results/local-test-results.md`](tests/results/local-test-results.md) - all scenarios PASS.
* AWS run (stack `course-reg`, eu-central-1, 13 Dec 2026): [`tests/results/aws-test-results.md`](tests/results/aws-test-results.md) - **all 19 checks PASS**, including T13 (report generated automatically by EventBridge Scheduler). See also the demonstration video.
* An example of a generated report: [`tests/results/sample-report.json`](tests/results/sample-report.json).
