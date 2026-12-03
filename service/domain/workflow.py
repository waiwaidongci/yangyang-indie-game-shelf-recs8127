"""Register the operator and customer entry points."""
from . import bundle_catalog as supply
from . import player_profiles as profiles
from . import install_plans as selection
from . import license_claims as commitments
from . import play_feedback as feedback


def configure(db):
    for component in (supply, profiles, selection, commitments, feedback):
        component.configure(db)


ACTIONS = {
    "publish-bundle": supply.publish,
    "set-bundle-status": supply.supersede,
    "bundle-history": supply.history,
    "inspect-supply": supply.read,
    "supply-coverage": supply.operating_summary,
    "publish-player-profile": profiles.publish,
    "player-profile": profiles.read,
    "open-requests": profiles.account_queue,
    "request-changes": profiles.changes,
    "personalize-shelf": selection.issue,
    "player-shelf": selection.read,
    "decision-drift": selection.decision_drift,
    "eligibility-summary": selection.diagnose,
    "hold-license": commitments.hold,
    "claim-license": commitments.commit,
    "release-license": commitments.release,
    "license-receipt": commitments.read,
    "expire-holds": commitments.expire,
    "commitment-board": commitments.operation_board,
    "report-play": feedback.record,
    "play-report": feedback.read,
    "bundle-performance": feedback.summary,
    "outcome-timeline": feedback.history,
    "reconcile-outcomes": feedback.reconcile,
    "check-download-fit": selection.playable_breakdown,
}

REPLAY_ACTIONS = {
    "publish-bundle", "publish-player-profile", "personalize-shelf", "report-play",
}
