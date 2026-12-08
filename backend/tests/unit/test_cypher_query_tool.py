"""Unit tests for the template-based CypherQueryTool."""

import re
from unittest.mock import Mock, patch

import pytest

from backend.agents.tools import cypher_query_tool
from backend.agents.tools.cypher_templates import (
    NO_TEMPLATE,
    SCOPED_LABELS,
    TEMPLATES,
    TemplateSelection,
    describe_templates,
)
from backend.agents.prompts.prompt_manager import render_prompt


@pytest.fixture
def tool():
    with patch.object(cypher_query_tool, "get_shared_neo4j_client"), patch.object(
        cypher_query_tool, "GroqClient"
    ):
        t = cypher_query_tool.CypherQueryTool()
    t.neo4j_client = Mock()
    t.neo4j_client.run_read_query.return_value = [{"invoice_number": "INV-1"}]
    t.llm = Mock()
    return t


def _select(tool, template, params=None, reason=None):
    tool.llm.extract_json.return_value = {
        "template": template,
        "params": params or {},
        "reason": reason,
    }


class TestTemplatesAreScoped:
    @pytest.mark.parametrize("name", list(TEMPLATES))
    def test_every_scoped_alias_is_bound_to_user(self, name):
        cypher = TEMPLATES[name].cypher
        aliases = {
            m.group(1)
            for m in re.finditer(r"\((\w+):(\w+)", cypher)
            if m.group(2) in SCOPED_LABELS
        }
        for alias in aliases:
            assert f"{alias}.user_id = $user_id" in cypher, (name, alias)

    @pytest.mark.parametrize("name", list(TEMPLATES))
    def test_no_unlabelled_or_anonymous_scoped_patterns(self, name):
        cypher = TEMPLATES[name].cypher
        for label in SCOPED_LABELS:
            assert f"(:{label}" not in cypher, (name, label)

    @pytest.mark.parametrize("name", list(TEMPLATES))
    def test_templates_are_read_only(self, name):
        upper = TEMPLATES[name].cypher.upper()
        for keyword in ("CREATE", "MERGE", "DELETE", "SET ", "REMOVE", "LOAD CSV", "CALL", "FOREACH"):
            assert keyword not in upper, (name, keyword)

    @pytest.mark.parametrize("name", list(TEMPLATES))
    def test_build_supplies_every_parameter_the_cypher_uses(self, name):
        template = TEMPLATES[name]
        required = {
            k: "x"
            for k, f in template.params.model_fields.items()
            if f.is_required()
        }
        if "group_by" in required:
            required["group_by"] = "contractor"
        params = template.params.model_validate(required)
        cypher, values = template.build(params, "user-a")
        used = set(re.findall(r"\$(\w+)", cypher))
        assert used <= set(values), (name, used - set(values))
        assert "__ORDER__" not in cypher
        assert values["user_id"] == "user-a"

    @pytest.mark.parametrize("name", list(TEMPLATES))
    def test_llm_supplied_user_id_is_ignored(self, name):
        template = TEMPLATES[name]
        raw = {"user_id": "user-b"}
        if name == "invoice_details":
            raw["invoice_number"] = "INV-1"
        if name == "invoice_totals":
            raw["group_by"] = "status"
        params = template.params.model_validate(raw)
        _, values = template.build(params, "user-a")
        assert values["user_id"] == "user-a"


class TestSelectionValidation:
    def test_unknown_template_rejected(self):
        with pytest.raises(ValueError):
            TemplateSelection(template="drop_everything", params={})

    def test_bad_parameter_type_rejected(self):
        with pytest.raises(ValueError):
            TemplateSelection(template="find_invoices", params={"min_amount": "lots"})

    def test_order_by_must_be_whitelisted(self):
        with pytest.raises(ValueError):
            TemplateSelection(
                template="find_invoices",
                params={"order_by": "amount; MATCH (n) DETACH DELETE n"},
            )

    @pytest.mark.parametrize("raw, expected", [(100000, 500), (0, 1), (-5, 1), (25, 25)])
    def test_limit_is_clamped(self, raw, expected):
        params = TEMPLATES["find_invoices"].params.model_validate({"limit": raw})
        assert params.limit == expected

    def test_missing_user_id_is_refused(self, tool):
        with pytest.raises(TypeError):
            tool.run(action="anything")
        with pytest.raises(ValueError):
            tool.run(action="anything", user_id="")

    def test_none_template_allowed(self):
        assert TemplateSelection(template=NO_TEMPLATE).template == NO_TEMPLATE


class TestCypherQueryToolRun:
    def test_runs_selected_template_read_only_for_caller(self, tool):
        _select(tool, "find_invoices", {"min_amount": 50000, "date_from": "2025-01-01"})

        result = tool.run(
            query="invoices over 50k", action="Find invoices > $50k", user_id="user-a"
        )

        assert result["status"] == "success"
        assert result["template"] == "find_invoices"
        assert result["count"] == 1
        assert result["parameters"]["min_amount"] == 50000
        assert result["parameters"]["date_from"] == "2025-01-01"
        assert "user_id" not in result["parameters"]
        call = tool.neo4j_client.run_read_query.call_args
        assert call.kwargs["parameters"]["user_id"] == "user-a"
        assert "ORDER BY amount DESC" in call.args[0]
        tool.neo4j_client.run_query.assert_not_called()

    def test_ascending_sort(self, tool):
        _select(tool, "find_invoices", {"order_by": "date", "descending": False})

        tool.run(action="oldest invoices", user_id="user-a")

        assert "ORDER BY date ASC" in tool.neo4j_client.run_read_query.call_args.args[0]

    def test_no_template_returns_failed_without_querying(self, tool):
        _select(tool, NO_TEMPLATE, reason="asks for another user's data")

        result = tool.run(action="show everyone's invoices", user_id="user-a")

        assert result["status"] == "failed"
        assert result["reason"] == "asks for another user's data"
        tool.neo4j_client.run_read_query.assert_not_called()

    def test_llm_failure_returns_failed(self, tool):
        tool.llm.extract_json.side_effect = ValueError("bad json")

        result = tool.run(action="anything", user_id="user-a")

        assert result["status"] == "failed"
        tool.neo4j_client.run_read_query.assert_not_called()

    def test_database_error_is_not_leaked(self, tool):
        _select(tool, "portfolio_summary")
        tool.neo4j_client.run_read_query.side_effect = RuntimeError("bolt://secret-host")

        result = tool.run(action="overall totals", user_id="user-a")

        assert result["status"] == "failed"
        assert "secret-host" not in str(result)

    def test_previous_results_are_passed_to_prompt(self, tool):
        _select(tool, "invoice_details", {"invoice_number": "INV-9"})

        tool.run(
            action="details for the top invoice",
            context={"previous_results": [{"invoice_number": "INV-9"}]},
            user_id="user-a",
        )

        prompt = tool.llm.extract_json.call_args.args[0]
        assert "INV-9" in prompt


def test_unknown_params_are_dropped_not_rejected(tool):
    _select(tool, "budget_overview", {"order_by": "date", "over_budget_only": True})

    result = tool.run(action="budgets over budget, newest first", user_id="user-a")

    assert result["status"] == "success"
    assert result["parameters"]["over_budget_only"] is True
    assert "order_by" not in result["parameters"]


def test_selection_prompt_lists_literal_choices():
    described = {t["name"]: t for t in describe_templates()}
    group_by = next(p for p in described["invoice_totals"]["params"] if p["name"] == "group_by")
    assert "'contractor'" in group_by["type"] and "'month'" in group_by["type"]
    date_from = next(p for p in described["find_invoices"]["params"] if p["name"] == "date_from")
    assert "YYYY-MM-DD" in date_from["type"]


def test_selection_prompt_lists_every_template():
    prompt = render_prompt(
        "cypher_tool/select_query.j2",
        action="a",
        original_query="q",
        context_info=None,
        templates=describe_templates(),
        no_template=NO_TEMPLATE,
    )
    for name in TEMPLATES:
        assert name in prompt
    assert "min_amount" in prompt
