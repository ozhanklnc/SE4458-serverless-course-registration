# Serverless University Course Registration System

**SE 4458 - Software for Large Scale Systems - Assignment 3 (Workflows)**

An event-driven, serverless course registration system on AWS. A registration request is a JSON
file uploaded to Amazon S3; Amazon EventBridge starts an AWS Step Functions workflow that validates
the student, evaluates every requested course in parallel with AWS Lambda, commits enrolments
atomically in Amazon DynamoDB and notifies the student. A second workflow, started by Amazon
EventBridge Scheduler, writes a registration and occupancy summary report to S3.

| | |
|---|---|
| Student / Group | Özhan Kılınç - 22070001031 - Group B |
| Demo video | *&lt;YouTube unlisted / Google Drive link&gt;* |
| Region used | eu-central-1 (Europe - Frankfurt), stack `course-reg` |

---

## Contents

1. [Application overview](#1-application-overview)
2. [System architecture](#2-system-architecture)
3. [Workflows](#3-workflows)
4. [Lambda functions](#4-lambda-functions)
5. [Database design and selection](#5-database-design-and-selection)
6. [Business assumptions and design decisions](#6-business-assumptions-and-design-decisions)
7. [Deployment and configuration](#7-deployment-and-configuration)
8. [Testing](#8-testing)
9. [Monitoring and failure analysis](#9-monitoring-and-failure-analysis)
10. [Architecture and scalability questions](#10-architecture-and-scalability-questions)
11. [Known limitations](#11-known-limitations)
12. [Repository structure](#12-repository-structure)

---

## 1. Application overview

During registration week thousands of students submit requests that contain several courses.
For each request the system:

1. validates the file and detects duplicate submissions,
2. checks that the student exists, is ACTIVE and has no outstanding tuition (in parallel),
3. checks for every requested course, in parallel, its prerequisites against the student's
   academic history and the section's existence, capacity and timetable,
4. resolves timetable conflicts (with existing enrolments and inside the request) and the
   student's maximum credit limit,
5. commits each accepted course with an atomic DynamoDB transaction (enrolment + seat + credits),
6. persists the per-course and overall result, and
7. sends a (simulated) notification.

Courses are approved or rejected **individually** (partial approval). Problems that concern the
student as a whole (invalid file, unknown / inactive student, unpaid tuition) reject the whole
request. Every five minutes (configurable) a report with totals per status and occupancy per
section is written to S3.

All student, academic and financial data in this repository is fictional.

## 2. System architecture

![Architecture](docs/architecture.png)

*(Editable source: [`docs/architecture.svg`](docs/architecture.svg))*

| Component | Role |
|---|---|
| **S3 requests bucket** | `incoming/*.json` receives registration files. EventBridge notifications are enabled on the bucket. `results/<registrationId>.json` holds a copy of every result (not a trigger). |
| **EventBridge rule** `<stack>-registration-file-uploaded` | Matches `aws.s3 / Object Created` events of the requests bucket whose key matches `incoming/*.json`; an input transformer passes `{bucket, key, eTag, size, eventId, eventTime}` to the workflow. Retry policy 10 attempts / 1 h, then SQS dead-letter queue. |
| **Step Functions - registration workflow** (Standard) | Orchestration: Task, Choice, Parallel, Map, Pass, Succeed, Fail states; Retry and Catch on every task. |
| **14 Lambda functions** (Python 3.12, arm64) | One responsibility each (section 4). |
| **DynamoDB** (9 tables, on-demand) | The only source of truth for students, courses, sections, history, registrations and enrolments. |
| **EventBridge Scheduler** `rate(5 minutes)` | Starts the reporting workflow automatically. |
| **Step Functions - reporting workflow** (Standard) | Parallel aggregation, report building, Choice on activity. |
| **S3 reports bucket** | `reports/<semester>/<yyyy>/<mm>/<dd>/registration-summary-<ts>.json`, `section-occupancy-<ts>.csv`, `reports/<semester>/latest.json`. |
| **CloudWatch** | Lambda logs (structured JSON lines), state machine execution logs (level ALL with data), Step Functions metrics. |

Everything is defined as infrastructure-as-code in [`template.yaml`](template.yaml) (AWS SAM).

**Recursion protection.** Only objects created under `incoming/` with a `.json` suffix in the
requests bucket match the rule. The system itself writes only to `results/` in that bucket
and to a *separate* reports bucket, so no system output can start a registration workflow.

## 3. Workflows

### 3.1 Registration workflow - [`statemachines/registration_workflow.asl.json`](statemachines/registration_workflow.asl.json)

```mermaid
flowchart TD
  A[ValidateRequest] --> B{CheckRequestOutcome}
  B -- duplicate --> D([DuplicateRequestIgnored])
  B -- invalid --> I([InvalidRequestRejected])
  B -- ok --> L[AcquireStudentLock]
  L --> P
  subgraph P [RunStudentChecks - Parallel]
    P1[CheckStudentEligibility]
    P2[CheckTuitionStatus]
  end
  P --> C{IsStudentAllowedToRegister}
  C -- no --> F
  C -- yes --> M
  subgraph M [EvaluateRequestedCourses - Map, per course]
    subgraph MP [CheckCourseRules - Parallel]
      M1[CheckPrerequisites]
      M2[CheckSectionAvailability]
    end
    MP --> MB[BuildCourseResult]
    MP -. Catch .-> ME[CourseEvaluationFailed]
  end
  M --> R[ResolveScheduleAndCredits]
  R --> E{AnyCoursesToEnroll}
  E -- no --> F
  E -- yes --> N
  subgraph N [EnrollSelectedCourses - Map, sequential]
    N1[EnrollCourse] -. Catch .-> N2[EnrollmentFailed]
  end
  N --> F[FinalizeRegistration]
  F --> S[SendNotification]
  S --> OK([RegistrationCompleted])
  S -. Catch .-> RN[RecordNotificationFailure - DynamoDB updateItem] --> OKN([RegistrationCompletedNotificationFailed])
  A -. Catch .-> HV[HandleValidationFailure] --> X([RegistrationFailed])
  L & P & M & R & N & F -. Catch .-> H[HandleFailure] --> X
```

| State | Type | Purpose / data | Retry | Catch |
|---|---|---|---|---|
| ValidateRequest | Task | Reads the file, validates it, claims the `registrationId`. Output -> `$.request` | Transient + Lambda service errors, 3x, 2 s, backoff 2, full jitter | -> HandleValidationFailure |
| CheckRequestOutcome | Choice | `duplicate == true` -> Succeed; `valid == false` -> Succeed | | |
| AcquireStudentLock | Task | One active registration per student + semester. Result discarded (`ResultPath: null`) | `StudentBusyError` 12x, 5 s, backoff 1.5, max 30 s; transient 3x | -> HandleFailure |
| RunStudentChecks | **Parallel** | Eligibility and tuition branches -> `$.studentChecks.{eligibility,tuition}` | per task | -> HandleFailure |
| IsStudentAllowedToRegister | Choice | Both passed -> evaluate courses, otherwise -> Finalize (reject all) | | |
| EvaluateRequestedCourses | **Map** (max concurrency 5) | For each `$.request.courses` item a **Parallel** of CheckPrerequisites + CheckSectionAvailability, then a Pass that shapes the result -> `$.evaluations` | per task | inner Catch -> `CourseEvaluationFailed` (only that course fails); outer -> HandleFailure |
| ResolveScheduleAndCredits | Task | Timetable conflicts + credit limit over all evaluated courses -> `$.decision` | 3x | -> HandleFailure |
| AnyCoursesToEnroll | Choice | `hasCoursesToEnroll` | | |
| EnrollSelectedCourses | **Map** (max concurrency 1) | EnrollCourse per selected course -> `$.enrollments` | `EnrollmentContentionError` 5x, 1 s, backoff 2; transient 3x | inner Catch -> `EnrollmentFailed`; outer -> HandleFailure |
| FinalizeRegistration | Task | Merges all decisions, writes items/status, releases lock -> `$.result` | 3x (idempotent) | -> HandleFailure |
| SendNotification | Task | Simulated notification | `NotificationServiceError` 2x | -> RecordNotificationFailure |
| RecordNotificationFailure | Task (DynamoDB SDK integration) | `notificationStatus = FAILED`; no Lambda, no re-run of enrolment | 3x | -> Succeed |
| HandleFailure / HandleValidationFailure | Task | Registration `FAILED`, `failedStep`, `errorType`, releases lock | 3x | -> RegistrationFailed |
| RegistrationFailed | Fail | `ErrorPath`/`CausePath` expose the original error | | |

**Data passed between states** (all with `ResultPath`, so the state grows instead of being replaced):

```
$                      {bucket, key, eTag, size, eventId, eventTime}     <- EventBridge input transformer
$.request              {registrationId, studentId, semester, courses[{courseId, sectionId, priority}],
                        preRejected[], testOptions, valid, duplicate, validationErrors}
$.studentChecks        {eligibility{passed, reason, maxCredits, studentName, email}, tuition{passed, reason, ...}}
$.evaluations[]        {courseId, sectionId, priority, prerequisite{passed, reason, missing}, section{passed, reason,
                        credits, capacity, enrolledCount, schedule}} | {..., evaluationError}
$.decision             {toEnroll[], rejected[], failed[], existingCredits, plannedCredits, maxCredits, hasCoursesToEnroll}
$.enrollments[]        {courseId, sectionId, status APPROVED|REJECTED, reason} | {..., enrollmentError}
$.result               {registrationId, status, approvedCredits, items[]}
$.notification / $.notificationError / $.error / $.failure
```

**Standard vs Express:** Standard (justification in [Q1](#q1-workflow-selection)).

### 3.2 Reporting workflow - [`statemachines/reporting_workflow.asl.json`](statemachines/reporting_workflow.asl.json)

```mermaid
flowchart LR
  S[EventBridge Scheduler rate 5 min] --> A[PrepareReportContext - Pass]
  A --> P
  subgraph P [CollectStatistics - Parallel]
    P1[AggregateRegistrations]
    P2[AggregateSections]
  end
  P --> B[BuildAndStoreReport] --> C{WasThereActivity}
  C -- yes --> D([ReportGenerated])
  C -- no --> E([ReportGeneratedNoNewActivity])
  P -. Catch .-> F([ReportFailed])
  B -. Catch .-> F
```

Scheduler input: `{"semester": "2026-FALL", "windowMinutes": 5}`. `PrepareReportContext` adds the
execution start time as the report timestamp. The report contains: total processed requests,
fully approved, partially approved, rejected, failed (system error), duplicates ignored, notification
failures, the same counts for the last interval, and per section enrolled students, remaining
capacity, occupancy %, full flag, the list of full sections and the generation timestamp.
See [`tests/results/sample-report.json`](tests/results/sample-report.json).

## 4. Lambda functions

All functions share one code package (`src/`, with `src/common/` helpers) but are deployed as
**14 independent functions** with their own IAM policies (least privilege, SAM policy templates).

| # | Function | Responsibility | Reads | Writes |
|---|---|---|---|---|
| 1 | `validate-request` | Read & validate file, idempotent claim of `registrationId`, duplicate counting | S3 | Registrations |
| 2 | `acquire-student-lock` | Per student/semester lock (conditional update, 15 min TTL) | | StudentTermStatus |
| 3 | `check-student-eligibility` | Exists, `ACTIVE`, no hold, `maxCredits` | Students | |
| 4 | `check-tuition-status` | `tuitionStatus = PAID` and balance 0 | Students | |
| 5 | `check-prerequisites` | All prerequisites COMPLETED; course not already completed | CoursePrerequisites, AcademicHistory | |
| 6 | `check-section-availability` | Course/section exist, seats left, timetable, credits | Courses, CourseSections | |
| 7 | `resolve-schedule-and-credits` | Conflicts with existing enrolments and inside the request; credit limit | Enrollments | |
| 8 | `enroll-course` | `TransactWriteItems` (enrolment + seat + credits) | | Enrollments, CourseSections, StudentTermStatus |
| 9 | `finalize-registration` | Merge decisions, final status, release lock, result file | | Registrations, RegistrationItems, S3 `results/` |
| 10 | `send-notification` | Simulated e-mail / portal message (CloudWatch log + DB) | | Registrations |
| 11 | `handle-failure` | Mark FAILED with failing step and error, release lock | | Registrations, StudentTermStatus |
| 12 | `aggregate-registrations` | Report: counts by status (cumulative + last interval) | Registrations (GSI) | |
| 13 | `aggregate-sections` | Report: occupancy per section | CourseSections (GSI) | |
| 14 | `build-report` | Assemble JSON + CSV and store in S3 | | S3 reports bucket |

Every handler is wrapped by `common/step.py`, which logs `STEP_STARTED / STEP_COMPLETED /
STEP_FAILED` as JSON, converts throttling/5xx AWS errors into `TransientServiceError` (retried) and
other AWS errors into `PermanentServiceError` (caught), and implements the test-only fault injection.

## 5. Database design and selection

**Amazon DynamoDB** (on-demand) is used; full model, keys, indexes and sample data:
[`database/data-model.md`](database/data-model.md). Seed data: [`database/seed/`](database/seed).

| Table | Key | Content |
|---|---|---|
| Students | studentId | name, eligibility (`enrolmentStatus`, `registrationHold`), `tuitionStatus`, `outstandingBalance`, `maxCredits` |
| Courses | courseId | name, credits |
| CourseSections | courseId + `semester#sectionId` | capacity, `enrolledCount`, schedule; GSI by semester |
| CoursePrerequisites | courseId + prerequisiteCourseId | |
| AcademicHistory | studentId + `courseId#term` | completion status, grade |
| Registrations | registrationId | status, timestamps, counters, notification, failure info; GSIs by semester/processedAt and student |
| RegistrationItems | registrationId + `courseId#sectionId` | per course status and rejection reason |
| Enrollments | `studentId#semester` + courseId | committed enrolments (prevents duplicates); GSI per section |
| StudentTermStatus | studentId + semester | `registeredCredits`, processing lock |

**Stored vs calculated** (required justification):

* *Available capacity* - `enrolledCount` is **stored** on the section and changed only by the
  conditional transaction; remaining capacity and occupancy are **calculated** from it. Only a
  stored counter can be protected with a condition expression (`enrolledCount < capacity`), which
  is what prevents over-booking under concurrency; counting enrolment rows per request would be
  slower and racy.
* *Total registered credits* - **stored** in `StudentTermStatus.registeredCredits` for the same
  reason (`registeredCredits <= maxCredits - credits` inside the transaction). For the early
  decision `ResolveScheduleAndCredits` **calculates** the total from the `Enrollments` rows, which
  also gives the course list needed for conflict detection.

Selection rationale: [Q2](#q2-database-selection).

## 6. Business assumptions and design decisions

Format for every item: **Scenario** - **Decision** - **Reason** - **Implementation** - **Limitations**.

### A1. Single operation or per-course processing? (mandatory decision)
* **Scenario:** a request contains several courses; some may be valid and others not.
* **Decision:** **partial approval.** Each course is approved or rejected independently. The
  registration is `APPROVED` (all), `PARTIALLY_APPROVED` (some) or `REJECTED` (none). Checks that
  concern the student (valid file, exists, ACTIVE, tuition paid) reject the whole request.
* **Reason:** this is how university systems behave in practice; a full section should not stop a
  student from getting the other courses, and it maximises seat utilisation.
* **Implementation:** Map states per course, `RegistrationItems` per course, status computed in
  `FinalizeRegistration`.
* **Limitations:** a student who wanted "all or nothing" must withdraw manually.

### A2. What is a valid registration request?
* **Decision:** valid UTF-8 JSON object; `registrationId` matches `REG-…`; `studentId` matches
  `STU-<digits>`; `semester` is `YYYY-FALL|SPRING|SUMMER` **and** is in `ACTIVE_SEMESTERS`
  (stack parameter); `courses` is a non-empty list of at most 8 items with `courseId`
  (`[A-Z]{2,5}[0-9]{3,4}`) and two-digit `sectionId`. Extra fields are ignored; only the
  `testOptions` fields used for fault injection are kept.
* **Reason:** structural errors must be caught before any database access; a closed semester must not
  accept registrations.
* **Implementation:** `validate_request.py`. Invalid requests are stored as `REJECTED` with
  `rejectionReason = INVALID_REQUEST` and `validationErrors`; if the id is unreadable a synthetic id
  `INVALID-<sha1(key)>` is used so the rejection is still persisted and reported. The workflow
  ends in `InvalidRequestRejected` (business outcome, not a system failure).
* **Limitations:** no notification can be sent when the student id is unreadable.

### A3. What makes a student eligible?
* **Decision:** record exists **and** `enrolmentStatus = ACTIVE` **and** no `registrationHold`
  **and** `maxCredits > 0`. Tuition: `tuitionStatus = PAID` **and** `outstandingBalance = 0`.
  Both checks run in parallel and both reasons are recorded if both fail.
* **Implementation:** `check_student_eligibility.py`, `check_tuition_status.py`; Choice state.
* **Limitations:** no partial-payment or payment-plan rules.

### A4. What counts as a completed prerequisite?
* **Decision:** an `AcademicHistory` attempt of the prerequisite with `completionStatus =
  COMPLETED` (a passing grade). `FAILED`, `WITHDRAWN` and `IN_PROGRESS` do not count; taking the
  prerequisite in the same semester (co-requisite) is not allowed. All prerequisites are mandatory (AND).
* **Reason:** grades are final only after the semester; the most common university rule.
* **Implementation:** `check_prerequisites.py`; missing courses are listed in `details`.
* **Limitations:** no OR-prerequisites, minimum grade per prerequisite, or instructor override.

### A5. Can a completed course be registered again?
* **Decision:** no - `ALREADY_COMPLETED`. (Failed courses may be repeated.)
* **Limitations:** grade-improvement retakes are not supported.

### A6. Multiple sections of the same course
* **Decision:** at most one section per course per semester. Inside a request, the first listed
  section is evaluated and later ones are rejected with `DUPLICATE_COURSE_IN_REQUEST`. Across
  requests, a second section of an already enrolled course is rejected with `ALREADY_ENROLLED`.
* **Implementation:** `validate_request.py` (`preRejected`), `resolve_schedule_and_credits.py`, and
  the key of `Enrollments` (student+semester, courseId) + `attribute_not_exists` condition.
* **Limitations:** a section change requires a drop first (drop/add is out of scope).

### A7. Some requested courses unavailable
* **Decision:** see A1 - only the unavailable courses are rejected (`SECTION_FULL`,
  `SECTION_NOT_FOUND`, `COURSE_NOT_FOUND`). No wait-list.

### A8. Timetable conflicts
* **Decision:** two sections conflict when they share a day and their time ranges overlap
  (`startA < endB && startB < endA`; touching ranges do not conflict). The order of courses in
  the file is the student's **priority**: a course that conflicts with an existing enrolment or with a
  higher-priority accepted course of the same request is rejected with `TIMETABLE_CONFLICT`
  (`details` names the other course).
* **Reason:** deterministic and explainable; the student controls the outcome via the order.
* **Implementation:** `common/timetable.py`, `resolve_schedule_and_credits.py`.
* **Limitations:** greedy by priority, not an optimal schedule.

### A9. Requested courses exceed the credit limit
* **Decision:** courses are accepted greedily in priority order; a course that would exceed
  `maxCredits` is rejected (`CREDIT_LIMIT_EXCEEDED`), and later, smaller courses that still fit are
  accepted. Credits already registered by earlier requests in the same semester count towards the limit.
* **Reason:** respects the student's priorities and uses the allowance well.
* **Implementation:** `resolve_schedule_and_credits.py` (decision) and the transaction condition on
  `StudentTermStatus.registeredCredits` (enforcement under concurrency).

### A10. When is capacity updated?
* **Decision:** only at the moment of the enrolment commit, in the same DynamoDB transaction that
  creates the enrolment row and adds the credits. The capacity check in the Map is only a pre-check.
  Rejected or failed courses never change `enrolledCount`.

### A11. How are duplicate requests identified?
* **Decision:** by `registrationId`. A second file with an id that already exists (in any final
  status, or still `PROCESSING`) is ignored, counted in `duplicateSubmissions` and the execution
  ends in `DuplicateRequestIgnored`. Only a `FAILED` registration may be re-submitted with the
  same id (it is re-processed; enrolments already committed are recognised idempotently). A new id
  with the same courses is processed but cannot create duplicate enrolments (`ALREADY_ENROLLED`).
  EventBridge's at-least-once delivery of the same S3 event is covered by the same mechanism.
* **Implementation:** conditional `PutItem` in `validate_request.py`; `Enrollments` key;
  idempotent replay detection in `enroll_course.py`.
* **Limitations:** a re-submitted *changed* file with an old id is ignored; the student must use a new id.

### A12. Registration completed but notification fails
* **Decision:** the registration result is final before notification. A failed notification is retried
  twice and then only `notificationStatus = FAILED` (+ error) is written via a direct DynamoDB
  service integration; the execution ends `RegistrationCompletedNotificationFailed` (succeeded).
  No enrolment step is executed again.
* **Limitations:** no automatic re-send job (it can be added by querying `notificationStatus = FAILED`).

### A13. Several students register for the same section simultaneously
* **Decision:** the conditional transaction is the arbiter; the first commit wins, the other gets
  `SECTION_FULL`. A `TransactionConflict` is retried with exponential back-off and jitter.
* **Implementation:** `enroll_course.py`, Map `MaxConcurrency 1` per request, test T14.

### A14. One student submits two requests at the same time
* **Decision:** requests of the same student and semester are **serialised** by a lock item
  (`AcquireStudentLock`, retried with back-off while busy, 15 min TTL so a crash cannot block the
  student forever). Requests of different students are never serialised.
* **Reason:** timetable conflicts cannot be expressed as a DynamoDB condition; without the lock
  both requests could pass the conflict check. The credit condition in the transaction is a
  second, independent guard.
* **Limitations:** if processing exceeds the TTL the lock can be taken over (not reachable with the
  current timeouts).

### A15. Reporting period and semester selection
* **Decision:** each report covers **one semester** (`ReportSemester` parameter, sent by the
  scheduler) and contains (a) **cumulative** totals for the whole registration period up to the
  report time and (b) totals for the **last scheduler interval** (`windowMinutes`, = schedule rate).
  Registrations are attributed by `processedAt` (final status time); requests still `PROCESSING`
  are not counted. Section figures are a snapshot at report time.
* **Reason:** registrars care about the overall state; the interval figures show current load.

### A16. No registrations in the reporting period
* **Decision:** a report is still generated and stored, with zero counts and a note
  ("No registration requests were processed during the last interval."); the workflow ends in
  `ReportGeneratedNoNewActivity` (succeeded). Section occupancy is always reported.

### A17. Other decisions
* **Business rejection vs system failure:** rejections end in *Succeed* states; only system failures
  end in the *Fail* state, so `ExecutionsFailed` measures real problems.
* **Permanent failure handling:** a permanent error in a student-level step marks the registration
  `FAILED` (`failedStep`, `errorType`, `errorMessage`), releases the lock and fails the execution. A
  permanent error while checking *one course* only fails that course (`EVALUATION_ERROR`), the others
  are still processed.
* **Fault injection for testing:** `testOptions` in a request file (`failAt`, `failureType`,
  `failCount`) simulates dependency failures. Honoured only when the stack parameter
  `EnableFaultInjection=true`; set it to `false` in production.
* **Seeded enrolment counts** represent students outside the fictional data set (see data model).

## 7. Deployment and configuration

**Prerequisites:** AWS account, AWS CLI v2 configured (`aws configure`), AWS SAM CLI, Python 3.12.
No credentials are stored in this repository.

```bash
# 1. Build and deploy (stack name must be lowercase; it prefixes every resource)
sam build
sam deploy --guided            # stack: course-reg, region: e.g. eu-central-1, allow IAM role creation
#   or: cp samconfig.toml.example samconfig.toml && sam deploy

# 2. Load fictional data (and reset runtime tables before a demo)
pip install boto3
python scripts/seed_database.py --stack course-reg --region eu-central-1 --reset

# 3. Submit a registration (EventBridge starts the workflow automatically)
scripts/upload_request.sh course-reg tests/registrations/T01_valid_registration.json eu-central-1
#   or: aws s3 cp tests/registrations/T01_valid_registration.json s3://course-reg-requests-<account>/incoming/

# 4. Run all test scenarios and record actual results
python scripts/run_test_scenarios.py --stack course-reg --region eu-central-1
```

| Parameter | Default | Meaning |
|---|---|---|
| `ActiveSemesters` | `2026-FALL` | Semesters accepted by validation |
| `ReportSemester` | `2026-FALL` | Semester summarised by the report |
| `ReportIntervalMinutes` | `5` | Scheduler rate; use 60 / 1440 in production |
| `ReportScheduleState` | `ENABLED` | `DISABLED` stops the scheduler |
| `EnableFaultInjection` | `true` | Allows `testOptions` (T9, T10, T15) |

Configuration exported for reference: [`eventbridge/registration-upload-rule.json`](eventbridge/registration-upload-rule.json),
[`eventbridge/reporting-schedule.json`](eventbridge/reporting-schedule.json), sample event
[`eventbridge/sample-s3-object-created-event.json`](eventbridge/sample-s3-object-created-event.json).

**Clean-up after recording the demo** (avoids charges):

```bash
sam deploy --parameter-overrides ReportScheduleState=DISABLED   # stop the schedule only, or:
aws s3 rm s3://course-reg-requests-<account-id> --recursive
aws s3 rm s3://course-reg-reports-<account-id> --recursive
sam delete --stack-name course-reg
```

## 8. Testing

* [`TEST_SCENARIOS.md`](TEST_SCENARIOS.md) - inputs, expected and actual results for T1-T13 plus
  extra scenarios (last-seat race T14, notification failure T15, duplicate content T11b).
* `tests/registrations/` - the input files.
* `scripts/run_test_scenarios.py` - runs every scenario on AWS through S3 upload and writes
  `tests/results/aws-test-results.md`. **Run on the deployed stack (eu-central-1, 13 Dec 2026):
  all 19 checks PASS** - see [`tests/results/aws-test-results.md`](tests/results/aws-test-results.md).
* `tests/local/` - runs the real ASL definitions with the real Lambda code against mocked
  DynamoDB/S3 (moto) using a small ASL interpreter: `pip install -r tests/requirements.txt && pytest tests/local`.
  Result: [`tests/results/local-test-results.md`](tests/results/local-test-results.md) (all pass).

## 9. Monitoring and failure analysis

* **Step Functions console -> Executions:** every upload is one execution; the graph view
  colours the failing state, and *Execution event history* shows `TaskFailed`, each retry
  (`TaskScheduled` repeated) and `ExecutionFailed` with `ErrorPath/CausePath` of the original error.
* **State machine logs** (`/aws/vendedlogs/states/<stack>-registration-workflow`, level ALL,
  execution data included).
* **Lambda logs** (`/aws/lambda/<stack>-<function>`): structured JSON lines, e.g.
  `{"event": "FAULT_INJECTED", "step": "CHECK_TUITION", "attempt": 1}`,
  `{"event": "ENROLMENT_TRANSACTION_CANCELLED", "reasons": ["None","ConditionalCheckFailed","None"]}`,
  `{"event": "REGISTRATION_FAILED", "failedStep": "CHECK_TUITION"}`. CloudWatch Logs Insights:
  `fields @timestamp, event, step, registrationId | filter event like /FAIL|FAULT/ | sort @timestamp desc`.
* **CloudWatch metrics:** `AWS/States` `ExecutionsSucceeded`, `ExecutionsFailed`,
  `ExecutionThrottled`; `AWS/Lambda` `Errors`, `Throttles`; `AWS/Events` `FailedInvocations`.
* **In the data:** `Registrations.failedStep`, `errorType`, `errorMessage`, `failedExecutionId`;
  `notificationStatus`; `faultAttempts_<STEP>` counters for injected failures.

How failures are handled: transient -> Retry (back-off + jitter); permanent -> Catch ->
HandleFailure (registration FAILED, lock released, execution Failed); per-course failure ->
only that course FAILED; notification failure -> recorded, registration kept; EventBridge delivery
failure -> retried by EventBridge, then SQS DLQ.

## 10. Architecture and scalability questions

### Q1. Workflow selection
**Standard workflows** are used for both state machines.

* *Volume:* even 50,000 requests in ten minutes (~83/s) is inside the Standard StartExecution
  quota with the default refill (300/s in us-east-1, us-west-2 and eu-west-1; 150/s elsewhere, both raisable).
* *Duration:* a registration may wait up to a few minutes in `AcquireStudentLock` retries while
  another request of the same student finishes; Express executions are limited to 5 minutes,
  Standard to one year.
* *Reliability:* Standard gives **exactly-once** workflow execution and durable, per-execution history.
  Our steps are idempotent, but exactly-once means a request is never evaluated twice in parallel,
  and the visual history is what the registrar (and this demo) uses to see which step failed and how
  often it was retried. Express is at-least-once and only logs to CloudWatch.
* *Cost:* Standard is billed per state transition (about USD 0.025 per 1,000). A typical
  3-course registration uses roughly 30-40 transitions, i.e. about USD 1 per 1,000 registrations or
  ~USD 50 for 50,000 - negligible against the value of correct enrolment. Express would be
  cheaper at very high volume; the trade-off is not worth the weaker guarantees for a few registration
  weeks per year. The reporting workflow runs 288 times/day and costs cents.

### Q2. Database selection
**DynamoDB** was selected because:
* it is serverless like the rest of the system - no VPC, no connection pool. Thousands of concurrent
  Lambda invocations each make plain HTTPS calls; with RDS each one would open a DB connection
  (requiring RDS Proxy and VPC-attached Lambdas);
* the access patterns are all key-based (student by id, section by course+semester, enrolments by
  student+semester), which DynamoDB serves in single-digit milliseconds;
* conditional writes and `TransactWriteItems` give exactly the consistency guarantees needed
  (no over-booking, no duplicate enrolment, credit limit) without locks or long transactions;
* on-demand capacity scales with the registration-week peak and costs nothing when idle.

With growing concurrency, on-demand tables scale request capacity automatically; data is spread
over partitions by key (students and registrations distribute well). The natural hot spot is a
*popular section*: every enrolment updates the same `CourseSections` item (one item is limited to
about 1,000 writes/s, and transactions on the same item conflict). Conflicts surface as
`TransactionConflict` and are retried with jittered back-off; at higher scale the counter could be
sharded or seat assignment queued per section (Q4).

### Q3. Parallel processing
* **Parallel:** eligibility and tuition checks (independent reads of the student); per course,
  prerequisite check and section/capacity check (independent data); and all courses against each
  other (Map, up to 5 at a time). In the report, registration statistics and section statistics.
* **Sequential, and why:**
  1. *Validate* before anything else - without a valid request there is nothing to check.
  2. *Lock* before checks - conflict and credit decisions must see a stable set of enrolments.
  3. *Student checks* before course checks - an ineligible student gets nothing, so evaluating
     courses would be wasted work (the Choice short-circuits).
  4. *ResolveScheduleAndCredits* after the Map - conflicts and the credit total depend on **all**
     courses together and on their priority order.
  5. *Enrolments* after the decision and **one at a time** - each changes the student's credit total,
     which the next one's condition depends on; sequential commits keep the priority order
     deterministic (a few courses take milliseconds each).
  6. *Finalize* after all enrolments, *Notify* last - the message must describe the final result.

### Q4. Scalability - 50,000 requests in ten minutes
50,000 / 600 s is ~83 uploads per second on average, with a burst at the opening minute.

What happens now: S3 and EventBridge absorb this easily. EventBridge calls `StartExecution` per
event; at ~83/s this is within the default quota in the big regions, but a sharp burst above
the bucket (1,300 there, 800 elsewhere) would be throttled - EventBridge retries for an hour and
then sends the event to the DLQ, so nothing is lost but latency grows. A 3-course execution runs
about 16 Lambda invocations of 100-500 ms, so the average load is several hundred concurrent
Lambdas and the opening burst exceeds the default regional concurrency of 1,000 (new accounts
often have much less) -> `Lambda.TooManyRequestsException`, retried by our Retry blocks.
State transitions (~83/s x ~35 = ~3,000/s) approach the 5,000/s bucket of the big regions and
far exceed the 800/s of smaller regions. In DynamoDB the popular sections become hot items with transaction conflicts.

**Bottlenecks:** Step Functions StartExecution / state-transition rate, Lambda concurrency,
hot `CourseSections` items, and the per-student lock (harmless - only per student).

**How Amazon SQS improves it:** send S3 events (via EventBridge) into an SQS queue instead of
starting executions directly, and let a consumer (EventBridge Pipes or a Lambda with
`MaximumConcurrency` on the event source mapping) start workflows at a controlled rate, e.g.
200/s. SQS then acts as a durable **buffer and shock absorber**: the burst is stored, not
throttled; throughput is fixed by configuration below every quota; failures go to a DLQ with
redrive; the downstream (Lambda, DynamoDB) sees a smooth load. Requests are processed seconds to
minutes later instead of failing - acceptable because the student receives the result
asynchronously anyway. A FIFO queue with `MessageGroupId = sectionId` (or `studentId`) could
further serialise work per hot section / per student and remove most transaction conflicts and
the need for the lock. Additionally: request a higher Lambda concurrency and Step Functions quota
for registration week, and consider Express child workflows for the per-course evaluation.

### Q5. Data consistency and reliability
* **Two students, last seat, same moment:** both may pass the pre-check in
  `CheckSectionAvailability` (both see 19/20). Both reach `EnrollCourse`; DynamoDB serialises the
  two transactions on the section item. The first sets `enrolledCount = 20`; the second's condition
  `enrolledCount < capacity` fails, the whole transaction is cancelled (no enrolment row, no credits),
  and the course is returned as `SECTION_FULL`. If they collide while both are in flight DynamoDB
  returns `TransactionConflict`; the workflow retries and the retry gets the correct answer.
  Over-booking is impossible. (Tests T14, T14c.)
* **One student, two requests that together exceed the limit:** the second request waits in
  `AcquireStudentLock` (Retry on `StudentBusyError`) until the first one finishes and releases the
  lock. It then sees the first request's enrolments and credits, so `ResolveScheduleAndCredits`
  rejects the courses that do not fit (`CREDIT_LIMIT_EXCEEDED`) and also detects timetable conflicts
  between the two requests. Even if the lock were bypassed (e.g. TTL expired), the transaction
  condition `registeredCredits <= maxCredits - credits` on `StudentTermStatus` makes it impossible
  to commit more credits than allowed.
* **Other reliability measures:** idempotent claim of `registrationId` and idempotent enrolment
  replay (retries and EventBridge redelivery do not double-book); finalize is an overwrite; notification
  runs after commit; locks are released in both success and failure paths and expire after 15 minutes.

## 11. Known limitations

* No drop/add, section change, wait-list, co-requisites, OR-prerequisites or minimum-grade rules.
* If a permanent failure happens **after** some enrolments were committed (e.g. Finalize fails three
  times), the registration is marked `FAILED` while its enrolments remain. Re-submitting the same
  `registrationId` re-processes it and recognises those enrolments idempotently; there is no automatic
  compensation (a saga that releases the seats would be the next step).
* Pre-check values (seat counts in `$.evaluations`) can be stale; correctness relies on the transaction.
* A popular section is a single hot DynamoDB item (see Q2/Q4).
* Notifications are simulated; failed notifications are not re-sent automatically.
* The report scans all processed registrations of the semester through the GSI on every run - fine
  for tens of thousands of items; at larger scale incremental counters or DynamoDB Streams aggregation
  would be better.
* Fault injection (`testOptions`) must be disabled in production (`EnableFaultInjection=false`).
* A changed file re-uploaded with an already processed `registrationId` is ignored as duplicate.
* S3 objects in `incoming/` are not deleted or moved after processing (kept for audit).

## 12. Repository structure

```
template.yaml                         AWS SAM: buckets, tables, 14 Lambdas, 2 state machines, rule, schedule, IAM, DLQ
statemachines/                        Amazon States Language definitions (JSON)
eventbridge/                          EventBridge rule + Scheduler configuration, sample S3 event
src/functions/                        Lambda handlers (one file per function)
src/common/                           shared helpers (config, DynamoDB, errors, lock, timetable, logging/fault wrapper)
database/data-model.md                DynamoDB data model
database/seed/                        fictional sample data (JSON)
scripts/seed_database.py              loads / resets data
scripts/upload_request.sh             uploads a request file
scripts/run_test_scenarios.py         runs T1-T15 on AWS, writes actual results
tests/registrations/                  test input files
tests/local/                          local ASL interpreter + end-to-end tests (moto)
tests/results/                        local results, sample report (AWS results after running the script)
docs/architecture.png / .svg          architecture diagram
docs/demo-video-script.md             outline for the 5-10 minute demonstration
TEST_SCENARIOS.md                     test inputs, expected and actual results
```
