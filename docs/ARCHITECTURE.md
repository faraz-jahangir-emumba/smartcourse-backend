# Architecture

> **Target design — not yet built.** SmartCourse today is a modular monolith;
> `docs/DESIGN.md` describes what actually runs.

---

## 1. Architecture

Five services, five databases, one gateway. Solid lines are synchronous
HTTP. Dashed lines are asynchronous, through Kafka. No service reads
another service's database.

```mermaid
flowchart TB
    client(["Client"]) --> gw["API Gateway"]

    subgraph IDN ["Identity service"]
      i["REST API"] --- idb[("identity_db")]
    end
    subgraph CAT ["Catalog service"]
      c["REST API"] --- cdb[("catalog_db")]
      cw["Temporal worker"] --- cdb
    end
    subgraph ENR ["Enrollment service"]
      e["REST API"] --- edb[("enrollment_db")]
      ec["Kafka consumer"] --- edb
    end
    subgraph NOT ["Notification service"]
      n["Kafka consumer"] --- ndb[("notification_db")]
    end
    subgraph ANA ["Analytics service"]
      a["REST API"] --- adb[("analytics_db")]
      ac["Kafka consumer"] --- adb
    end

    gw --> i
    gw --> c
    gw --> e
    gw --> a

    k{{"Kafka"}}
    idb -. "outbox dispatcher" .-> k
    cdb -. "outbox dispatcher" .-> k
    edb -. "outbox dispatcher" .-> k
    k -. "subscribes" .-> n
    k -. "subscribes" .-> ac
    k -. "subscribes" .-> ec
```

---

## 2. Data model

Every table in the system, and every relationship between them. Each
primary key is tagged with the database that owns it.

| Line | Means |
|---|---|
| solid | real foreign key, enforced by Postgres |
| dashed | soft reference, no constraint, kept true by events |

```mermaid
erDiagram
    USERS ||..o{ OUTBOX_IDENTITY : "changes recorded in"
    OUTBOX_IDENTITY ||..o| FAILED_EVENTS : "undeliverable becomes"

    COURSES ||--o{ MODULES : "contains"
    MODULES ||--o{ LESSONS : "contains"
    LESSONS ||--o{ CHUNKS : "split into"
    LESSONS ||--o{ ASSETS : "has"
    COURSES ||--o{ PREREQUISITES : "requires"
    COURSES ||--o{ PREREQUISITES : "is required by"
    COURSES ||..o{ OUTBOX_CATALOG : "lifecycle recorded in"

    COURSE_SNAPSHOT ||--|| COURSE_CAPACITY : "limits seats in"
    COURSE_SNAPSHOT ||--o{ PREREQ_SNAPSHOT : "requires"
    COURSE_SNAPSHOT ||..o{ ENROLLMENTS : "enrolled in"
    ENROLLMENTS ||--o{ LESSON_PROGRESS : "records"
    ENROLLMENTS ||..o{ OUTBOX_ENROLLMENT : "changes recorded in"

    PROCESSED_EVENTS ||..o| COURSE_STATS : "updates one"
    PROCESSED_EVENTS ||..o| DAILY_ENROLLMENTS : "updates one"
    COURSE_STATS ||--o{ DAILY_ENROLLMENTS : "broken down by day"

    USERS ||..o{ COURSES : "instructor_id"
    USERS ||..o{ ENROLLMENTS : "student_id"
    USERS ||..o{ NOTIFICATIONS_SENT : "recipient_id"
    COURSES ||..|| COURSE_SNAPSHOT : "projected as"
    COURSES ||..|| COURSE_CAPACITY : "capacity copied to"
    PREREQUISITES ||..o{ PREREQ_SNAPSHOT : "projected as"
    LESSONS ||..o{ LESSON_PROGRESS : "lesson_id"
    COURSES ||..o| COURSE_STATS : "counted in"
    ENROLLMENTS ||..o{ NOTIFICATIONS_SENT : "via event_id"
    ENROLLMENTS ||..o{ DAILY_ENROLLMENTS : "counted in"

    USERS {
        uuid id PK "identity_db"
        string email UK
        string password
        string full_name
        jsonb roles
        bool is_active
        timestamptz created_at
    }
    OUTBOX_IDENTITY {
        uuid id PK "identity_db"
        string topic
        string event_type
        string partition_key
        jsonb payload
        timestamptz published_at
        int attempts
    }
    FAILED_EVENTS {
        uuid id PK "identity_db"
        uuid event_id
        string source
        text error
        string status
    }
    COURSES {
        uuid id PK "catalog_db"
        uuid instructor_id "soft ref"
        string title
        text description
        string status
        timestamptz published_at
    }
    MODULES {
        uuid id PK "catalog_db"
        uuid course_id FK
        string title
        int position
    }
    LESSONS {
        uuid id PK "catalog_db"
        uuid module_id FK
        string title
        text content
        int position
    }
    PREREQUISITES {
        uuid course_id FK "catalog_db"
        uuid prerequisite_course_id FK
    }
    CHUNKS {
        uuid id PK "catalog_db"
        uuid lesson_id FK
        int position
        text content
        string content_hash
    }
    ASSETS {
        uuid id PK "catalog_db"
        uuid lesson_id FK
        string kind
        string uri
    }
    OUTBOX_CATALOG {
        uuid id PK "catalog_db"
        string topic
        jsonb payload
        timestamptz published_at
    }
    ENROLLMENTS {
        uuid id PK "enrollment_db"
        uuid student_id "soft ref"
        uuid course_id "soft ref"
        string status "active, withdrawn, completed"
        timestamptz enrolled_at
        timestamptz completed_at
    }
    LESSON_PROGRESS {
        uuid id PK "enrollment_db"
        uuid enrollment_id FK
        uuid lesson_id "soft ref"
        timestamptz completed_at
    }
    COURSE_CAPACITY {
        uuid course_id PK "enrollment_db, the lock row"
        int capacity "null means unlimited"
        timestamptz updated_at
    }
    COURSE_SNAPSHOT {
        uuid course_id PK "enrollment_db, projection"
        string title
        string status
        int lesson_count
        timestamptz updated_at
    }
    PREREQ_SNAPSHOT {
        uuid course_id FK "enrollment_db"
        uuid prerequisite_course_id
    }
    OUTBOX_ENROLLMENT {
        uuid id PK "enrollment_db"
        string topic
        jsonb payload
        timestamptz published_at
    }
    NOTIFICATIONS_SENT {
        uuid id PK "notification_db"
        uuid event_id UK "idempotency key"
        uuid recipient_id "soft ref"
        string kind "welcome, completion"
        string channel "log, email"
        timestamptz sent_at
    }
    PROCESSED_EVENTS {
        uuid event_id PK "analytics_db, idempotency key"
        timestamptz processed_at
    }
    COURSE_STATS {
        uuid course_id PK "analytics_db"
        int enrolled_active
        int enrolled_total
        int completed
        numeric avg_days_to_finish
    }
    DAILY_ENROLLMENTS {
        date day PK "analytics_db"
        uuid course_id PK
        int count
    }
```

---

## 3. Key decisions

| Decision | Why |
|---|---|
| `capacity` → Enrollment | Moves the lock, not the data — you cannot lock a row in another database |
| `course_snapshot` | Replaces the `JOIN`; the enrollment list is sorted and paged by course title |
| Outbox **per service** | A shared table is a shared schema, so nobody could deploy alone |
| `notifications_sent` keyed on `event_id` | The record of having notified *is* the idempotency check (FR-17) |
| Gateway verifies the JWT | Self-verifying; calling Identity per request makes it a dependency of everything |

**Lost, and what replaces it:** `COMMIT` → saga with compensations ·
foreign keys → validate on write, react to events, reconcile ·
`JOIN` → projections · `COUNT(*)` → maintained counters · run-once delivery →
idempotency on `event_id` · one stack trace → distributed tracing (FR-20).

**Migration order:** Identity → Notification → Analytics → Catalog → Enrollment.
Cleanest seam first; Enrollment last because the capacity move, the projection
and the saga all land there.

**Known gaps:** Catalog publishes only `course.published`, so snapshots also
need `course.updated`, `.unpublished` and `.deleted`. Progress can go backwards
when a lesson is added. `failed_events` is now five tables but Part A §5 wants
one figure.
