"""Combination-scoped feedback, 90/10 exploration, and install-failure blocking."""
from service.domain import install_plans

from .domain_support import DatabaseCase

GAMES = [
    {"game": "rail-moss", "platforms": ["linux"], "themes": ["craft"], "age": 7, "size_mb": 300},
    {"game": "winter-moon", "platforms": ["linux"], "themes": ["puzzle"], "age": 10, "size_mb": 450},
    {"game": "marsh-cairn", "platforms": ["windows"], "themes": ["puzzle"], "age": 12,
     "size_mb": 150},
]
AT = "2026-12-03T10:00:00Z"
CLAIM_AT = "2026-12-03T10:01:00Z"
REPORT_AT = "2026-12-03T10:02:00Z"
LATE_AT = "2026-12-03T10:02:30Z"
AFTER_REPORT = "2026-12-03T10:03:00Z"


def bundle(item_id, capacity=3):
    return {"item_id": item_id, "market": "summer-sale", "revision": 1, "capacity": capacity,
            "spec": {"games": GAMES, "channels": ["direct"],
                     "available": ["2026-12-03T10:00:00Z", "2026-12-07T10:00:00Z"],
                     "access": "public", "price": 250}}


def profile(request_id, space_mb=600):
    return {"audience": "orbit-player", "market": "summer-sale", "request_id": request_id,
            "revision": 1, "valid_from": "2026-12-03T10:00:00Z",
            "valid_until": "2026-12-04T10:00:00Z", "units": 1,
            "criteria": {"installed": [], "blocked_themes": ["violence"],
                         "interests": {"puzzle": 7, "craft": 3}, "platform": "linux",
                         "channel": "direct", "entitlements": [], "max_age": 13,
                         "space_mb": space_mb, "budget": 300}}


def decision(request_id, decision_id, as_of=AT):
    return {"audience": "orbit-player", "decision_id": decision_id,
            "request_id": request_id, "as_of": as_of}


def seeds(explore, count):
    found = []
    for number in range(1000):
        candidate = f"decision-{number}"
        roll, _ = install_plans.exploration_draw(candidate)
        if (roll < install_plans.EXPLORATION_RATE) == explore:
            found.append(candidate)
            if len(found) == count:
                return found
    raise AssertionError("Not enough matching decision seeds")


class CombinationCase(DatabaseCase):
    def setUp(self):
        super().setUp()
        self.call("publish-bundle", bundle("alpha-pack"))

    def publish_profile(self, request_id, space_mb=600):
        self.call("publish-player-profile", profile(request_id, space_mb))

    def claim(self, request_id, stem, item_id):
        self.call("personalize-shelf", decision(request_id, f"{stem}-shelf"))
        self.call("hold-license", {"audience": "orbit-player", "decision_id": f"{stem}-shelf",
                                   "item_id": item_id, "commitment_id": f"{stem}-hold",
                                   "as_of": AT})
        return self.call("claim-license", {"audience": "orbit-player",
                                           "commitment_id": f"{stem}-hold", "as_of": CLAIM_AT})

    def report(self, event_id, commitment_id, code, impact=5):
        return self.call("report-play", {"audience": "orbit-player", "event_id": event_id,
                                         "commitment_id": commitment_id, "observed_at": REPORT_AT,
                                         "code": code, "impact": impact})

    def receipt(self, commitment_id):
        return self.call("license-receipt", {"audience": "orbit-player",
                                             "commitment_id": commitment_id})


class CombinationScoreTests(CombinationCase):
    def test_receipt_score_is_recorded_on_the_claimed_combination(self):
        self.publish_profile("request-wide", 600)
        self.publish_profile("request-tight", 300)
        self.claim("request-wide", "wide-one", "alpha-pack")
        report = self.report("kept-one", "wide-one-hold", "played_and_kept")
        self.assertEqual(report["install"], ["winter-moon"])
        wide = self.call("personalize-shelf", decision("request-wide", "wide-two", AFTER_REPORT))
        tight = self.call("personalize-shelf", decision("request-tight", "tight-one", AFTER_REPORT))
        self.assertEqual(wide["candidates"][0]["details"]["install"], ["winter-moon"])
        self.assertGreater(wide["candidates"][0]["components"]["operating_history"], 0)
        self.assertEqual(tight["candidates"][0]["details"]["install"], ["rail-moss"])
        self.assertEqual(tight["candidates"][0]["components"]["operating_history"], 0)
        performance = self.call("bundle-performance", {"item_id": "alpha-pack", "item_revision": 1,
                                                       "as_of": REPORT_AT})
        combo, = performance["combinations"]
        self.assertEqual(combo["install"], ["winter-moon"])
        self.assertEqual(combo["samples"], 1)
        self.assertFalse(combo["blocked"])


class ExplorationTests(CombinationCase):
    def setUp(self):
        super().setUp()
        self.call("publish-bundle", bundle("beta-pack"))
        self.publish_profile("request-main")

    def test_exploit_lists_lead_with_the_highest_combined_score(self):
        shelf = self.call("personalize-shelf", decision("request-main", seeds(False, 1)[0]))
        self.assertEqual(shelf["item_ids"], ["alpha-pack", "beta-pack"])
        self.assertNotIn("explored", shelf["candidates"][0])

    def test_explore_promotes_an_unclaimed_combination_and_retry_keeps_it(self):
        picked = seeds(True, 1)[0]
        first = self.call("personalize-shelf", decision("request-main", picked))
        self.assertTrue(first["candidates"][0]["explored"])
        self.assertEqual(set(first["item_ids"]), {"alpha-pack", "beta-pack"})
        retry = self.call("personalize-shelf", decision("request-main", picked))
        self.assertEqual(first, retry)
        direct, _ = self.app.dispatch("personalize-shelf", decision("request-main", picked),
                                      "key-explore")
        replayed, flag = self.app.dispatch("personalize-shelf", decision("request-main", picked),
                                           "key-explore")
        self.assertEqual(direct, first)
        self.assertEqual(replayed, first)
        self.assertTrue(flag)

    def test_exploration_falls_back_to_best_when_every_combination_was_claimed(self):
        self.publish_profile("request-a")
        self.publish_profile("request-b")
        self.claim("request-a", "a-one", "alpha-pack")
        self.claim("request-b", "b-one", "beta-pack")
        shelf = self.call("personalize-shelf", decision("request-main", seeds(True, 1)[0]))
        self.assertEqual(shelf["item_ids"], ["alpha-pack", "beta-pack"])
        self.assertNotIn("explored", shelf["candidates"][0])


class OrdinaryFeedbackTests(CombinationCase):
    def test_reranking_still_honors_saved_lists_and_holds(self):
        self.call("publish-bundle", bundle("beta-pack"))
        self.publish_profile("request-main")
        self.publish_profile("request-boost")
        exploit, another = seeds(False, 2)
        original = self.call("personalize-shelf", decision("request-main", exploit))
        self.assertEqual(original["item_ids"], ["alpha-pack", "beta-pack"])
        self.claim("request-boost", "boost-one", "beta-pack")
        self.report("boost-kept", "boost-one-hold", "played_and_kept")
        ranked = self.call("personalize-shelf", decision("request-main", another, AFTER_REPORT))
        self.assertEqual(ranked["item_ids"][0], "beta-pack")
        held = self.call("hold-license", {"audience": "orbit-player", "decision_id": exploit,
                                          "item_id": "alpha-pack", "commitment_id": "old-hold",
                                          "as_of": CLAIM_AT})
        self.assertEqual(held["state"], "held")
        self.assertEqual(held["decision_details"]["install"], ["winter-moon"])


class InstallFailureTests(CombinationCase):
    def setUp(self):
        super().setUp()
        for name in ("request-held", "request-kept", "request-failed", "request-wide2"):
            self.publish_profile(name, 600)
        self.publish_profile("request-tight", 300)
        self.call("personalize-shelf", decision("request-held", "held-shelf"))
        self.call("hold-license", {"audience": "orbit-player", "decision_id": "held-shelf",
                                   "item_id": "alpha-pack", "commitment_id": "held-hold",
                                   "as_of": AT})
        self.claim("request-kept", "kept-one", "alpha-pack")
        self.claim("request-failed", "failed-one", "alpha-pack")
        self.report("failed-install", "failed-one-hold", "installation_failed", impact=4)

    def test_unclaimed_holds_are_released_but_committed_claims_are_kept(self):
        self.assertEqual(self.receipt("held-hold")["state"], "released")
        self.assertEqual(self.receipt("kept-one-hold")["state"], "committed")
        self.assertEqual(self.receipt("failed-one-hold")["state"], "committed")

    def test_failed_combination_stops_being_recommended(self):
        shelf = self.call("personalize-shelf",
                          decision("request-wide2", "wide2-shelf", AFTER_REPORT))
        self.assertEqual(shelf["item_ids"], [])
        self.assertEqual(shelf["exclusions"], {"installation_failed": 1})

    def test_failed_combination_stops_being_claimed(self):
        self.rejected("hold-license", {"audience": "orbit-player", "decision_id": "held-shelf",
                                       "item_id": "alpha-pack", "commitment_id": "late-hold",
                                       "as_of": LATE_AT}, "combination_blocked", 409)
        self.rejected("claim-license", {"audience": "orbit-player", "commitment_id": "held-hold",
                                        "as_of": LATE_AT}, "invalid_transition", 409)

    def test_released_quota_and_combination_scope_are_visible(self):
        tight = self.call("personalize-shelf", decision("request-tight", "tight-shelf",
                                                        AFTER_REPORT))
        candidate, = tight["candidates"]
        self.assertEqual(candidate["details"]["install"], ["rail-moss"])
        self.assertEqual(candidate["remaining"], 1)
        performance = self.call("bundle-performance", {"item_id": "alpha-pack", "item_revision": 1,
                                                       "as_of": REPORT_AT})
        combo, = performance["combinations"]
        self.assertEqual(combo["install"], ["winter-moon"])
        self.assertTrue(combo["blocked"])
        self.assertLess(combo["adjustment"], 0)

    def test_failure_report_retry_applies_once(self):
        repeated = self.report("failed-install", "failed-one-hold", "installation_failed", impact=4)
        self.assertFalse(repeated["changed"])
        self.assertEqual(self.receipt("held-hold")["state"], "released")
