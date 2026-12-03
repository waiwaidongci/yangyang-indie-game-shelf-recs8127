"""Build and explain a durable personalized bundle slate with live supply and policy versions."""
import json
from collections import Counter

from ..codec import encode, payload_hash
from ..errors import ServiceError
from . import bundle_catalog as supply, player_profiles as profiles, play_feedback as feedback
from .validation import instant, integer, token


def configure(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS install_plans_decisions(
            decision_id TEXT PRIMARY KEY,
            request_id TEXT NOT NULL,
            request_revision INTEGER NOT NULL,
            audience TEXT NOT NULL,
            as_of INTEGER NOT NULL,
            valid_until INTEGER NOT NULL CHECK(valid_until > as_of),
            candidates TEXT NOT NULL,
            exclusions TEXT NOT NULL,
            digest TEXT NOT NULL,
            FOREIGN KEY(request_id, request_revision)
                REFERENCES player_profiles_revisions(request_id, revision)
        )
    """)
    db.execute("""
        CREATE INDEX IF NOT EXISTS install_plans_decisions_request
        ON install_plans_decisions(request_id, audience, as_of)
    """)


def selection(spec, criteria):
    """Keep games that can be installed by this shopper and accumulate reasons."""
    rejections = Counter()
    games = []
    owned = set(criteria["installed"])
    blocked = set(criteria["blocked_themes"])
    for game in spec["games"]:
        if game["game"] in owned:
            rejections["owned"] += 1
        elif criteria["platform"] not in game["platforms"]:
            rejections["unsupported_platform"] += 1
        elif game["age"] > criteria["max_age"] or blocked.intersection(game["themes"]):
            rejections["profile_restriction"] += 1
        elif game["size_mb"] > criteria["space_mb"]:
            rejections["too_large"] += 1
        else:
            games.append(game)
    return games, dict(rejections)


def installing(games, space, interests):
    """Recommend a fit under storage capacity using a Pareto frontier."""
    best = {0: (0, ())}
    for game in games:
        affinity = 1 + sum(interests.get(theme, 0) for theme in game["themes"])
        for size, (score, names) in list(best.items()):
            expanded = size + game["size_mb"]
            if expanded > space:
                continue
            plan = (score + affinity, (*names, game["game"]))
            current = best.get(expanded)
            if current is None or plan[0] > current[0] or (plan[0] == current[0] and plan[1] < current[1]):
                best[expanded] = plan
        frontier = {}
        maximum = -1
        for size, plan in sorted(best.items()):
            if plan[0] > maximum:
                frontier[size] = plan
                maximum = plan[0]
        best = frontier
    size = max(best)
    score, names = best[size]
    return list(names), size, score


def measure(spec, criteria, now):
    if criteria["channel"] not in spec["channels"] or not spec["available"][0] <= now < spec["available"][1]:
        return "listing_unavailable"
    if spec["access"] != "public" and spec["access"] not in criteria["entitlements"]:
        return "entitlement_required"
    if spec["price"] > criteria["budget"]:
        return "bundle_budget"
    games, rejections = selection(spec, criteria)
    if not games:
        return "no_playable_games"
    chosen, size, affinity = installing(games, criteria["space_mb"], criteria["interests"])
    themes = set(theme for game in games if game["game"] in chosen for theme in game["themes"])
    return {
        "components": {"affinity": affinity, "theme_variety": min(24, len(themes) * 4),
                       "price_value": max(0, 20 - spec["price"] // 25)},
        "details": {"install": chosen, "download_mb": size, "game_exclusions": rejections},
    }


def playable_breakdown(db, data):
    request = profiles.read(db, data)
    now = instant(data["as_of"], "as_of")
    profiles.require_live(request, now)
    item = supply.get(db, token(data["item_id"], "item_id"))
    if item["market"] != request["market"] or item["status"] != "available":
        return {"eligible": False, "reason": "listing_unavailable"}
    result = measure(item["spec"], request["criteria"], now)
    if isinstance(result, str):
        return {"eligible": False, "reason": result}
    return {"eligible": True, **result["details"]}


def require_retained_details(previous, current, now):
    if any(previous.get(key) != current.get(key) for key in ('install',)):
        raise ServiceError(409, "decision_details_changed", "The saved recommendation must be regenerated")



def available_units(db, item, now):
    used = db.execute("""
        SELECT coalesce(sum(units),0) FROM license_claims_ledger
        WHERE item_id=? AND (
            state='committed' OR
            (state='held' AND expires_at>? AND item_revision=?)
        )
    """, (item["item_id"], now, item["revision"])).fetchone()[0]
    return max(0, item["capacity"] - used)


def evaluate(db, request, now):
    candidates = []
    exclusions = Counter()
    for item in supply.latest(db, request["market"]):
        if item["status"] != "available":
            exclusions[item["status"]] += 1
            continue
        remaining = available_units(db, item, now)
        if remaining < request["units"]:
            exclusions["capacity"] += 1
            continue
        assessment = measure(item["spec"], request["criteria"], now)
        if isinstance(assessment, str):
            exclusions[assessment] += 1
            continue
        install = assessment["details"]["install"]
        if feedback.combination_blocked(db, item["item_id"], item["revision"], install, now):
            exclusions["installation_failed"] += 1
            continue
        components = assessment["components"]
        components["operating_history"] = feedback.adjustment(db, item, now, install)
        candidates.append({"item_id": item["item_id"], "item_revision": item["revision"],
                           "score": sum(components.values()), "remaining": remaining,
                           "components": components, "details": assessment["details"]})
    candidates.sort(key=lambda candidate: (-candidate["score"], candidate["item_id"]))
    return candidates, dict(exclusions)


EXPLORATION_RATE = 0.1


def exploration_draw(seed):
    """Deterministic 90/10 lottery so retrying one list issuance never redraws."""
    digest = payload_hash(["shelf-exploration", seed])
    return int(digest[:16], 16) / 16**16, int(digest[16:32], 16)


def claimed_combinations(db, item_id, revision):
    rows = db.execute(
        "SELECT decision_details FROM license_claims_ledger "
        "WHERE item_id=? AND item_revision=? AND state='committed'",
        (item_id, revision),
    )
    return {feedback.combination_key(json.loads(row["decision_details"]).get("install"))
            for row in rows}


def explore(db, candidates, seed):
    """Nine in ten lists lead with the best score; one in ten tries an unclaimed combination."""
    roll, spin = exploration_draw(seed)
    if roll >= EXPLORATION_RATE:
        return candidates
    unclaimed = [candidate for candidate in candidates
                 if feedback.combination_key(candidate["details"]["install"])
                 not in claimed_combinations(db, candidate["item_id"], candidate["item_revision"])]
    if not unclaimed:
        return candidates
    pick = unclaimed[spin % len(unclaimed)]
    rest = [candidate for candidate in candidates if candidate is not pick]
    return [{**pick, "explored": True}, *rest]


def read(db, data):
    identity = token(data["decision_id"], "decision_id")
    audience = token(data["audience"], "audience")
    row = db.execute(
        "SELECT * FROM install_plans_decisions WHERE decision_id=? AND audience=?", (identity, audience)
    ).fetchone()
    if row is None:
        raise ServiceError(404, "unknown_decision", f"No personalized bundle slate for that audience")
    decision = dict(row)
    decision["candidates"] = json.loads(decision["candidates"])
    decision["exclusions"] = json.loads(decision["exclusions"])
    return public_result(decision)


def public_result(decision):
    result = {key: value for key, value in decision.items() if key not in {"audience", "digest"}}
    result["item_ids"] = [candidate["item_id"] for candidate in result["candidates"]]
    return result


def issue(db, data):
    identity = token(data["decision_id"], "decision_id")
    audience = token(data["audience"], "audience")
    request_id = token(data["request_id"], "request_id")
    now = instant(data["as_of"], "as_of")
    limit = integer(data.get("limit", 5), "limit", 1, 25)
    expected = data.get("request_revision")
    if expected is not None:
        expected = integer(expected, "request_revision", 1, 1000000)
    criteria_key = payload_hash([audience, request_id, now, limit, expected])
    stored = db.execute("SELECT audience,digest FROM install_plans_decisions WHERE decision_id=?",
                        (identity,)).fetchone()
    if stored:
        if tuple(stored) != (audience, criteria_key):
            raise ServiceError(409, "decision_conflict", "Decision identifiers cannot be reused")
        return read(db, data)
    request = profiles.authorize(profiles.get(db, request_id), audience)
    profiles.require_live(request, now)
    if expected is not None and expected != request["revision"]:
        raise ServiceError(409, "stale_request", "Refresh the player profile first")
    candidates, exclusions = evaluate(db, request, now)
    expiry = min(now + 300, request["valid_until"])
    candidates = explore(db, candidates, identity)[:limit]
    db.execute("INSERT INTO install_plans_decisions VALUES(?,?,?,?,?,?,?,?,?)",
               (identity, request_id, request["revision"], audience, now, expiry,
                encode(candidates), encode(exclusions), criteria_key))
    return read(db, data)


def diagnose(db, data):
    request = profiles.read(db, data)
    now = instant(data["as_of"], "as_of")
    profiles.require_live(request, now)
    candidates, exclusions = evaluate(db, request, now)
    return {"request_revision": request["revision"], "eligible": len(candidates),
            "leading_score": candidates[0]["score"] if candidates else None,
            "exclusions": exclusions}


def decision_drift(db, data):
    old = read(db, data)
    request = profiles.authorize(profiles.get(db, old["request_id"]), data["audience"])
    now = instant(data["as_of"], "as_of")
    if now < old["as_of"]:
        raise ValueError("Drift checks cannot precede the original decision")
    profiles.require_live(request, now)
    candidates, _ = evaluate(db, request, now)
    versions = {x["item_id"]: x["item_revision"] for x in candidates}
    stale = [item["item_id"] for item in old["candidates"]
             if versions.get(item["item_id"]) != item["item_revision"]]
    return {"decision_id": old["decision_id"], "request_changed": old["request_revision"] != request["revision"],
            "stale_items": stale, "expired": now >= old["valid_until"]}
