"""Testes da Fatia Vertical 3: Estoque Doméstico e Memória Factual."""

from __future__ import annotations

from fastapi.testclient import TestClient


def test_inventory_rest_locations_and_quantity(client: TestClient) -> None:
    r_bad = client.post(
        "/api/inventory",
        json={"name": "Suco", "location": "garagem", "quantity": 1, "unit": "litro"},
    )
    assert r_bad.status_code == 400

    r_add = client.post(
        "/api/inventory",
        json={"name": "Arroz", "location": "armário", "quantity": 2, "unit": "pacotes"},
    )
    assert r_add.status_code == 201
    item = r_add.json()["item"]
    assert item["location"] == "armario"
    assert item["quantity"] == 2

    r_patch = client.patch(f"/api/inventory/{item['id']}", json={"quantity": 3})
    assert r_patch.status_code == 200
    assert r_patch.json()["item"]["quantity"] == 3

    r_list = client.get("/api/inventory?location=armario")
    assert len(r_list.json()["items"]) == 1

    r_del = client.delete(f"/api/inventory/{item['id']}")
    assert r_del.status_code == 200


def test_memory_rest_crud_and_search(client: TestClient) -> None:
    r_add = client.post(
        "/api/memory",
        json={"topic": "Saída praia X", "fact": "A saída para a praia X é a saída 12."},
    )
    assert r_add.status_code == 201
    mem_id = r_add.json()["memory"]["id"]

    r_search = client.get("/api/memory?q=Qual era a saída que eu te falei?")
    assert r_search.status_code == 200
    assert len(r_search.json()["memories"]) == 1
    assert "12" in r_search.json()["memories"][0]["fact"]

    r_patch = client.patch(
        f"/api/memory/{mem_id}",
        json={"fact": "A saída para a praia X é a saída 12 (km 40)."},
    )
    assert r_patch.status_code == 200
    assert "km 40" in r_patch.json()["memory"]["fact"]

    r_del = client.delete(f"/api/memory/{mem_id}")
    assert r_del.status_code == 200
    assert client.get("/api/memory").json()["memories"] == []


def test_inventory_and_memory_via_chat(client: TestClient) -> None:
    r1 = client.post(
        "/api/chat",
        json={"message": "Registra que tenho dois pacotes de arroz no armário."},
    )
    assert r1.status_code == 200
    assert r1.json()["actions"][0]["tool"] == "upsert_inventory_item"

    r2 = client.post("/api/chat", json={"message": "Tenho arroz no armário?"})
    assert r2.status_code == 200
    assert "2" in r2.json()["reply"]
    assert "arroz" in r2.json()["reply"].lower()

    r3 = client.post(
        "/api/chat",
        json={"message": "Guarda que a saída para a praia X é a saída 12."},
    )
    assert r3.status_code == 200
    assert r3.json()["actions"][0]["tool"] == "save_memory"

    r4 = client.post("/api/chat", json={"message": "Qual era a saída que eu te falei?"})
    assert r4.status_code == 200
    assert "12" in r4.json()["reply"]
