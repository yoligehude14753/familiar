"""Participant CORS stays scoped to its own authenticated HTTP API."""
from pam.entry.gateway_edge import cors_rule


def test_participant_cors_is_narrow_and_bearer_only():
    rule = cors_rule("/v1/participant/session")
    assert rule is not None
    assert rule.paths == ("/v1/participant/",)
    assert rule.methods == "GET, POST, OPTIONS"
    assert rule.headers == "Authorization, Content-Type"
    assert rule.origins == "admitted"


def test_participant_cors_does_not_match_neighboring_api_paths():
    for path in (
        "/v1/participant",
        "/v1/participants/redeem",
        "/v1/participantish/session",
        "/v1/chat/history",
    ):
        assert cors_rule(path) is None, path
