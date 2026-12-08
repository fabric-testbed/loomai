"""app.failure_explainer: every entry has a cause and an action; fallbacks; routing."""
from __future__ import annotations

import pytest

from app import failure_explainer as F

# One real-shaped sample per rule. Strings follow the formats emitted by the
# FABRIC ControlFramework broker/orchestrator, FABlib and LoomAI (see each
# rule's ``evidence``). Hostnames/ids are made up.
SAMPLES = {
    "cascade_failure": "TicketReviewPolicy: Closing reservation 1f0c-aa due to failure in slice demo",
    "dependency_failure": "redeem predecessor reservation# 77ab is in a terminal state, failing the reservation# 88cd",
    "component_unavailable": "Insufficient resources : Component of type: GPU_A30 not available in graph node: wn-1",
    "insufficient_resources_start_time": "Insufficient resources for specified start time, Failing reservation: 12",
    "insufficient_resources": "Insufficient resources : Insufficient Resources: site-w2 cannot serve the requested sliver - ram",
    "no_network_path": "Insufficient resources : No path available with the requested QoS",
    "image_not_found": "Could not find image my_custom_image",
    "lease_too_long": "Requested lease duration exceeds the maximum allowed duration of 336 hours.",
    "lease_in_past": "New lease time 2020-01-01 00:00:00 +0000 is in the past! ",
    "lease_expired": "The request cannot be redeemed: its term has expired",
    "queue_threshold": "Request has exceeded its threshold on the queue reservation-42",
    "token_expired": "401 Unauthorized: token expired",
    "project_permission": "PDP Authorization check failed - project lacks permission",
    "wait_timeout": "Timeout exceeded (600 sec) waiting for the modify request on slice demo",
    "ssh_key_encrypted": "SSH key is encrypted and no passphrase was provided.",
    "ssh_config_missing": "Bastion User name is not specified",
    "ssh_auth_failed": "SSH authentication failed for node node1 (192.0.2.10): Authentication failed.",
    "ssh_unreachable": "SSH connection to node node1 (192.0.2.10) failed after 3 attempts. Last error: timed out",
    "apt_lock": "E: Could not get lock /var/lib/dpkg/lock-frontend. It is held by process 1234",
    "disk_full": "write error: No space left on device",
    "upload_source_missing": "Source not found",
}


def test_every_rule_has_cause_action_evidence_and_a_sample():
    categories = [r.category for r in F.RULES]
    assert len(categories) == len(set(categories)), "category slugs must be unique"
    for rule in F.RULES:
        assert rule.cause.strip(), rule.category
        assert rule.action.strip(), rule.category
        assert rule.evidence.strip(), rule.category
        assert rule.category in SAMPLES, f"add a sample for {rule.category}"


@pytest.mark.parametrize("category,text", sorted(SAMPLES.items()))
def test_each_sample_matches_its_rule(category, text):
    exp = F.explain(text)
    assert exp["category"] == category
    assert exp["matched"] is True
    assert exp["cause"] and exp["action"]
    assert "{0}" not in exp["cause"] and "{0}" not in exp["action"]
    assert exp["raw"] == text


def test_captured_values_fill_the_sentence():
    assert "GPU_A30" in F.explain(SAMPLES["component_unavailable"])["cause"]
    assert "my_custom_image" in F.explain(SAMPLES["image_not_found"])["cause"]
    assert "336 hours" in F.explain(SAMPLES["lease_too_long"])["cause"]


def test_missing_capture_degrades_gracefully():
    exp = F.explain("image not found")
    assert exp["category"] == "image_not_found"
    assert "{0}" not in exp["cause"] and "  " not in exp["cause"]
    exp = F.explain("No PCI devices available in the delegation")
    assert exp["category"] == "component_unavailable" and "{0}" not in exp["cause"]


@pytest.mark.parametrize("source", F.SOURCES)
def test_fallback_always_has_cause_and_action(source):
    exp = F.explain("something nobody has seen before", source)
    assert exp["category"] == F.FALLBACK_CATEGORY
    assert exp["matched"] is False
    assert exp["cause"] and exp["action"]
    assert exp["source"] == source


def test_fallback_points_to_a_human_for_fabric_side_errors():
    assert "forum" in F.explain("weird orchestrator error", "slice")["action"]


def test_unknown_source_and_empty_text_use_generic_fallback():
    exp = F.explain(None, "not-a-source")
    assert exp["source"] == "generic" and exp["cause"] and exp["action"] and exp["raw"] == ""


def test_include_raw_false_omits_raw():
    assert "raw" not in F.explain("Insufficient resources", include_raw=False)


def test_start_time_is_more_specific_than_generic_insufficient():
    assert F.explain(SAMPLES["insufficient_resources_start_time"])["category"] == "insufficient_resources_start_time"


def test_slice_errors_lead_with_root_cause_not_cascade():
    errors = [
        {"sliver": "net1", "message": SAMPLES["cascade_failure"]},
        {"sliver": "net2", "message": SAMPLES["dependency_failure"]},
        {"sliver": "node1", "message": SAMPLES["insufficient_resources"]},
    ]
    exp = F.explain_slice_errors(errors)
    assert exp["category"] == "insufficient_resources" and exp["sliver"] == "node1"


def test_slice_errors_prefer_unknown_over_cascade_and_handle_empty():
    errors = [{"sliver": "a", "message": SAMPLES["cascade_failure"]}, {"sliver": "b", "message": "odd"}]
    assert F.explain_slice_errors(errors)["sliver"] == "b"
    assert F.explain_slice_errors([]) is None
    assert F.explain_slice_errors([{"message": ""}]) is None


def test_log_tail_uses_the_error_nearest_the_exit():
    log = "\n".join(["### PROGRESS: submitting", "Could not get lock /var/lib/dpkg/lock",
                     "retrying", "Insufficient resources : site full", "exit 1"])
    exp = F.explain_log_tail(log)
    assert exp["category"] == "insufficient_resources"
    assert exp["source"] == "weave_run" and "exit 1" in exp["raw"]
    assert F.explain_log_tail("all good\nexit 1")["category"] == F.FALLBACK_CATEGORY


def test_serializer_attaches_explanations(monkeypatch):
    from app.slice_serializer import slice_to_dict
    from tests.fixtures.fablib_mocks import MockSlice
    s = MockSlice(name="demo")
    s._error_messages = [{"notice": SAMPLES["insufficient_resources"], "sliver": None}]
    out = slice_to_dict(s)
    exp = out["error_messages"][0]["explanation"]
    assert exp["category"] == "insufficient_resources" and "raw" not in exp


def test_failed_weave_run_status_carries_an_explanation(client):
    import json as _json
    import os as _os
    from app import run_manager
    for run_id, status in (("run-failed", "error"), ("run-ok", "done")):
        rdir = run_manager._run_dir(run_id)
        _os.makedirs(rdir, exist_ok=True)
        with open(_os.path.join(rdir, "output.log"), "w") as f:
            f.write("### PROGRESS: submitting\nInsufficient resources : site full\n")
        with open(_os.path.join(rdir, "meta.json"), "w") as f:
            _json.dump({"run_id": run_id, "status": status, "exit_code": 1 if status == "error" else 0}, f)
    out = client.get("/api/templates/runs/run-failed/output").json()
    assert out["explanation"]["category"] == "insufficient_resources"
    assert out["explanation"]["source"] == "weave_run"
    assert client.get("/api/templates/runs/run-failed").json()["explanation"]["action"]
    assert "explanation" not in client.get("/api/templates/runs/run-ok/output").json()
