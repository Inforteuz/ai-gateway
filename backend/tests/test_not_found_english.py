"""A wrong URL outside the panel is answered in English and names what was asked for
(owner, 2026-11-29: an API client saw the Uzbek "Manzil topilmadi.")."""


def test_unknown_api_path_is_english_and_names_the_url(env):
    for path in ("/v1/chat/complete", "/chat/completions", "/v1"):
        r = env.client.post(path, json={})
        err = r.json()["error"]
        assert r.status_code in (404, 405)
        if r.status_code == 404:
            assert err["code"] == "not_found"
            assert err["message"].startswith(f"Unknown URL: POST {path}.")


def test_the_panel_keeps_its_own_wording(env):
    r = env.client.get("/portal/no-such-thing")
    assert r.status_code == 404 and r.json()["error"]["message"] == "Manzil topilmadi."
