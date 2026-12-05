import logging

import pytest


@pytest.mark.parametrize("logger, template, args, expected", [
    (
        "uvicorn.access", '%s - "%s %s HTTP/%s" %d',
        ("client", "GET", "/portal/auth/google/callback?private=value", "1.1", 303),
        'client - "GET /portal/auth/google/callback HTTP/1.1" 303',
    ),
    (
        "uvicorn.error", '%s - "WebSocket %s" [accepted]',
        ("client", "/portal/admin/vnc/ws?private=value"),
        'client - "WebSocket /portal/admin/vnc/ws" [accepted]',
    ),
    (
        "uvicorn.error", '%s - "WebSocket %s" 403',
        ("client", "/portal/admin/vnc/ws?private=value"),
        'client - "WebSocket /portal/admin/vnc/ws" 403',
    ),
    (
        "uvicorn.error", '%s - "WebSocket %s" %d',
        ("client", "/portal/admin/vnc/ws?private=value", 426),
        'client - "WebSocket /portal/admin/vnc/ws" 426',
    ),
    ("uvicorn.error", "Diagnostic: %s", ("ready?",), "Diagnostic: ready?"),
])
def test_access_log_omits_queries_but_keeps_request_and_status(env, caplog, logger, template, args, expected):
    with caplog.at_level(logging.INFO, logger=logger):
        logging.getLogger(logger).info(template, *args)

    assert caplog.records[-1].getMessage() == expected
