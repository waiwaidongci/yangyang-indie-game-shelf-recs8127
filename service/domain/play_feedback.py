"""Record post-install signals and derive bounded production ranking feedback."""
from collections import Counter
import json
from math import exp

from ..codec import encode
from ..errors import ServiceError
from .validation import instant, integer, one_of, token

OUTCOME_WEIGHTS = {'played_and_kept': 7, 'installation_failed': -14, 'removed_early': -9}
DAY = 86400
HORIZON = 30 * DAY


def configure(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS play_feedback_events(
            event_id TEXT PRIMARY KEY,
            commitment_id TEXT NOT NULL UNIQUE REFERENCES license_claims_ledger(commitment_id),
            item_id TEXT NOT NULL,
            item_revision INTEGER NOT NULL,
            request_id TEXT NOT NULL,
            request_revision INTEGER NOT NULL,
            audience TEXT NOT NULL,
            observed_at INTEGER NOT NULL,
            code TEXT NOT NULL,
            impact INTEGER NOT NULL CHECK(impact BETWEEN 1 AND 5),
            install TEXT NOT NULL,
            FOREIGN KEY(item_id,item_revision) REFERENCES bundle_catalog_revisions(item_id,revision),
            FOREIGN KEY(request_id,request_revision) REFERENCES player_profiles_revisions(request_id,revision)
        )
    """)
    columns = {row[1] for row in db.execute("PRAGMA table_info(play_feedback_events)")}
    if "install" not in columns:
        db.execute("ALTER TABLE play_feedback_events ADD COLUMN install TEXT NOT NULL DEFAULT '[]'")
    db.execute("""
        CREATE INDEX IF NOT EXISTS play_feedback_events_observations
        ON play_feedback_events(item_id, item_revision, observed_at)
    """)


def combination_key(install):
    """Canonical identity of an install combination within one supply revision."""
    return encode(sorted(install or []))


def public_event(row):
    event = dict(row)
    event["install"] = json.loads(event["install"])
    return event


def release_blocked_holds(db, item_id, revision, install, now):
    """Free still-unclaimed holds on a combination that failed to install.

    Committed claims keep their entitlement; only live holds release capacity.
    """
    rows = db.execute(
        "SELECT commitment_id,decision_details,updated_at FROM license_claims_ledger "
        "WHERE item_id=? AND item_revision=? AND state='held' AND expires_at>?",
        (item_id, revision, now),
    )
    for row in rows:
        held = combination_key(json.loads(row["decision_details"]).get("install"))
        if held == install:
            db.execute(
                "UPDATE license_claims_ledger SET state='released',updated_at=? WHERE commitment_id=?",
                (max(now, row["updated_at"]), row["commitment_id"]),
            )


def record(db, data):
    event_id = token(data["event_id"], "event_id")
    commitment = token(data["commitment_id"], "commitment_id")
    audience = token(data["audience"], "audience")
    code = one_of(data["code"], "code", tuple(OUTCOME_WEIGHTS))
    impact = integer(data.get("impact", 3), "impact", 1, 5)
    observed_at = instant(data["observed_at"], "observed_at")
    previous = db.execute("SELECT * FROM play_feedback_events WHERE event_id=?", (event_id,)).fetchone()
    if previous:
        dimensions = ("commitment_id", "audience", "code", "impact", "observed_at")
        if tuple(previous[column] for column in dimensions) == (commitment, audience, code, impact, observed_at):
            return {**public_event(previous), "changed": False}
        raise ServiceError(409, "outcome_conflict", "Event identifiers cannot be reassigned")
    booked = db.execute(
        "SELECT * FROM license_claims_ledger WHERE commitment_id=? AND audience=?", (commitment, audience)
    ).fetchone()
    if booked is None:
        raise ServiceError(404, "unknown_commitment", "No matching commitment for outcome recording")
    if booked["state"] != "committed":
        raise ServiceError(409, "outcome_not_ready", "Only committed bookings have outcomes")
    if not booked["updated_at"] <= observed_at <= booked["updated_at"] + HORIZON:
        raise ValueError("Feedback timestamp must be inside the post-commitment window")
    if db.execute("SELECT 1 FROM play_feedback_events WHERE commitment_id=?", (commitment,)).fetchone():
        raise ServiceError(409, "outcome_already_recorded", "Commitments accept one outcome")
    fields = ("item_id", "item_revision", "request_id", "request_revision")
    result = {field: booked[field] for field in fields}
    # The score attaches to the game combination that was actually claimed.
    install = sorted(json.loads(booked["decision_details"]).get("install") or [])
    key = combination_key(install)
    result.update(event_id=event_id, commitment_id=commitment, audience=audience,
                  observed_at=observed_at, code=code, impact=impact, install=install)
    db.execute("INSERT INTO play_feedback_events"
               "(event_id,commitment_id,item_id,item_revision,request_id,request_revision,"
               "audience,observed_at,code,impact,install) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
               (event_id, commitment, *(booked[field] for field in fields), audience,
                observed_at, code, impact, key))
    if code == "installation_failed":
        release_blocked_holds(db, booked["item_id"], booked["item_revision"], key, observed_at)
    return {**result, "changed": True}


def read(db, data):
    event_id = token(data["event_id"], "event_id")
    audience = token(data["audience"], "audience")
    row = db.execute("SELECT * FROM play_feedback_events WHERE event_id=? AND audience=?",
                     (event_id, audience)).fetchone()
    if row is None:
        raise ServiceError(404, "unknown_outcome", "No matching outcomes for that audience")
    return public_event(row)


def observations(db, item_id, version, now, install=None):
    if install is None:
        return db.execute("""
            SELECT code,impact,observed_at,install
            FROM play_feedback_events WHERE item_id=? AND item_revision=? AND observed_at BETWEEN ? AND ?
            ORDER BY observed_at DESC,event_id
            LIMIT 200
        """, (item_id, version, now - HORIZON, now)).fetchall()
    return db.execute("""
        SELECT code,impact,observed_at,install
        FROM play_feedback_events
        WHERE item_id=? AND item_revision=? AND install=? AND observed_at BETWEEN ? AND ?
        ORDER BY observed_at DESC,event_id
        LIMIT 200
    """, (item_id, version, combination_key(install), now - HORIZON, now)).fetchall()


def score(rows, now):
    weighted = 0.0
    mass = 0.0
    for row in rows:
        age = now - row["observed_at"]
        weight = exp(-age / (10 * DAY))
        mass += weight
        weighted += OUTCOME_WEIGHTS[row["code"]] * row["impact"] * weight
    # Neutral prior limits one early report from overriding hard eligibility.
    return round(weighted / (2.0 + mass))


def adjustment(db, item, now, install=None):
    rows = observations(db, item["item_id"], item["revision"], now, install)
    return score(rows, now)


def combination_blocked(db, item_id, revision, install, now):
    """An install failure on this supply revision stops the combination everywhere."""
    return db.execute(
        "SELECT 1 FROM play_feedback_events "
        "WHERE item_id=? AND item_revision=? AND install=? AND code='installation_failed' "
        "AND observed_at<=? LIMIT 1",
        (item_id, revision, combination_key(install), now),
    ).fetchone() is not None


def summary(db, data):
    now = instant(data["as_of"], "as_of")
    item_id = token(data["item_id"], "item_id")
    revision = integer(data["item_revision"], "item_revision", 1, 1000000)
    rows = observations(db, item_id, revision, now)
    codes = Counter(row["code"] for row in rows)
    groups = {}
    for row in rows:
        groups.setdefault(row["install"], []).append(row)
    combinations = [
        {"install": json.loads(key), "samples": len(group), "adjustment": score(group, now),
         "blocked": any(row["code"] == "installation_failed" for row in group)}
        for key, group in sorted(groups.items())
    ]
    return {"item_id": item_id, "item_revision": revision, "samples": len(rows),
            "codes": dict(codes), "adjustment": score(rows, now), "combinations": combinations}


def history(db, data):
    audience = token(data["audience"], "audience")
    until = instant(data["as_of"], "as_of")
    since = instant(data["since"], "since")
    limit = integer(data.get("limit", 25), "limit", 1, 100)
    if until < since:
        raise ValueError("Audit range ends before it begins")
    rows = db.execute("""
        SELECT event_id,commitment_id,item_id,item_revision,code,impact,observed_at,install
        FROM play_feedback_events WHERE audience=? AND observed_at BETWEEN ? AND ?
        ORDER BY observed_at DESC,event_id LIMIT ?
    """, (audience, since, until, limit))
    return {"audience": audience, "events": [public_event(row) for row in rows]}


def reconcile(db, data):
    """List completed operating records missing the feedback that informs the next release."""
    audience = token(data["audience"], "audience")
    now = instant(data["as_of"], "as_of")
    limit = integer(data.get("limit", 25), "limit", 1, 100)
    rows = db.execute("""
        SELECT b.commitment_id,b.item_id,b.item_revision,b.request_id,b.updated_at
        FROM license_claims_ledger b
        LEFT JOIN play_feedback_events e ON e.commitment_id=b.commitment_id
        WHERE b.audience=? AND b.state='committed' AND b.updated_at<=?
          AND e.event_id IS NULL
        ORDER BY b.updated_at,b.commitment_id LIMIT ?
    """, (audience, now, limit))
    missing = []
    for row in rows:
        report = dict(row)
        report["age_seconds"] = now - report["updated_at"]
        report["can_report"] = report["age_seconds"] <= HORIZON
        missing.append(report)
    return {"audience": audience, "outstanding": missing}
