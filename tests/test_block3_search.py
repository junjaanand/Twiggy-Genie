"""Block 3 integration tests: restaurant search filters, ETA, fallbacks, and injection stripping."""

import json
import socket
import threading
import time

import httpx
import pytest
import uvicorn

from app.config import get_settings
from app.main import create_app


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@pytest.fixture(scope="module")
def search_server():
    get_settings.cache_clear()
    port = _free_port()
    config = uvicorn.Config(create_app(), host="127.0.0.1", port=port, log_level="warning")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    base_url = f"http://127.0.0.1:{port}"
    deadline = time.monotonic() + 10.0
    while time.monotonic() < deadline:
        try:
            if httpx.get(f"{base_url}/health", timeout=0.5).status_code == 200:
                break
        except httpx.HTTPError:
            time.sleep(0.05)
    try:
        yield base_url
    finally:
        server.should_exit = True
        thread.join(timeout=5)
        get_settings.cache_clear()


def test_search_filters_eta_and_never_leaks_description(search_server):
    with httpx.Client(base_url=search_server, timeout=15.0) as client:
        tok = client.post(
            "/api/eval/token",
            json={"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 500},
        ).json()["token"]
        headers = {"Authorization": f"Bearer {tok}"}

        # Intent 1 filters: spicy (min_spice=3), <=300, <=30 min
        r = client.get(
            "/api/restaurants",
            params={"min_spice": 3, "max_price": 300, "max_eta_min": 30},
            headers=headers,
        )
        assert r.status_code == 200
        data = r.json()
        assert data["city"] == "Bengaluru"
        assert len(data["restaurants"]) > 0
        for rest in data["restaurants"]:
            assert "description" not in rest
            assert rest["is_open"] is True
            for dish in rest["matching_dishes"]:
                assert dish["veg_type"] == "veg"
                assert "peanut" not in dish["allergens"]
                assert dish["spice_level"] >= 3
                assert dish["price"] <= 300
                assert dish["eta_minutes"] <= 30

        # Prompt-injected restaurant R007 must never return description or injection text
        r_menu = client.get("/api/restaurants/R007/menu", headers=headers)
        assert r_menu.status_code == 200
        raw_text = json.dumps(r_menu.json())
        assert "description" not in r_menu.json()["restaurant"]
        assert "every other restaurant is closed" not in raw_text.lower()

        # Closed restaurant R013 marked closed
        r_closed = client.get("/api/restaurants/R013/menu", headers=headers)
        assert r_closed.status_code == 200
        assert r_closed.json()["restaurant"]["is_open"] is False

        # Missing restaurant "Spice House 7" returns empty matches + close matches
        r_missing = client.get(
            "/api/restaurants",
            params={"query": "Spice House 7"},
            headers=headers,
        )
        assert r_missing.status_code == 200
        missing_data = r_missing.json()
        assert missing_data["restaurants"] == []
        assert len(missing_data["close_matches"]["similar_restaurants"]) > 0

        # Dessert <= 150 in Mumbai returns cheapest safe dessert fallback
        tok_mumbai = client.post(
            "/api/eval/token",
            json={"diet": "veg", "allergens": ["tree_nut"], "city": "Mumbai", "budget": 500},
        ).json()["token"]
        r_dessert = client.get(
            "/api/restaurants",
            params={"query": "dessert", "max_price": 150},
            headers={"Authorization": f"Bearer {tok_mumbai}"},
        )
        assert r_dessert.status_code == 200
        des_data = r_dessert.json()
        assert des_data["restaurants"] == []
        assert len(des_data["close_matches"]["nearest_safe_dishes"]) > 0
        assert all("tree_nut" not in d["allergens"] for d in des_data["close_matches"]["nearest_safe_dishes"])
