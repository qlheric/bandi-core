from v2.bridge import mapping


def test_retry_event_gets_new_idempotency_key() -> None:
    dispatch = {
        "status": "pending",
        "to": "coding-bot",
        "dedup_key": "feishu:event-1",
    }
    first = mapping.provisional_run_request(dispatch, dispatch_id="event-1")
    retry_dispatch = dict(dispatch, dedup_key="feishu:event-1:retry1")
    retry = mapping.provisional_run_request(retry_dispatch, dispatch_id="event-1:retry1")
    assert first["idempotency_key"] != retry["idempotency_key"]
