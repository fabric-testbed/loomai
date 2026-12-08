"""Tests for slice CRUD: create, list, get, delete, clone."""


class TestCreateSlice:
    def test_create_returns_slice_data(self, client):
        resp = client.post("/api/slices?name=test-slice")
        assert resp.status_code == 200
        data = resp.json()
        assert data["name"] == "test-slice"
        assert data["state"] == "Draft"
        assert "id" in data
        assert data["id"].startswith("draft-")
        assert "graph" in data

    def test_create_accepts_json_body_name(self, client):
        """MCP harnesses create drafts by sending name in the JSON body."""
        resp = client.post("/api/slices", json={"name": "body-slice"})
        assert resp.status_code == 200
        data = resp.json()
        assert data["name"] == "body-slice"
        assert data["state"] == "Draft"
        assert data["id"].startswith("draft-")

    def test_create_includes_graph(self, client):
        resp = client.post("/api/slices?name=graphed")
        data = resp.json()
        graph = data["graph"]
        assert "nodes" in graph
        assert "edges" in graph
        # Empty slice has only the slice container node
        assert len(graph["nodes"]) == 1

    def test_create_two_slices(self, client):
        r1 = client.post("/api/slices?name=slice-a")
        r2 = client.post("/api/slices?name=slice-b")
        assert r1.status_code == 200
        assert r2.status_code == 200
        assert r1.json()["id"] != r2.json()["id"]


class TestGetSlice:
    def test_get_draft_by_id(self, client):
        """A newly created draft can be fetched by its ID."""
        create_resp = client.post("/api/slices?name=get-test")
        assert create_resp.status_code == 200
        slice_id = create_resp.json()["id"]
        # The draft is in _draft_slices, so get should work
        resp = client.get(f"/api/slices/{slice_id}")
        assert resp.status_code == 200
        data = resp.json()
        assert data["name"] == "get-test"
        assert "graph" in data

    def test_get_nonexistent(self, client):
        resp = client.get("/api/slices/nonexistent-uuid")
        assert resp.status_code == 404


class TestDeleteSlice:
    def test_delete_draft(self, client):
        create_resp = client.post("/api/slices?name=to-delete")
        slice_id = create_resp.json()["id"]
        resp = client.delete(f"/api/slices/{slice_id}")
        assert resp.status_code == 200
        assert resp.json()["status"] == "deleted"

    def test_delete_then_get_fails(self, client):
        """After deleting a draft, GET returns 404."""
        create_resp = client.post("/api/slices?name=gone")
        slice_id = create_resp.json()["id"]
        client.delete(f"/api/slices/{slice_id}")
        resp = client.get(f"/api/slices/{slice_id}")
        assert resp.status_code == 404


class TestCloneSlice:
    def test_clone_creates_new_draft(self, client):
        create_resp = client.post("/api/slices?name=original")
        assert create_resp.status_code == 200
        slice_id = create_resp.json()["id"]
        # Add a node first
        add_resp = client.post(f"/api/slices/{slice_id}/nodes",
                               json={"name": "node1", "site": "RENC",
                                     "cores": 4, "ram": 16, "disk": 50})
        assert add_resp.status_code == 200
        resp = client.post(f"/api/slices/{slice_id}/clone?new_name=cloned")
        assert resp.status_code == 200
        data = resp.json()
        assert data["name"] == "cloned"
        assert data["state"] == "Draft"


class TestSliceLayout:
    """Saved topology layout: positions the user arranged in the graph."""

    LAYOUT = {
        "version": "slice-layout.v1",
        "generated_by": "test",
        "positions": {
            "node:web": {"x": 120, "y": 240},
            "network:lan": {"x": 300, "y": 240},
        },
    }

    def test_layout_round_trip_by_slice_id(self, client):
        slice_id = client.post("/api/slices?name=layout-test").json()["id"]

        assert client.get(f"/api/slices/{slice_id}/layout").json() == {"layout": None}

        save_resp = client.put(f"/api/slices/{slice_id}/layout", json=self.LAYOUT)
        assert save_resp.status_code == 200
        saved = save_resp.json()["layout"]
        assert saved["slice_name"] == "layout-test"
        assert saved["positions"]["node:web"] == {"x": 120.0, "y": 240.0}

        got = client.get(f"/api/slices/{slice_id}/layout").json()["layout"]
        assert got["positions"]["network:lan"]["x"] == 300.0

        # The slice itself carries the layout, so the graph opens arranged.
        slice_resp = client.get(f"/api/slices/{slice_id}")
        assert slice_resp.status_code == 200
        assert slice_resp.json()["layout"]["positions"]["node:web"]["y"] == 240.0

    def test_saving_a_layout_does_not_mark_the_slice_dirty(self, client):
        from app.routes import slices

        slice_id = client.post("/api/slices?name=layout-clean").json()["id"]
        slices._draft_dirty.discard("layout-clean")

        client.put(f"/api/slices/{slice_id}/layout", json=self.LAYOUT)

        assert "layout-clean" not in slices._draft_dirty

    def test_layout_survives_the_draft_cleanup_done_at_submit(self, client):
        from app.routes import slices

        slice_id = client.post("/api/slices?name=layout-submit").json()["id"]
        client.put(f"/api/slices/{slice_id}/layout", json=self.LAYOUT)

        slices._delete_persistent_draft("layout-submit", keep_layout=True)

        layout = slices._load_slice_layout("layout-submit")
        assert layout is not None
        assert layout["positions"]["node:web"] == {"x": 120.0, "y": 240.0}
        # Only the layout is left: no stale draft topology to be reloaded.
        import os
        assert os.listdir(os.path.dirname(slices._layout_path("layout-submit"))) == ["slice-layout.json"]

    def test_deleting_a_draft_removes_its_layout(self, client):
        from app.routes import slices

        slice_id = client.post("/api/slices?name=layout-gone").json()["id"]
        client.put(f"/api/slices/{slice_id}/layout", json=self.LAYOUT)

        assert client.delete(f"/api/slices/{slice_id}").status_code == 200

        assert slices._load_slice_layout("layout-gone") is None

    def test_delete_layout_endpoint(self, client):
        slice_id = client.post("/api/slices?name=layout-reset").json()["id"]
        client.put(f"/api/slices/{slice_id}/layout", json=self.LAYOUT)

        assert client.delete(f"/api/slices/{slice_id}/layout").json() == {"deleted": True}
        assert client.get(f"/api/slices/{slice_id}/layout").json() == {"layout": None}
        assert client.delete(f"/api/slices/{slice_id}/layout").json() == {"deleted": False}

    def test_unreadable_layout_file_is_ignored(self, client):
        from app.routes import slices

        slice_id = client.post("/api/slices?name=layout-corrupt").json()["id"]
        client.put(f"/api/slices/{slice_id}/layout", json=self.LAYOUT)
        with open(slices._layout_path("layout-corrupt"), "w") as f:
            f.write("{not json")

        resp = client.get(f"/api/slices/{slice_id}")

        assert resp.status_code == 200
        assert "layout" not in resp.json()

    def test_layout_is_not_saved_for_an_unknown_slice(self, client):
        from app.routes import slices

        resp = client.put("/api/slices/never-existed/layout", json=self.LAYOUT)

        assert resp.status_code == 404
        assert slices._load_slice_layout("never-existed") is None

    def test_late_save_after_delete_leaves_nothing_for_a_reused_name(self, client):
        from app.routes import slices

        slice_id = client.post("/api/slices?name=layout-reuse").json()["id"]
        client.put(f"/api/slices/{slice_id}/layout", json=self.LAYOUT)
        client.delete(f"/api/slices/{slice_id}")
        # The browser's debounced save arrives after the delete.
        late = client.put(f"/api/slices/{slice_id}/layout", json=self.LAYOUT)
        assert late.status_code == 404

        new_id = client.post("/api/slices?name=layout-reuse").json()["id"]
        assert "layout" not in client.get(f"/api/slices/{new_id}").json()

    def test_new_slice_does_not_inherit_a_leftover_layout(self, client):
        from app.routes import slices

        # An earlier slice of this name expired outside LoomAI and left a file.
        slices._save_slice_layout("layout-leftover", dict(self.LAYOUT))

        slice_id = client.post("/api/slices?name=layout-leftover").json()["id"]

        assert "layout" not in client.get(f"/api/slices/{slice_id}").json()

    def test_late_save_after_deleting_a_submitted_slice_is_refused(self, client):
        """A deleted submitted slice stays in the registry as Dead."""
        from app.routes import slices
        from app.slice_registry import update_slice_state

        slice_id = client.post("/api/slices?name=layout-dead").json()["id"]
        client.put(f"/api/slices/{slice_id}/layout", json=self.LAYOUT)
        # What delete_slice does for a slice that was on FABRIC.
        slices._pop_draft("layout-dead")
        update_slice_state("layout-dead", "Dead", uuid="11111111-2222-3333-4444-555555555555")
        slices._delete_slice_layout("layout-dead")

        late = client.put("/api/slices/layout-dead/layout", json=self.LAYOUT)

        assert late.status_code == 404
        assert slices._load_slice_layout("layout-dead") is None

