# Microsoft Teams connector setup

Use an isolated test tenant and an approved Teams workflow or bridge to send events to the authenticated FlowOps connector webhook. Supply a stable string id and text or message field. The existing adapter consumes a pushed JSON card; it is not a Microsoft Graph polling adapter. Use the tenant-scoped webhook credential through the approved HTTPS gateway and do not put credentials into JSON bodies.

Sandbox acceptance: verify a test card, duplicate ID replay, malformed ID rejection, credential failure, tenant isolation and rule scope. Validate actual Teams bridge delivery separately; the offline adapter tests do not prove live delivery. See [connector-delivery.md](connector-delivery.md).
