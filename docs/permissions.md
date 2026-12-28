# Permissions

By default, every Agent permission request pauses and asks for your approval so you stay in control of commands and file edits. When you choose **Allow always** on a permission prompt (requires the `user` or `admin` role in that Workspace), TowaFlow saves a rule for that Workspace so matching requests from ACP Agents are approved automatically without interrupting your work.

## Manage saved rules

Open **Settings → Current workspace → Permissions** to review saved rules (**Type**, **Permission**, and **Added**).

- Every new Workspace starts with default rules for TowaFlow's built-in Task and Knowledge tools.
- Select **Delete** on any rule to revoke it and require approval again on future requests.

## Scope and safety

- **Where rules apply**: Saved rules apply to ACP Agents running in Chats and Jobs of that Workspace. Every auto-approved request is still recorded in the [Security Log](security-log.md).
- **Protected paths**: Rules match specific tools, commands, or file paths inside the working directory; edits outside the working directory or inside `.git` / `.towaflow` always ask for approval.
- **Trust boundary**: In host mode, Agents run directly on your machine without a sandbox; even in Docker mode, save **Allow always** rules only for Agents and Workspaces you trust (see [Security Policy](../SECURITY.md)).
