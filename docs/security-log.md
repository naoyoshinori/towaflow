# Security Log

**Settings → Security → Security log** provides a read-only audit log of security, configuration, and execution events across your entire TowaFlow installation. Viewing the Security Log requires the `admin` role or the startup launch token (see [Personal Access Tokens](api-tokens.md)).

## What is recorded

- **Access and permissions**: Personal Access Token creation and revocation, ACP Agent permission approvals and auto-approvals (`Allow always`), and saved permission rule changes.
- **Configuration**: Changes to Workspaces, Agent Tools, Presets, Workflows, General preferences, and Runtime settings.
- **Work and runs**: Creation, updates, and lifecycle events for Tasks, Knowledge, Queues, and Jobs.
- **Privacy**: Sensitive values—such as token secrets—are never written to the Security Log; only safe metadata (such as token names or byte counts) is recorded.

## Search and inspect events

- **Search and filter**: Search matches text across **Event**, **Who**, **Client**, and each entry's JSON **Detail** payload. Narrow results by time range (including **Custom…** date/time ranges) or sort by any column.
- **Inspect details**: Select the view icon on any row to inspect the full formatted JSON **Detail** payload.
- **Programmatic access**: Administrators can also query audit entries via `GET /api/v1/audit` (see [Web API v1](generated/web-api-v1.md)).
