# Architecture

This document describes the current source tree and ORM. It does not describe a planned service, queue, or database model that is absent from the project.

## System architecture

```mermaid
flowchart TB
    Person[Authenticated user / administrator] --> Web[Browser: Jinja, Bootstrap, Plotly]
    Web --> Factory[Flask create_app]
    Factory --> Security[Flask-Login, role checks, CSRF]
    Factory --> Blueprint[Feature blueprints]
    Blueprint --> Auth[auth]
    Blueprint --> Workspace[workspaces]
    Blueprint --> Hub[data_hub]
    Blueprint --> Quality[data_quality]
    Blueprint --> Analysis[EDA, BI, SQL Studio]
    Blueprint --> Reports[reporting]
    Blueprint --> ML[predictive, smart_insights]
    Blueprint --> Analyst[assistant]
    Blueprint --> Admin[admin]
    Auth --> ORM[SQLAlchemy models]
    Workspace --> ORM
    Hub --> ORM
    Quality --> Services[Python services and engines]
    Analysis --> Services
    Reports --> Services
    ML --> Services
    Analyst --> Services
    Admin --> Services
    ORM --> DB[(MySQL 8 configured database)]
    Hub --> Uploads[(Private dataset files)]
    Reports --> Artifacts[(Private report files)]
    ML --> ModelFiles[(Private serialized model JSON)]
    Services --> Compute[Pandas and NumPy]
    Compute --> Plotly[Plotly figure JSON]
    Plotly --> Web
    Analyst -. optional HTTPS, explanation only .-> Provider[OpenAI-compatible provider]
```

The SQL Studio is an intentional exception to the ordinary MySQL persistence path: it reads already-authorized Pandas frames, loads them into a temporary in-memory SQLite catalog, and applies a read-only authorizer. It does not execute user SQL against the application's MySQL schema.

## Application request flow

```mermaid
sequenceDiagram
    actor U as User
    participant B as Browser
    participant F as Flask app factory/security
    participant R as Feature route
    participant S as Service/engine
    participant O as SQLAlchemy ORM
    participant D as MySQL
    participant FS as Private file storage
    U->>B: Submit authenticated form
    B->>F: HTTP request + session + CSRF token
    F->>F: Resolve session and apply global CSRF
    F->>R: Dispatch registered blueprint endpoint
    R->>O: Query by current user/workspace/dataset scope
    O->>D: Execute parameterized ORM query
    D-->>O: Authorized metadata/history
    R->>FS: Read validated generated storage key when needed
    FS-->>R: Dataset bytes
    R->>S: Validate columns/options and calculate result
    S-->>R: Metrics, safe error, chart or export payload
    R-->>B: Rendered Bootstrap page / download
```

For a dataset upload, `data_hub.files` validates extension, content, byte limit, table shape, and generated storage path before saving. Routes check both the workspace and dataset owner before operations. Mutation forms are CSRF-protected. Admin endpoints additionally use `admin_required` on the server.

## ORM entity relationships

The schema currently has six ORM models. The role column is part of the current `User` model; older MySQL databases need the reviewed manual migration in `migrations/2026_12_17_add_user_role.sql` before running the updated app. Entity names below are model names; actual table names are `users`, `workspaces`, `datasets`, `analysis_histories`, `reports`, and `activity_logs`. Nullable columns are noted in comments.

```mermaid
erDiagram
    USER ||--o{ WORKSPACE : owns
    USER ||--o{ DATASET : uploads
    USER ||--o{ ANALYSIS_HISTORY : requests
    USER ||--o{ REPORT : creates
    USER o|--o{ ACTIVITY_LOG : performs
    WORKSPACE ||--o{ DATASET : contains
    WORKSPACE o|--o{ ACTIVITY_LOG : scopes
    DATASET ||--o{ ANALYSIS_HISTORY : analyzed_in
    ANALYSIS_HISTORY ||--o{ REPORT : produces

    USER {
        int id PK
        string email UK "String(320), unique, indexed"
        string username UK "String(80), unique, indexed"
        string password_hash "String(255)"
        boolean is_active "default true, server default 1"
        string role "default user, server default 'user'"
        datetime created_at "server default current_timestamp"
        datetime updated_at "server default current_timestamp, onupdate"
    }
    WORKSPACE {
        int id PK
        int owner_id FK "users.id, ON DELETE RESTRICT"
        string name "String(120)"
        string slug "String(140), unique with owner_id"
        string description "Text, nullable"
        datetime created_at "server default current_timestamp"
        datetime updated_at "server default current_timestamp, onupdate"
    }
    DATASET {
        int id PK
        int workspace_id FK "workspaces.id, ON DELETE RESTRICT"
        int uploaded_by_id FK "users.id, ON DELETE RESTRICT"
        string name "String(160)"
        string description "Text, nullable"
        string original_filename "String(255)"
        string storage_key "String(1024)"
        string file_format "String(40)"
        bigint file_size_bytes "nullable"
        bigint row_count "nullable"
        json schema_json "nullable"
        json metadata_json "nullable"
        datetime created_at "server default current_timestamp"
        datetime updated_at "server default current_timestamp, onupdate"
    }
    ANALYSIS_HISTORY {
        int id PK
        int dataset_id FK "datasets.id, ON DELETE RESTRICT"
        int requested_by_id FK "users.id, ON DELETE RESTRICT"
        string analysis_type "String(80)"
        string status "default pending, server default 'pending'"
        json parameters_json "nullable"
        json results_json "nullable"
        text error_message "nullable"
        datetime started_at "nullable"
        datetime completed_at "nullable"
        datetime created_at "server default current_timestamp"
        datetime updated_at "server default current_timestamp, onupdate"
    }
    REPORT {
        int id PK
        int analysis_history_id FK "analysis_histories.id, ON DELETE RESTRICT"
        int created_by_id FK "users.id, ON DELETE RESTRICT"
        string name "String(160)"
        string report_type "String(60)"
        string file_format "String(20)"
        string storage_key "String(1024), nullable"
        text description "nullable"
        datetime created_at "server default current_timestamp"
        datetime updated_at "server default current_timestamp, onupdate"
    }
    ACTIVITY_LOG {
        int id PK
        int user_id FK "users.id, ON DELETE SET NULL, nullable"
        int workspace_id FK "workspaces.id, ON DELETE SET NULL, nullable"
        string action "String(100)"
        string entity_type "String(80), nullable"
        string entity_id "String(64), nullable"
        json details_json "nullable"
        datetime created_at "server default current_timestamp"
    }
```

`USER` has one-to-many relationships to owned workspaces, uploaded datasets, requested analyses, created reports, and activity logs. `DATASET` belongs to one workspace and uploader and is referenced by analysis history. A `REPORT` belongs to an analysis history and its creator. Activity-log user and workspace references are nullable and use `SET NULL`; workspace/dataset/history/report ownership references use restrictive deletes as declared in the ORM. The composite unique constraint is `(owner_id, slug)` on workspaces; email and username are individually unique. The ORM includes indexes for common owner, dataset-history, report-history, and activity-history lookups, plus dataset uploader and analysis requester lookups. `TimestampMixin` supplies `created_at`/`updated_at` to every model except `ActivityLog`, which has only `created_at`.

## Data cleaning and analytics workflow

```mermaid
flowchart LR
    Upload[Upload CSV / XLS / XLSX] --> Validate[Validate type, signature, size, row/column limits]
    Validate --> Original[(Original private dataset file)]
    Original --> Profile[Quality profile and EDA context]
    Profile --> Preview[Select columns and cleaning options]
    Preview --> Signed[Signed preview tied to owned source]
    Signed --> Apply{Apply after owner/options validation}
    Apply --> Clean[Pandas cleaning copy]
    Clean --> Export[CSV or Excel derived version]
    Export --> Derived[(New dataset row and private file)]
    Derived --> Lineage[Lineage and audit summary]
    Original --> BI[EDA / BI / reports / prediction / insights]
    Derived --> BI
    Original --> SQLCatalog[Temporary read-only SQLite catalog]
```

Cleaning operates on a copy and saves the result as a new version. The source file is not overwritten. Analytics load and revalidate the selected stored dataset before calculating results. SQL Studio includes only dataset frames authorized and selected for that workspace.

## AI Assistant processing flow

```mermaid
flowchart TD
    Ask[Authenticated user asks question] --> Access[Verify conversation, dataset, and workspace ownership]
    Access --> Load[Load and validate selected private dataset]
    Load --> Local[Pandas intent handling and calculation]
    Local --> Clarify{Ambiguous or unsupported?}
    Clarify -->|Yes| Fallback[Return local clarification]
    Clarify -->|No| Ready{Provider configured with valid key?}
    Ready -->|No| LocalAnswer[Show verified local answer and fallback status]
    Ready -->|Yes| Privacy{Customer-level or sensitive values cannot be safely redacted?}
    Privacy -->|Yes| LocalAnswer
    Privacy -->|No| Payload[Send question, schema, aggregate answer/facts, safe context]
    Payload -. HTTPS .-> LLM[OpenAI-compatible Chat Completions]
    LLM --> Validate[Validate bounded JSON explanation; reject numeric additions]
    Validate -->|Valid| Explain[Store local calculated answer plus labeled LLM explanation]
    Validate -->|Error / timeout| LocalAnswer
```

Provider settings come from environment variables, not request form values. The provider receives no raw dataset rows or Plotly chart payload. Customer-level questions remain local; likely personal values are redacted before external processing. The existing local question handler determines the supported intent and calculates the values. The model is used only for a short explanation, not to execute SQL or replace the calculated answer. Provider status is configuration readiness, not a network health check.
