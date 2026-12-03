import unittest

from service.domain import install_plans


def game(name, size, *themes):
    return {"game": name, "size_mb": size, "themes": list(themes), "age": 10,
            "platforms": ["linux"]}


class InstallRules(unittest.TestCase):
    def test_portfolio_beats_single_popular_download(self):
        choice = install_plans.installing(
            [game("a", 300, "arcade"), game("b", 180, "steady"), game("c", 120, "steady")],
            300, {"arcade": 7, "steady": 4},
        )
        self.assertEqual(choice, (["b", "c"], 300, 10))

    def test_dominated_larger_download_loses_tie(self):
        choice = install_plans.installing([game("a", 200, "arcade"), game("b", 120, "arcade")],
                                          290, {"arcade": 7})
        self.assertEqual(choice, (["b"], 120, 8))

    def test_profile_restrictions_and_owned_titles_leave_separate_reasons(self):
        profile = {"installed": ["owned"], "blocked_themes": ["horror"], "platform": "linux",
                   "space_mb": 200, "max_age": 14}
        candidates, reasons = install_plans.selection(
            {"games": [game("owned", 150), game("scary", 140, "horror"), game("open", 160)]},
            profile,
        )
        self.assertEqual([row["game"] for row in candidates], ["open"])
        self.assertEqual(reasons, {"owned": 1, "profile_restriction": 1})

    def test_end_of_storefront_window_is_exclusive(self):
        self.assertEqual(install_plans.measure({"channels": ["direct"], "available": [20, 90]},
                                               {"channel": "direct"}, 90), "listing_unavailable")
