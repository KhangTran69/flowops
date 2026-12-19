"""v1.4 connector framework and event-driven trigger management routes.

Admin surface (``/connectors``, ``/trigger-rules``) configures sources and
rules; the operator/webhook surface (``/events``) ingests canonical events,
and the per-connector webhook sink authenticates transport-level signatures
before handing deliveries to the shared ingestion pipeline in
``src.services.connectors``.
"""

from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from src import db
from src.auth import Actor
from src.deps import _actor_tenant, _admin_actor, _event_webhook_actor, _global_admin_actor
from src.services import connectors as connector_lib

router = APIRouter(tags=["connectors"])
MAX_EVENT_REQUEST_BYTES = 8 * 1024 * 1024
MAX_EVENTS_PER_BATCH = 100


async def _read_event_request_body(request: Request) -> bytes:
    """Read a bounded event body without buffering an untrusted full request."""
    content_length = request.headers.get("content-length")
    if content_length is not None:
        try:
            declared_length = int(content_length)
        except ValueError as error:
            raise HTTPException(
                status_code=400, detail="Invalid Content-Length."
            ) from error
        if declared_length < 0:
            raise HTTPException(status_code=400, detail="Invalid Content-Length.")
        if declared_length > MAX_EVENT_REQUEST_BYTES:
            raise HTTPException(
                status_code=413, detail="Event request body exceeds the 8 MiB limit."
            )

    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > MAX_EVENT_REQUEST_BYTES:
            raise HTTPException(
                status_code=413, detail="Event request body exceeds the 8 MiB limit."
            )
        body.extend(chunk)
    return bytes(body)


class ConnectorIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    connector_type: str = Field(pattern=r"^(jira|servicenow|slack|msteams|generic)$")
    tenant_key: str | None = Field(default=None, max_length=64)
    config: dict[str, Any] = Field(default_factory=dict)
    enabled: bool = True


class ConnectorOut(ConnectorIn):
    id: int
    kind: str
    last_polled_at: str | None = None


class ConnectorStatusOut(BaseModel):
    id: int
    name: str
    connector_type: str
    kind: str
    tenant_key: str | None
    enabled: bool
    incremental: bool
    failures: int
    last_batch: int
    last_polled_at: str | None
    watermark: str | None
    window_end: str | None
    continuation_pending: bool
    checkpoint_valid: bool


def _connector_status(record: db.ConnectorRecord) -> ConnectorStatusOut:
    # Never serialize config, provider tokens, digests or raw error payloads.
    import hashlib

    valid = True
    try:
        config = connector_lib._strict_poll_json(record.config_json or "{}")
        if not isinstance(config, dict):
            raise ValueError("Invalid connector configuration.")
    except (TypeError, ValueError, RecursionError):
        config = {}
        valid = False
    incremental = config.get("incremental_polling") is True
    try:
        raw_state = connector_lib._strict_poll_json(record.cursor_json or "{}")
        if not isinstance(raw_state, dict):
            raise ValueError("Invalid connector metadata.")
        if raw_state.get("cursor") is not None and not isinstance(raw_state["cursor"], str):
            raise ValueError("Invalid continuation.")
        if incremental:
            connector_lib.validate_incremental_checkpoint(record)
    except (TypeError, ValueError, RecursionError):
        valid = False
    state = connector_lib._poll_state(record)
    watermark = end = None
    try:
        watermark = connector_lib._watermark_time(state.get("watermark"))
        end = connector_lib._watermark_time(state.get("window_end"))
        if end is not None and watermark is not None and end <= watermark:
            valid = False
        if incremental and state["cursor"] is not None and end is None:
            valid = False
        if state.get("window_end") is not None or state.get("watermark") is not None or state["cursor"] is not None:
            valid = valid and state["config_digest"] == hashlib.sha256((record.config_json or "{}").encode()).hexdigest()
    except (ValueError, OverflowError):
        valid = False
    return ConnectorStatusOut(
        id=record.id, name=record.name, connector_type=record.connector_type, kind=record.kind,
        tenant_key=record.tenant_key, enabled=record.enabled, incremental=incremental,
        failures=state["failures"], last_batch=state["last_batch"],
        last_polled_at=record.last_polled_at.isoformat() if record.last_polled_at else None,
        watermark=watermark.isoformat() if valid and watermark else None,
        window_end=end.isoformat() if valid and end else None,
        continuation_pending=state["cursor"] is not None, checkpoint_valid=valid,
    )


class TriggerRuleIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    tenant_key: str | None = Field(default=None, max_length=64)
    source: str | None = Field(default=None, max_length=40)
    event_type: str = Field(default="*", min_length=1, max_length=80)
    predicate: str = Field(default="true", min_length=1, max_length=2000)
    action_type: str = Field(pattern=r"^(start_workflow|notify)$")
    request_type: str | None = Field(default=None, pattern=r"^(onboarding|offboarding)$")
    notify_url: str | None = Field(default=None, max_length=500)
    static_inputs: dict[str, Any] = Field(default_factory=dict)
    enabled: bool = True


class TriggerRuleOut(TriggerRuleIn):
    id: int
    fired_count: int


class EventIn(BaseModel):
    """One canonical event (the same envelope GenericJsonConnector accepts)."""

    source: str = Field(default="api", min_length=1, max_length=40)
    type: str = Field(min_length=1, max_length=80)
    id: str | None = Field(default=None, max_length=255)
    title: str = Field(default="", max_length=200)
    description: str = Field(default="")
    payload: dict[str, Any] = Field(default_factory=dict)
    tenant: str | None = Field(default=None, max_length=64)


def _to_normalized(item: EventIn) -> connector_lib.NormalizedEvent:
    import uuid

    return connector_lib.NormalizedEvent(
        source=item.source,
        event_type=item.type,
        external_id=item.id or uuid.uuid4().hex,
        payload=item.payload,
        tenant_key=item.tenant,
        title=item.title,
        description=item.description,
    )


def _connector_out(record: db.ConnectorRecord) -> ConnectorOut:
    return ConnectorOut(
        id=record.id,
        name=record.name,
        connector_type=record.connector_type,
        tenant_key=record.tenant_key,
        config=json.loads(record.config_json or "{}"),
        enabled=record.enabled,
        kind=record.kind,
        last_polled_at=record.last_polled_at.isoformat() if record.last_polled_at else None,
    )


def _rule_out(record: db.TriggerRuleRecord) -> TriggerRuleOut:
    try:
        inputs = json.loads(record.static_inputs_json or "{}")
    except json.JSONDecodeError:
        inputs = {}
    return TriggerRuleOut(
        id=record.id,
        name=record.name,
        tenant_key=record.tenant_key,
        source=record.source,
        event_type=record.event_type,
        predicate=record.predicate,
        action_type=record.action_type,
        request_type=record.request_type,
        notify_url=record.notify_url,
        static_inputs=inputs,
        enabled=record.enabled,
        fired_count=record.fired_count,
    )


def _validate_connector_config(
    connector_type: str, config: dict[str, Any], tenant_key: str | None
) -> None:
    missing = [
        key
        for key in connector_lib.REQUIRED_CONFIG_KEYS[connector_type]
        if not config.get(key)
    ]
    if missing:
        raise HTTPException(422, f"Connector config missing required keys: {missing}")
    for value in config.values():
        if not isinstance(value, (str, int, float, bool)) or len(str(value)) > 500:
            raise HTTPException(422, "Connector config values must be short scalars.")
    try:
        connector_lib.validate_connector_config(
            connector_type, config, tenant_key=tenant_key
        )
    except ValueError as error:
        raise HTTPException(422, str(error)) from error


# ---------------------------------------------------------------------------
# Connectors (admin)
# ---------------------------------------------------------------------------


@router.get("/connectors", response_model=list[ConnectorOut])
def list_connectors(
    actor: Actor = Depends(_admin_actor),
    session: Session = Depends(db.get_session),
) -> list[ConnectorOut]:
    tenant = _actor_tenant(actor)
    query = select(db.ConnectorRecord).order_by(db.ConnectorRecord.id)
    if tenant:
        query = query.where(db.ConnectorRecord.tenant_key == tenant)
    records = session.execute(query).scalars()
    return [_connector_out(r) for r in records]


@router.get("/connectors/status", response_model=list[ConnectorStatusOut])
def list_connector_status(
    offset: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=100),
    actor: Actor = Depends(_global_admin_actor), session: Session = Depends(db.get_session),
) -> list[ConnectorStatusOut]:
    """Global administrator checkpoint status without provider configuration."""
    rows = session.execute(select(db.ConnectorRecord).order_by(db.ConnectorRecord.id).offset(offset).limit(limit)).scalars()
    return [_connector_status(row) for row in rows]


@router.post(
    "/connectors", response_model=ConnectorOut, status_code=201
)
def create_connector(
    payload: ConnectorIn,
    actor: Actor = Depends(_admin_actor),
    session: Session = Depends(db.get_session),
) -> ConnectorOut:
    actor_tenant = _actor_tenant(actor)
    if actor_tenant:
        if payload.tenant_key and payload.tenant_key != actor_tenant:
            raise HTTPException(404, detail="Tenant mismatch.")
        payload.tenant_key = actor_tenant
    _require_active_tenant(session, payload.tenant_key)
    cls = connector_lib.CONNECTOR_REGISTRY.get(payload.connector_type)
    if cls is None:
        raise HTTPException(422, f"Unknown connector type: {payload.connector_type!r}")
    _validate_connector_config(
        payload.connector_type, payload.config, payload.tenant_key
    )
    record = db.ConnectorRecord(
        name=payload.name,
        connector_type=payload.connector_type,
        kind=cls.kind,
        tenant_key=payload.tenant_key,
        config_json=json.dumps(payload.config, separators=(",", ":")),
        enabled=payload.enabled,
    )
    session.add(record)
    session.flush()
    db.log_execution(
        session,
        run_id=record.name,
        action="connector.created",
        status="success",
        detail=f"id={record.id} type={record.connector_type} by={actor.subject}",
        actor_subject=actor.subject,
    )
    return _connector_out(record)


def _locked_connector(session: Session, connector_id: int, actor: Actor) -> db.ConnectorRecord:
    """Serialize operator changes against the poller's checkpoint transaction."""
    query = select(db.ConnectorRecord).where(db.ConnectorRecord.id == connector_id)
    tenant = _actor_tenant(actor)
    if tenant:
        query = query.where(db.ConnectorRecord.tenant_key == tenant)
    record = session.execute(query.with_for_update().execution_options(populate_existing=True)).scalar_one_or_none()
    if record is None:
        raise HTTPException(404, "Connector not found.")
    _require_connector_access(actor, record)
    return record


@router.put("/connectors/{connector_id}", response_model=ConnectorOut)
def update_connector(
    connector_id: int,
    payload: ConnectorIn,
    actor: Actor = Depends(_admin_actor),
    session: Session = Depends(db.get_session),
) -> ConnectorOut:
    record = _locked_connector(session, connector_id, actor)
    actor_tenant = _actor_tenant(actor)
    if actor_tenant:
        if payload.tenant_key and payload.tenant_key != actor_tenant:
            raise HTTPException(404, detail="Tenant mismatch.")
        payload.tenant_key = actor_tenant
    _require_active_tenant(session, payload.tenant_key)
    cls = connector_lib.CONNECTOR_REGISTRY.get(payload.connector_type)
    if cls is None:
        raise HTTPException(422, f"Unknown connector type: {payload.connector_type!r}")
    _validate_connector_config(
        payload.connector_type, payload.config, payload.tenant_key
    )
    if record.tenant_key != payload.tenant_key or record.connector_type != payload.connector_type:
        raise HTTPException(409, "Connector tenant and provider type are immutable; create a new connector.")
    record.name = payload.name
    record.connector_type = payload.connector_type
    record.kind = cls.kind
    record.tenant_key = payload.tenant_key
    # Reordering JSON keys or renaming the connector must not reset its cursor.
    current_config = json.dumps(json.loads(record.config_json or "{}"), sort_keys=True, separators=(",", ":"))
    new_config = json.dumps(payload.config, sort_keys=True, separators=(",", ":"))
    config_changed = current_config != new_config
    resumed = payload.enabled and not record.enabled
    if config_changed:
        record.config_json = new_config
        record.cursor_json = None
        record.last_polled_at = None
    elif resumed and record.kind == "polling":
        if payload.config.get("incremental_polling") is True:
            try:
                connector_lib.validate_incremental_checkpoint(record)
            except connector_lib.InvalidIncrementalCheckpoint as error:
                raise HTTPException(409, "Invalid checkpoint; review the full scan restart.") from error
        state = connector_lib._poll_state(record)
        state["failures"] = 0
        record.cursor_json = json.dumps(state)
        record.last_polled_at = None
    record.enabled = payload.enabled
    session.flush()
    db.log_execution(
        session, run_id=str(record.id), action="connector.updated", status="success",
        actor_subject=actor.subject,
        detail=f"id={record.id} config_changed={config_changed} enabled={record.enabled}",
    )
    return _connector_out(record)


@router.post("/connectors/{connector_id}/restart-scan", response_model=ConnectorOut)
def restart_connector_scan(
    connector_id: int,
    actor: Actor = Depends(_admin_actor),
    session: Session = Depends(db.get_session),
) -> ConnectorOut:
    """Reset a disabled polling connector's checkpoint without deleting events."""
    record = _locked_connector(session, connector_id, actor)
    if record.kind != "polling" or record.enabled:
        raise HTTPException(409, "Disable the polling connector before restarting its scan.")
    record.cursor_json = None
    record.last_polled_at = None
    db.log_execution(
        session, run_id=str(record.id), action="connector.scan_restarted", status="success",
        actor_subject=actor.subject, detail=f"id={record.id} type={record.connector_type}",
    )
    session.flush()
    return _connector_out(record)


@router.post("/connectors/{connector_id}/restart-window", response_model=ConnectorOut)
def restart_connector_window(
    connector_id: int,
    actor: Actor = Depends(_admin_actor),
    session: Session = Depends(db.get_session),
) -> ConnectorOut:
    """Discard an unusable page token without discarding a completed watermark."""
    record = _locked_connector(session, connector_id, actor)
    config = json.loads(record.config_json or "{}")
    if record.kind != "polling" or record.enabled or config.get("incremental_polling") is not True:
        raise HTTPException(409, "Disable an incremental polling connector before restarting its window.")
    try:
        connector_lib.validate_incremental_checkpoint(record)
    except connector_lib.InvalidIncrementalCheckpoint as error:
        raise HTTPException(409, "Invalid checkpoint; review the full scan restart.") from error
    state = connector_lib._poll_state(record)
    if state.get("window_end") is None:
        raise HTTPException(409, "No incomplete incremental window to restart.")
    # Do not allow a token from an old configuration to be revived.
    import hashlib
    if state.get("config_digest") != hashlib.sha256((record.config_json or "{}").encode()).hexdigest():
        raise HTTPException(409, "Checkpoint configuration mismatch; review the full scan restart.")
    state.update(cursor=None, failures=0, last_batch=0)
    record.cursor_json = json.dumps(state)
    record.last_polled_at = None
    db.log_execution(
        session, run_id=str(record.id), action="connector.window_restarted",
        status="success", actor_subject=actor.subject,
        detail=f"id={record.id} type={record.connector_type}",
    )
    session.flush()
    return _connector_out(record)


@router.post("/connectors/{connector_id}/recover-window", response_model=ConnectorStatusOut)
def recover_connector_window(
    connector_id: int,
    actor: Actor = Depends(_global_admin_actor),
    session: Session = Depends(db.get_session),
) -> ConnectorStatusOut:
    """Recover a disabled incremental connector without exposing its configuration."""
    record = _locked_connector(session, connector_id, actor)
    if not _connector_status(record).checkpoint_valid:
        raise HTTPException(409, "Invalid checkpoint; review the full scan restart.")
    restart_connector_window(connector_id, actor, session)
    return _connector_status(record)


@router.delete("/connectors/{connector_id}")
def delete_connector(
    connector_id: int,
    actor: Actor = Depends(_admin_actor),
    session: Session = Depends(db.get_session),
) -> dict[str, bool]:
    record = _locked_connector(session, connector_id, actor)
    db.log_execution(
        session, run_id=str(record.id), action="connector.deleted", status="success",
        actor_subject=actor.subject, detail=f"id={record.id} type={record.connector_type}",
    )
    session.delete(record)
    return {"deleted": True}


@router.post("/connectors/poll", status_code=200)
def poll_now(
    actor: Actor = Depends(_admin_actor),
) -> dict[str, int]:
    """Poll every enabled polling connector once, inline."""
    return {"ingested": connector_lib.poll_all_connectors(tenant_key=_actor_tenant(actor))}


@router.post("/connectors/{connector_id}/webhook", status_code=201)
async def connector_webhook(
    connector_id: int,
    request: Request,
    session: Session = Depends(db.get_session),
    webhook_actor: Actor = Depends(_event_webhook_actor),
) -> dict[str, Any]:
    """Per-connector webhook sink for pushed (webhook-kind) sources.

    Slack deliveries are verified against the signing secret when one is
    configured; other sinks accept the canonical envelope directly.
    """
    import json as _json

    record = session.get(db.ConnectorRecord, connector_id)
    if record is None:
        raise HTTPException(404, "Connector not found.")
    if record.tenant_key != webhook_actor.tenant_key:
        raise HTTPException(404, "Connector not found.")
    if not record.enabled:
        raise HTTPException(404, "Connector not found.")

    # Delivery-mode check first (kind is stored on the record itself), so a
    # polled connector answers 405 even when its secrets are unavailable.
    registered = connector_lib.CONNECTOR_REGISTRY.get(record.connector_type)
    if registered is None or registered.kind != "webhook":
        raise HTTPException(405, f"Connector '{record.name}' is polled, not pushed.")

    try:
        connector = connector_lib.build_connector(
            record.connector_type,
            json.loads(record.config_json),
            tenant_key=record.tenant_key,
        )
    except ValueError as error:
        # Configured but secret env missing -> service unavailable, not a crash.
        raise HTTPException(503, str(error)) from error

    body = await _read_event_request_body(request)
    verifier = getattr(connector, "verify_webhook", None)
    if verifier is not None and not verifier(request, body):
        raise HTTPException(401, "Webhook signature verification failed.")
    try:
        payload = _json.loads(body or b"{}")
    except (_json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise HTTPException(400, "Request body is not valid JSON.") from exc

    # Slack's Events API verifies the callback URL before sending events.
    # Keep the existing tenant credential and signature checks above; this
    # handshake must never create an event or echo an unsigned challenge.
    if isinstance(connector, connector_lib.SlackConnector) and isinstance(payload, dict) and payload.get("type") == "url_verification":
        challenge = payload.get("challenge")
        if not isinstance(challenge, str) or not challenge or len(challenge) > 1024:
            raise HTTPException(422, "Invalid Slack URL verification challenge.")
        return PlainTextResponse(challenge, status_code=200)  # type: ignore[return-value]

    try:
        events = connector.parse_webhook(payload)
    except (TypeError, ValueError) as error:
        raise HTTPException(422, "Invalid connector event envelope.") from error
    if len(events) > MAX_EVENTS_PER_BATCH:
        raise HTTPException(
            status_code=413, detail="Event batch exceeds the 100-event limit."
        )
    events = [
        connector_lib.NormalizedEvent(
            source=event.source,
            event_type=event.event_type,
            external_id=event.external_id,
            payload=event.payload,
            # Connector identity is authoritative; never derive tenant scope
            # from the webhook body, especially for a global connector.
            tenant_key=record.tenant_key,
            connector_id=record.id,
            title=event.title,
            description=event.description,
        )
        for event in events
    ]
    results = connector_lib.ingest_events(session, events)
    return {"received": len(results), "results": results}


# ---------------------------------------------------------------------------
# Trigger rules (admin)
# ---------------------------------------------------------------------------


def _require_rule_access(actor: Actor, record: db.TriggerRuleRecord) -> None:
    tenant = _actor_tenant(actor)
    if tenant and record.tenant_key != tenant:
        raise HTTPException(status_code=404, detail="Trigger rule not found.")


def _require_connector_access(actor: Actor, record: db.ConnectorRecord) -> None:
    tenant = _actor_tenant(actor)
    if tenant and record.tenant_key != tenant:
        raise HTTPException(status_code=404, detail="Connector not found.")


def _require_active_tenant(session: Session, tenant_key: str | None) -> None:
    if tenant_key is None:
        return
    tenant = session.get(db.TenantRecord, tenant_key)
    if tenant is None or not tenant.active:
        raise HTTPException(422, f"Unknown or inactive tenant: {tenant_key}")


@router.get("/trigger-rules", response_model=list[TriggerRuleOut])
def list_trigger_rules(
    actor: Actor = Depends(_admin_actor),
    session: Session = Depends(db.get_session),
) -> list[TriggerRuleOut]:
    tenant = _actor_tenant(actor)
    query = select(db.TriggerRuleRecord).order_by(db.TriggerRuleRecord.id)
    if tenant:
        query = query.where(db.TriggerRuleRecord.tenant_key == tenant)
    records = session.execute(query).scalars()
    return [_rule_out(r) for r in records]


@router.post("/trigger-rules", response_model=TriggerRuleOut, status_code=201)
def create_trigger_rule(
    payload: TriggerRuleIn,
    actor: Actor = Depends(_admin_actor),
    session: Session = Depends(db.get_session),
) -> TriggerRuleOut:
    actor_tenant = _actor_tenant(actor)
    if actor_tenant:
        if payload.tenant_key and payload.tenant_key != actor_tenant:
            raise HTTPException(404, detail="Tenant mismatch.")
        payload.tenant_key = actor_tenant
    if payload.tenant_key:
        tenant = session.get(db.TenantRecord, payload.tenant_key)
        if tenant is None or not tenant.active:
            raise HTTPException(422, f"Unknown or inactive tenant: {payload.tenant_key}")
    connector_lib.validate_rule_shape(
        payload.predicate,
        payload.action_type,
        payload.request_type,
        payload.notify_url,
        json.dumps(payload.static_inputs),
        tenant_key=payload.tenant_key,
        session=session,
    )
    duplicate = session.execute(
        select(db.TriggerRuleRecord).where(
            db.TriggerRuleRecord.name == payload.name,
            db.TriggerRuleRecord.tenant_key.is_(None)
            if payload.tenant_key is None
            else db.TriggerRuleRecord.tenant_key == payload.tenant_key,
        )
    ).scalar_one_or_none()
    if duplicate is not None:
        raise HTTPException(409, "A rule with this name already exists for that tenant scope.")
    record = db.TriggerRuleRecord(
        name=payload.name,
        tenant_key=payload.tenant_key,
        source=payload.source,
        event_type=payload.event_type,
        predicate=payload.predicate,
        action_type=payload.action_type,
        request_type=payload.request_type,
        static_inputs_json=json.dumps(payload.static_inputs),
        notify_url=payload.notify_url,
        enabled=payload.enabled,
    )
    session.add(record)
    session.flush()
    db.log_execution(
        session,
        run_id=payload.name,
        action="trigger_rule.created",
        status="success",
        detail=f"id={record.id} action={record.action_type} by={actor.subject}",
    )
    return _rule_out(record)


@router.put("/trigger-rules/{rule_id}", response_model=TriggerRuleOut)
def update_trigger_rule(
    rule_id: int,
    payload: TriggerRuleIn,
    actor: Actor = Depends(_admin_actor),
    session: Session = Depends(db.get_session),
) -> TriggerRuleOut:
    record = session.get(db.TriggerRuleRecord, rule_id)
    if record is None:
        raise HTTPException(404, "Trigger rule not found.")
    _require_rule_access(actor, record)
    actor_tenant = _actor_tenant(actor)
    if actor_tenant:
        if payload.tenant_key and payload.tenant_key != actor_tenant:
            raise HTTPException(404, detail="Tenant mismatch.")
        # PUT is a full replacement, but callers may omit this optional field.
        # Keep the rule scoped to the authenticated tenant so it cannot become
        # a global rule after a tenant-scoped update.
        payload.tenant_key = actor_tenant
    connector_lib.validate_rule_shape(
        payload.predicate,
        payload.action_type,
        payload.request_type,
        payload.notify_url,
        json.dumps(payload.static_inputs),
        tenant_key=payload.tenant_key,
        session=session,
    )
    record.name = payload.name
    record.tenant_key = payload.tenant_key
    record.source = payload.source
    record.event_type = payload.event_type
    record.predicate = payload.predicate
    record.action_type = payload.action_type
    record.request_type = payload.request_type
    record.static_inputs_json = json.dumps(payload.static_inputs)
    record.notify_url = payload.notify_url
    record.enabled = payload.enabled
    session.flush()
    return _rule_out(record)


@router.delete("/trigger-rules/{rule_id}")
def delete_trigger_rule(
    rule_id: int,
    actor: Actor = Depends(_admin_actor),
    session: Session = Depends(db.get_session),
) -> dict[str, bool]:
    record = session.get(db.TriggerRuleRecord, rule_id)
    if record is None:
        raise HTTPException(404, "Trigger rule not found.")
    _require_rule_access(actor, record)
    session.delete(record)
    return {"deleted": True}


# ---------------------------------------------------------------------------
# Event ingestion
# ---------------------------------------------------------------------------


@router.post("/events", status_code=201)
async def ingest_events_api(
    request: Request,
    webhook_actor: Actor = Depends(_event_webhook_actor),
    session: Session = Depends(db.get_session),
) -> dict[str, Any]:
    """Ingest one canonical event, a list of them, or an envelope batch.

    Trigger rules fire synchronously; ticket intake is NOT implied here —
    use /webhooks/intake for tickets, /events for signal-driven automation.
    Reads the raw body so both JSON objects and lists are accepted.
    """
    import json as _json

    try:
        payload = _json.loads(await _read_event_request_body(request) or b"{}")
    except (_json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise HTTPException(400, "Request body is not valid JSON.") from exc
    if isinstance(payload, list):
        items = payload
    elif isinstance(payload, dict) and "events" in payload:
        items = payload["events"]
        if not isinstance(items, list):
            raise HTTPException(422, "The events field must be a list.")
    elif isinstance(payload, dict) and "type" in payload:
        items = [payload]
    else:
        raise HTTPException(422, "Provide {'events': [...]} or a single event object.")
    if len(items) > MAX_EVENTS_PER_BATCH:
        raise HTTPException(
            status_code=413, detail="Event batch exceeds the 100-event limit."
        )
    events = []
    for item in items:
        try:
            parsed = EventIn.model_validate(item)
        except ValidationError as error:
            raise HTTPException(
                422, "Each event must match the event schema."
            ) from error
        if parsed.tenant and parsed.tenant != webhook_actor.tenant_key:
            raise HTTPException(403, "Event tenant does not match webhook identity.")
        if webhook_actor.tenant_key is None and parsed.tenant:
            raise HTTPException(403, "Global webhook credentials cannot submit tenant events.")
        event = _to_normalized(parsed)
        events.append(
            connector_lib.NormalizedEvent(
                source=event.source,
                event_type=event.event_type,
                external_id=event.external_id,
                payload=event.payload,
                tenant_key=webhook_actor.tenant_key,
                title=event.title,
                description=event.description,
            )
        )
    if not events:
        raise HTTPException(422, "No events in payload.")
    summaries = connector_lib.ingest_events(session, events)
    return {
        "received": len(events),
        "results": summaries,
    }
