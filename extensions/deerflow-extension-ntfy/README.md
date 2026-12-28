# ntfy completion notifications

An operator-installed DeerFlow extension that posts one ntfy push when a
lead-agent run finishes (including background runs whose browser tab was
closed). No core changes required.

## Setup

Set `NTFY_URL` (full topic URL, e.g. `https://notifikasi.taukeke.com/pi`) and
optionally `NTFY_TOKEN` in the Gateway environment (`.env`), then add to
`config.yaml`:

```yaml
plugins:
  - use: deerflow_extension_ntfy:install
    name: ntfy-notifier
    config:
      app_url: http://localhost:2026
```

`config.url` and `config.token` override the environment values. `app_url`
adds a link to the thread in the notification body. Notifications are
best-effort: delivery failures are logged and never fail the agent run.

The middleware is registered for `AgentScope.LEAD` only, so subagent runs do
not generate pings, and deduplicated per run so re-entries do not double-post.
