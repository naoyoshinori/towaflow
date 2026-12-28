# Personal Access Tokens

Personal access tokens let scripts, external clients, or another browser access TowaFlow with a specific **role** (`viewer`, `user`, or `admin`), **Workspace scope**, and optional **expiration**. Unlike the startup launch token printed by `towaflow start` (which grants full permissions and changes on every restart), personal access tokens are persisted and can be scoped, revoked, and deleted individually.

Open **Settings → Security → Personal access tokens** to manage tokens (requires the `admin` role or the startup launch token).

## Create a token

1. Select **New**.
2. Configure the token:
   - **Name**: A unique name for the token (3 to 32 letters and digits). A name becomes available again if the token record is deleted.
   - **Role**: Choose `viewer`, `user`, or `admin`.
   - **Workspaces**: Keep **Every Workspace (`*`)** checked or select one or more specific Workspaces. `admin` tokens always apply to every Workspace (`*`).
   - **Expires**: Optional expiration date and time. Leave empty for a token that never expires.
3. Select **Create**.
4. Copy the secret from the one-time modal (**Copy**, then **Done**). TowaFlow displays the secret once and stores only its SHA-256 hash.

## Use a token

- **Web UI (another browser)**: Paste the token into TowaFlow's **Sign in** page. TowaFlow exchanges it for an HttpOnly browser session cookie; revoking or expiring the token ends that session immediately.
- **Scripts and external clients**: Send the token in the `Authorization: Bearer <token>` header to `/api/v1/...`. See [Security](design/security.md) and [Web API v1](generated/web-api-v1.md) for API details.

## Roles and Workspace scope

| Role | Allows |
| --- | --- |
| `viewer` | Read-only access inside allowed Workspaces (Tasks, Chats, Queues, Jobs, logs, and Workflow summaries), plus read-only access to Knowledge, Presets, Agent Tool summaries, and UI preferences |
| `user` | Everything `viewer` can do, plus creating/editing Tasks, Chats, Jobs, Queues, Workflows, Workspace settings, permission rules, Knowledge, Presets, and UI preferences |
| `admin` | Always applies to every Workspace (`*`). Everything `user` can do across all Workspaces, plus creating Workspaces, managing Agent Tools, Runtime settings, Security Log, and Personal access tokens |

- **Scoped access**: Requests to Workspaces outside a token's scope appear as not found.
- **Command visibility**: Full Agent Tool commands are visible only to `admin`; full Workflow commands are visible to `user` and `admin`.

## Inspect, revoke, and delete tokens

Filter tokens by keyword or status, and use the icons at the right end of each row to manage them:

- **Inspect**: View creation time, expiration, revocation time, and last-used timestamp.
- **Revoke**: Immediately disables an **Active** token and ends any browser sessions created from it.
- **Delete**: Permanently removes a **Revoked** or **Expired** token record (active tokens must be revoked first).

Creation, revocation, and deletion are all recorded in the [Security Log](security-log.md).
