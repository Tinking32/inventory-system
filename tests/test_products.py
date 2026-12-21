def test_list_products_empty(auth_client):
    r = auth_client.get("/api/products/")
    assert r.status_code == 200
    assert r.json()["total"] == 0


def test_create_product(auth_client):
    r = auth_client.post(
        "/api/products/", json={"name": "Test Widget", "quantity": 10, "price": 9.99}
    )
    assert r.status_code == 201
    data = r.json()
    assert data["name"] == "Test Widget"
    assert data["quantity"] == 10
    assert data["is_low_stock"] is True


def test_get_product_404(auth_client):
    r = auth_client.get("/api/products/999")
    assert r.status_code == 404


def test_create_and_get(auth_client):
    # Create
    r = auth_client.post(
        "/api/products/",
        json={"name": "Gadget", "quantity": 100, "price": 49.99, "low_stock_threshold": 20},
    )
    assert r.status_code == 201
    pid = r.json()["id"]

    # Get
    r = auth_client.get(f"/api/products/{pid}")
    assert r.status_code == 200
    assert r.json()["name"] == "Gadget"
    assert r.json()["is_low_stock"] is False


def test_update_product(auth_client):
    # Create
    r = auth_client.post("/api/products/", json={"name": "Old Name", "quantity": 5, "price": 1.00})
    pid = r.json()["id"]

    # Update
    r = auth_client.put(f"/api/products/{pid}", json={"name": "New Name", "price": 2.50})
    assert r.status_code == 200
    assert r.json()["name"] == "New Name"
    assert r.json()["price"] == 2.50
    assert r.json()["quantity"] == 5  # unchanged


def test_delete_product(auth_client):
    r = auth_client.post("/api/products/", json={"name": "Temp", "quantity": 0, "price": 0.50})
    pid = r.json()["id"]

    r = auth_client.delete(f"/api/products/{pid}")
    assert r.status_code == 204

    r = auth_client.get(f"/api/products/{pid}")
    assert r.status_code == 404


def test_list_pagination(auth_client):
    for i in range(5):
        auth_client.post("/api/products/", json={"name": f"Item {i}", "quantity": i, "price": 1.00})
    r = auth_client.get("/api/products/?page=1&page_size=3")
    assert r.json()["page"] == 1
    assert len(r.json()["items"]) == 3

    r = auth_client.get("/api/products/?page=2&page_size=3")
    assert len(r.json()["items"]) >= 2


def test_search(auth_client):
    auth_client.post(
        "/api/products/", json={"name": "Unique Gadget XYZ", "quantity": 1, "price": 1.00}
    )
    r = auth_client.get("/api/products/?q=Unique")
    assert r.json()["total"] == 1
    r = auth_client.get("/api/products/?q=ZZZZZZZ")
    assert r.json()["total"] == 0


def test_low_stock_filter(auth_client):
    auth_client.post(
        "/api/products/",
        json={"name": "Rare Item", "quantity": 2, "price": 99.00, "low_stock_threshold": 10},
    )
    auth_client.post(
        "/api/products/",
        json={"name": "Plenty Item", "quantity": 500, "price": 1.00, "low_stock_threshold": 10},
    )
    r = auth_client.get("/api/products/?low_stock_only=true")
    items = r.json()["items"]
    for item in items:
        assert item["is_low_stock"] is True
