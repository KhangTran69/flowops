# Generic JSON connector setup

Create a disabled connector in an isolated tenant, configure the authorized producer to use the authenticated HTTPS connector webhook, and review rules before enabling. Send a stable string id, type, source, and object payload using the existing canonical event envelope. The connector's assigned tenant is authoritative. Do not put secrets or real personal data in test payloads.

Sandbox acceptance: verify one event, a replay of its ID, different event IDs, malformed payloads, cross-tenant attempts, and authenticated rejection. Compare persisted fingerprints and workflow effects. This push adapter has no polling cursor. See [connector-delivery.md](connector-delivery.md).
