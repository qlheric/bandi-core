from v2.bridge import mapping


def test_provisional_run_request_carries_budget() -> None:
    dispatch = {
        "status": "pending",
        "to": "coding-bot",
        "budget": {
            "max_steps": 100,
            "max_tool_calls": 100,
            "max_tokens": 500_000,
            "max_cost_usd": 5_000_000,
            "currency": "USD",
            "price_snapshot_id": "default",
        },
    }
    req = mapping.provisional_run_request(dispatch, dispatch_id="d1")
    assert req["budget"]["max_tokens"] == 500_000
    assert req["budget"]["max_cost_usd"] == 5_000_000
