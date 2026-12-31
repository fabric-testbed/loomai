"""Tests for app.chat_intent — intent detection and template matching."""

import pytest

from app.chat_intent import detect_intent, is_destructive
from app.chat_templates import match_template


class TestDetectIntent:
    """Test intent pattern matching."""

    def test_list_slices(self):
        tool, args, conf = detect_intent("list my slices")
        assert tool == "list_slices"
        assert conf == "high"

    def test_show_slices(self):
        tool, args, conf = detect_intent("show slices")
        assert tool == "list_slices"
        assert conf == "high"

    def test_what_slices(self):
        tool, args, conf = detect_intent("what slices do I have")
        assert tool == "list_slices"
        assert conf == "high"

    def test_show_specific_slice(self):
        tool, args, conf = detect_intent("show slice my-exp")
        assert tool == "get_slice"
        assert args["slice_name"] == "my-exp"
        assert conf == "high"

    def test_slice_status(self):
        tool, args, conf = detect_intent("what's the state of test-slice")
        assert tool == "get_slice"
        assert args["slice_name"] == "test-slice"

    def test_available_sites(self):
        tool, args, conf = detect_intent("what sites are available")
        assert tool == "query_sites"
        assert conf == "high"

    def test_find_gpu_sites(self):
        tool, args, conf = detect_intent("find sites with GPU")
        assert tool == "query_sites"

    def test_list_sites(self):
        tool, args, conf = detect_intent("list all sites")
        assert tool == "query_sites"

    def test_show_resources(self):
        tool, args, conf = detect_intent("show me available resources")
        assert tool == "query_sites"

    def test_site_hosts(self):
        tool, args, conf = detect_intent("show hosts at RENC")
        assert tool == "get_site_hosts"
        assert args["site_name"] == "RENC"

    def test_create_slice(self):
        tool, args, conf = detect_intent("create slice my-new-exp")
        assert tool == "create_slice"
        assert args["name"] == "my-new-exp"
        assert conf == "medium"

    def test_delete_slice(self):
        tool, args, conf = detect_intent("delete slice my-exp")
        assert tool == "delete_slice"
        assert args["slice_name"] == "my-exp"
        assert conf == "medium"

    def test_renew_slice(self):
        tool, args, conf = detect_intent("renew slice my-exp")
        assert tool == "renew_slice"
        assert args["slice_name"] == "my-exp"
        assert args["days"] == 7

    def test_renew_slice_hours(self):
        tool, args, conf = detect_intent("renew slice my-exp for 6-hour")
        assert tool == "renew_slice"
        assert args["slice_name"] == "my-exp"
        assert args["hours"] == 6

    def test_renew_slice_word_hours(self):
        tool, args, conf = detect_intent("extend slice my-exp by six hours")
        assert tool == "renew_slice"
        assert args["slice_name"] == "my-exp"
        assert args["hours"] == 6

    def test_submit_slice(self):
        tool, args, conf = detect_intent("submit my-exp")
        assert tool == "submit_slice"
        assert args["slice_name"] == "my-exp"

    def test_list_templates(self):
        tool, args, conf = detect_intent("list weaves")
        assert tool == "list_templates"

    def test_list_artifacts(self):
        tool, args, conf = detect_intent("browse marketplace")
        assert tool == "list_artifacts"

    def test_list_recipes(self):
        tool, args, conf = detect_intent("list recipes")
        assert tool == "list_recipes"

    def test_greeting_low_confidence(self):
        tool, args, conf = detect_intent("hello")
        assert conf == "low"

    def test_help_low_confidence(self):
        tool, args, conf = detect_intent("help")
        assert conf == "low"

    def test_ambiguous_low_confidence(self):
        tool, args, conf = detect_intent("I need help with my experiment")
        assert conf == "low"

    def test_empty_message(self):
        tool, args, conf = detect_intent("")
        assert conf == "low"
        assert tool == ""

    def test_validate_slice(self):
        tool, args, conf = detect_intent("validate my-slice")
        assert tool == "validate_slice"
        assert args["slice_name"] == "my-slice"


class TestIsDestructive:
    def test_delete_is_destructive(self):
        assert is_destructive("delete_slice")

    def test_submit_is_destructive(self):
        assert is_destructive("submit_slice")

    def test_list_is_not_destructive(self):
        assert not is_destructive("list_slices")

    def test_query_is_not_destructive(self):
        assert not is_destructive("query_sites")


class TestMatchTemplate:
    def test_create_2_node_slice(self):
        result = match_template("create a 2-node slice at RENC called my-test")
        assert result is not None
        assert result["name"] == "create_multi_node_slice"
        assert len(result["steps"]) >= 3  # create + 2 nodes + network

    def test_create_3_node_cluster(self):
        result = match_template("create a 3 node cluster")
        assert result is not None
        assert len([s for s in result["steps"] if s[0] == "add_node"]) == 3

    def test_run_hello_fabric_not_hardcoded(self):
        # There is no auto-seeded Hello_FABRIC weave in a fresh my_artifacts/,
        # so "run hello fabric" must NOT match a hardcoded load_template shortcut
        # (which would 404). It falls through to normal assistant handling.
        result = match_template("run hello fabric")
        assert result is None

    def test_delete_dead_slices(self):
        result = match_template("delete all dead slices")
        assert result is not None
        assert result["confirm"] is True

    def test_no_match(self):
        result = match_template("tell me about FABRIC")
        assert result is None


class TestInfrastructureMetricsIntent:
    """Metrics questions prefetch the topic catalog, never a guessed query."""

    def test_cpu_load_at_a_site(self):
        tool, args, conf = detect_intent("what is the cpu load at ncsa")
        assert tool == "list_metric_topics"
        assert args == {}
        assert conf == "high"

    def test_how_busy_is_a_site(self):
        tool, _, conf = detect_intent("how busy is cern")
        assert (tool, conf) == ("list_metric_topics", "high")

    def test_link_traffic(self):
        tool, _, _ = detect_intent("show me link traffic between ncsa and cern")
        assert tool == "list_metric_topics"

    def test_infrastructure_metrics_phrase(self):
        tool, _, _ = detect_intent("show node metrics for amst")
        assert tool == "list_metric_topics"

    def test_site_listing_still_routes_to_query_sites(self):
        """The metrics patterns must not steal existing site intents."""
        assert detect_intent("list all fabric sites")[0] == "query_sites"
        assert detect_intent("find sites with GPU")[0] == "query_sites"

    def test_slice_intents_are_untouched(self):
        assert detect_intent("my slices")[0] == "list_slices"


class TestPronounIsNotAName:
    """2026-12-22 on beelink: "... then submit it." became submit_slice(slice_name="it")."""

    @pytest.mark.parametrize("message", [
        "Create a slice named gate-test-3 with one small VM at any available site, then submit it.",
        "submit it",
        "delete this",
        "deploy them please",
        "refresh that",
    ])
    def test_a_pronoun_is_not_taken_as_a_slice_name(self, message):
        tool, args, _ = detect_intent(message)
        assert args.get("slice_name", "").lower() not in {"it", "this", "them", "that", "please"}
        assert tool not in {"submit_slice", "delete_slice", "refresh_slice"} or args.get("slice_name")

    def test_a_real_name_still_matches(self):
        assert detect_intent("submit gate-test-3") == ("submit_slice", {"slice_name": "gate-test-3"}, "medium")
        assert detect_intent("delete slice exp1")[1] == {"slice_name": "exp1"}
