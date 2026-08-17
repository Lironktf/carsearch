"""Generic alert system: rule evaluation + pluggable sinks (console, JSON file, webhook).

Adding Telegram/email later = implementing `AlertSink.send`.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from carsearch.config.settings import get_settings
from carsearch.database.engine import session_scope
from carsearch.database.schema import Alert, Listing, utcnow
from carsearch.logging_setup import get_logger
from carsearch.search.engine import parse_since
from carsearch.search.serialize import listing_summary

log = get_logger(__name__)


class AlertSink:
    name = "base"

    def send(self, alert: dict[str, Any]) -> bool:  # pragma: no cover - interface
        raise NotImplementedError


class ConsoleSink(AlertSink):
    name = "console"

    def send(self, alert: dict[str, Any]) -> bool:
        print(f"[ALERT:{alert['severity']}] {alert['rule']} #{alert.get('listing_id')} {alert['title']} :: " + "; ".join(alert.get("reasons", [])))
        return True


class JsonFileSink(AlertSink):
    name = "json"

    def __init__(self, path: Optional[Path] = None):
        self.path = path or (get_settings().data_dir / "alerts.jsonl")

    def send(self, alert: dict[str, Any]) -> bool:
        with self.path.open("a") as f:
            f.write(json.dumps(alert, default=str) + "\n")
        return True


class WebhookSink(AlertSink):
    name = "webhook"

    def __init__(self, url: Optional[str] = None):
        self.url = url or get_settings().webhook_url

    def send(self, alert: dict[str, Any]) -> bool:
        if not self.url:
            return False
        import httpx

        try:
            r = httpx.post(self.url, json=alert, timeout=15)
            return r.status_code < 300
        except Exception as e:  # noqa: BLE001
            log.warning("alert.webhook_failed", error=str(e))
            return False


def default_sinks() -> list[AlertSink]:
    sinks: list[AlertSink] = [ConsoleSink(), JsonFileSink()]
    if get_settings().webhook_url:
        sinks.append(WebhookSink())
    return sinks


DEFAULT_RULES: dict[str, Any] = {"price_drop_pct": 10.0, "min_deal_score": 70.0, "rare_manual": True, "new_listing": True}


def evaluate_rules(session: Session, row: Listing, *, rules: dict[str, Any], is_new: bool, events: list[dict[str, Any]], search_id: Optional[int], search_name: str, deal: Optional[dict[str, Any]] = None, score: Optional[dict[str, Any]] = None) -> list[dict[str, Any]]:
    """Return alert dicts (not yet persisted) triggered by this listing during a saved-search run."""
    rules = {**DEFAULT_RULES, **(rules or {})}
    out: list[dict[str, Any]] = []
    base = {"listing_id": row.id, "search_id": search_id, "search_name": search_name, "listing": listing_summary(row)}
    label = f"{row.year or ''} {row.make or ''} {row.model or ''} {row.trim or ''} ${row.price_cad:,.0f}" if row.price_cad else f"{row.year} {row.make} {row.model}"

    if is_new and rules.get("new_listing"):
        reasons = [f"new listing matching '{search_name}'"]
        if deal:
            reasons += deal.get("reasons", [])[:3]
        out.append({**base, "rule": "new_listing", "severity": "info", "title": f"New: {label}", "reasons": reasons, "risks": (deal or {}).get("risks", [])[:3]})

    for ev in events:
        if ev.get("type") == "price_drop" and ev.get("pct") is not None and abs(ev["pct"]) >= float(rules.get("price_drop_pct", 10)):
            out.append({**base, "rule": "price_drop", "severity": "warning", "title": f"Price drop {abs(ev['pct']):.0f}%: {label}", "reasons": [f"{ev.get('old')} → {ev.get('new')} ({ev['pct']}%)", f"total drops: {row.price_drop_count}"]})

    tp = rules.get("target_price") or rules.get("max_price")
    if tp and row.price_cad is not None and row.price_cad <= float(tp) and (is_new or any(e.get("type") == "price_drop" for e in events)):
        out.append({**base, "rule": "below_target_price", "severity": "warning", "title": f"At/below target ${float(tp):,.0f}: {label}", "reasons": [f"price ${row.price_cad:,.0f} <= target ${float(tp):,.0f}"]})

    if is_new and rules.get("rare_manual") and row.transmission == "manual":
        from carsearch.scoring.engine import model_knowledge

        kb = model_knowledge(row.make, row.model, row.generation, row.year, row.trim)
        if kb.get("enthusiast") or kb.get("desirability", 0) >= 7:
            out.append({**base, "rule": "rare_manual", "severity": "info", "title": f"Manual enthusiast car appeared: {label}", "reasons": ["manual transmission", f"enthusiast/desirable model ({kb.get('_source')} knowledge)"]})

    if deal and rules.get("min_deal_score") is not None and deal.get("deal_score", 0) >= float(rules["min_deal_score"]) and (is_new or events):
        out.append({**base, "rule": "deal_score", "severity": "warning", "title": f"Deal score {deal['deal_score']}: {label}", "reasons": deal.get("reasons", [])[:5], "risks": deal.get("risks", [])[:3], "confidence": deal.get("confidence")})

    if score and rules.get("min_project_score") is not None and score.get("total", 0) >= float(rules["min_project_score"]) and is_new:
        out.append({**base, "rule": "project_score", "severity": "info", "title": f"Project score {score['total']}: {label}", "reasons": [f"profile {score.get('profile')}"] + [f"{k}: {v['score']}/10" for k, v in list(score.get("components", {}).items())[:4]]})
    return out


def persist_and_dispatch(session: Session, alerts: list[dict[str, Any]], sinks: Optional[list[AlertSink]] = None, dedupe_hours: int = 24) -> list[dict[str, Any]]:
    sinks = default_sinks() if sinks is None else sinks
    delivered: list[dict[str, Any]] = []
    for a in alerts:
        key = f"{a['rule']}:{a.get('listing_id')}:{a.get('search_id')}:{a.get('title')}"
        recent = session.execute(select(Alert.id).where(Alert.dedupe_key == key, Alert.created_at >= utcnow() - timedelta(hours=dedupe_hours)).limit(1)).scalar()
        if recent:
            continue
        sent_to = []
        for sink in sinks:
            try:
                if sink.send(a):
                    sent_to.append(sink.name)
            except Exception as e:  # noqa: BLE001
                log.warning("alert.sink_failed", sink=sink.name, error=str(e))
        row = Alert(rule=a["rule"], severity=a.get("severity", "info"), listing_id=a.get("listing_id"), search_id=a.get("search_id"), title=a["title"], reasons=a.get("reasons", []), payload={k: v for k, v in a.items() if k not in ("title", "reasons", "rule", "severity")}, delivered_to=sent_to, dedupe_key=key)
        session.add(row)
        session.flush()
        delivered.append({**a, "id": row.id, "delivered_to": sent_to, "created_at": row.created_at.isoformat()})
    return delivered


def list_alerts(since: str = "7d", limit: int = 50, rule: Optional[str] = None, search_id: Optional[int] = None) -> list[dict[str, Any]]:
    since_dt = parse_since(since)
    with session_scope() as s:
        q = select(Alert).where(Alert.created_at >= since_dt)
        if rule:
            q = q.where(Alert.rule == rule)
        if search_id:
            q = q.where(Alert.search_id == search_id)
        rows = s.execute(q.order_by(Alert.created_at.desc()).limit(limit)).scalars().all()
        return [{"id": a.id, "created_at": a.created_at.isoformat(), "rule": a.rule, "severity": a.severity, "listing_id": a.listing_id, "search_id": a.search_id, "title": a.title, "reasons": a.reasons or [], "risks": (a.payload or {}).get("risks", []), "listing": (a.payload or {}).get("listing"), "delivered_to": a.delivered_to} for a in rows]
