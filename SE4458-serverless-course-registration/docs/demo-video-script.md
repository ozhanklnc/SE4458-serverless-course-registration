# Demonstration video outline (target 8-9 minutes)

Preparation (before recording):
`python scripts/seed_database.py --stack course-reg --reset`, open tabs: S3 requests bucket,
Step Functions (both state machines), DynamoDB tables, CloudWatch Logs, EventBridge rule +
Scheduler, S3 reports bucket. Keep the files in `tests/registrations/` ready.

| Time | Show | Say (key points) |
|---|---|---|
| 0:00-1:00 | `docs/architecture.png` | S3 -> EventBridge rule (filter `incoming/*.json`) -> Standard workflow -> 14 Lambdas -> DynamoDB; Scheduler -> reporting workflow -> reports bucket. Partial approval decision. |
| 1:00-1:40 | Lambda console list, one function's code + IAM | One responsibility per function, shared helpers, least privilege. |
| 1:40-2:30 | DynamoDB: Students, CourseSections, AcademicHistory, Enrollments (empty) | Data model, stored `enrolledCount` / `registeredCredits` and why. |
| 2:30-3:00 | EventBridge rule pattern + target input transformer | Filtering prevents recursive executions (results/ and reports bucket never match). |
| 3:00-4:15 | Upload **T1** to `incoming/`; execution starts by itself; open graph view | Choice, Parallel, Map (3 iterations), enrolment Map. Then DynamoDB: Registration APPROVED, RegistrationItems, Enrollments rows, `enrolledCount` +1 (T12). |
| 4:15-5:15 | Upload **T4**, **T7a** (and T5/T8 if time) | Prerequisite rejection and timetable conflict -> PARTIALLY_APPROVED; show `rejectionReason` and `details`. |
| 5:15-6:15 | Upload **T9** then **T10** | T9: event history shows 2 failed attempts + retry -> success; CloudWatch `FAULT_INJECTED`. T10: red state, Catch -> HandleFailure -> Fail; Registrations `failedStep = CHECK_TUITION`. |
| 6:15-6:50 | Upload **T11** twice | 2nd execution ends `DuplicateRequestIgnored`, `duplicateSubmissions = 1`, count unchanged. |
| 6:50-7:20 | Upload **T15** (optional **T14a+b** together) | Notification failure recorded, registration kept. Last-seat race: one approved, one SECTION_FULL. |
| 7:20-8:20 | Scheduler config; reporting workflow executions list (started automatically every 5 min); open the newest report JSON/CSV in S3 | Report fields, reporting period assumption, behaviour with no activity. |
| 8:20-9:00 | CloudWatch metrics / Logs Insights query | How a failed step is identified; wrap-up; schedule disabled afterwards. |
