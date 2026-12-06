from app.vidlink_client import _encrypt_media_id


def test_vidlink_token_matches_captured_browser_request():
    # Captured from the user's successful request for TMDB TV id 73586.
    # A fixed timestamp makes the encryption implementation deterministic.
    assert _encrypt_media_id("73586", timestamp=1796591542) == (
        "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
        "AIabkTu7T_BjZ0v8e8qu6_ceADcZ7QFYZ2a9fRxA"
    )
