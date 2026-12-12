# Slack connector setup

Use an isolated Slack app and test workspace. Configure only approved Events API subscriptions, a tenant-scoped FlowOps webhook credential, and the server-managed signing_secret_env reference (FLOWOPS_CONNECTOR_SLACK_SIGNING_SECRET, or FLOWOPS_TENANT_<KEY>_CONNECTOR_SLACK_SIGNING_SECRET). Configure the existing connector webhook route through the approved HTTPS gateway. Never expose the signing secret or shared webhook credential. Slack is push-based; there is no polling cursor.

Sandbox acceptance: validate signature and timestamp checks, URL verification handling, a test message, stable event replay, expired signatures, bot-message filtering and tenant isolation. Check that duplicate deliveries create no extra workflow action. Use [connector-delivery.md](connector-delivery.md) for recovery. CI does not connect to Slack.
