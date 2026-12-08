"""
CypherQueryTool - Query the current user's data in the Neo4j graph.

Core domain tool for questions about invoices, contracts, budgets, projects and
contractors. The LLM (Groq) maps the natural-language action to one of
the fixed, user-scoped templates in cypher_templates.py and fills in typed
parameters. It never writes Cypher, so a prompt cannot reach other users' data
or change the graph. Queries run in a read-only session.
"""

from backend.core.logging import get_logger
from backend.core.outages import OUTAGE_ERRORS
from typing import Dict, Any, Optional
from datetime import date, datetime
from neo4j.time import Date, DateTime, Time

from backend.graph.client import get_shared_neo4j_client
from backend.services.llm_client import GroqClient
from backend.agents.prompts.prompt_manager import render_prompt
from backend.agents.tools.cypher_templates import (
    NO_TEMPLATE,
    TEMPLATES,
    TemplateSelection,
    describe_templates,
)

logger = get_logger(__name__)


class CypherQueryTool:
    """
    Tool for querying the user's graph data through predefined templates.

    Capabilities:
    - Pick a query template and parameters from a natural-language action
    - Run it read-only, scoped to the calling user
    - Return JSON-serializable rows
    """

    def __init__(self):
        """Initialize with Neo4j client and the Groq LLM that picks templates."""
        self.neo4j_client = get_shared_neo4j_client()
        self.llm = GroqClient()

    def run(
        self,
        query: str = "",
        action: str = "",
        context: Optional[Dict[str, Any]] = None,
        *,
        user_id: str,
    ) -> Dict[str, Any]:
        """
        Select a query template for the action and run it for user_id.

        Args:
            query: User's original query
            action: Specific action (e.g., "Find invoices over $50k")
            context: Previous results for ReAct mode
            user_id: Authenticated user; every template is bound to it

        Returns:
            {
                "template": "<template name>",
                "parameters": {...},
                "cypher_query": "<template Cypher>",
                "results": [...],
                "count": 5,
                "status": "success" | "failed"
            }
        """
        if not user_id:
            raise ValueError("CypherQueryTool.run requires a user_id")

        logger.debug("cypher_tool_executing", action=action[:100])

        try:
            selection = self._select_template(action, query, context)
        except OUTAGE_ERRORS:
            raise
        except Exception as e:
            logger.error("cypher_template_selection_failed", error=str(e))
            return {
                "error": "Could not map the request to a supported query",
                "action": action,
                "status": "failed",
            }

        if selection.template == NO_TEMPLATE:
            return {
                "error": (
                    "No supported query answers this request. "
                    f"Supported queries: {', '.join(TEMPLATES)}"
                ),
                "reason": selection.reason,
                "action": action,
                "status": "failed",
            }

        template = TEMPLATES[selection.template]
        params = template.params.model_validate(selection.params)
        ignored = sorted(set(selection.params) - set(template.params.model_fields))
        if ignored:
            logger.warning(
                "cypher_template_params_ignored", template=template.name, ignored=ignored
            )
        cypher_query, parameters = template.build(params, user_id)
        shown_parameters = {k: v for k, v in parameters.items() if k != "user_id"}

        logger.debug(
            "cypher_template_selected",
            template=template.name,
            parameters=shown_parameters,
        )

        try:
            results = self.neo4j_client.run_read_query(cypher_query, parameters=parameters)
            serialized_results = self._serialize_neo4j_types(results)

            logger.debug("cypher_executed", result_count=len(serialized_results))

            return {
                "template": template.name,
                "parameters": shown_parameters,
                "cypher_query": cypher_query,
                "results": serialized_results,
                "count": len(serialized_results),
                "status": "success",
            }

        except OUTAGE_ERRORS:
            raise
        except Exception as e:
            logger.error(
                "cypher_execution_failed", error=str(e), template=template.name
            )
            return {
                "error": "The database query failed",
                "template": template.name,
                "parameters": shown_parameters,
                "action": action,
                "status": "failed",
            }

    def _select_template(
        self,
        action: str,
        original_query: str,
        context: Optional[Dict[str, Any]] = None,
    ) -> TemplateSelection:
        """Ask the LLM which template and parameters answer the action."""
        context_info = None
        if context and context.get("previous_results"):
            context_info = f"\nPrevious Results: {context['previous_results']}"

        prompt = render_prompt(
            "cypher_tool/select_query.j2",
            action=action,
            original_query=original_query,
            context_info=context_info,
            templates=describe_templates(),
            no_template=NO_TEMPLATE,
        )

        response = self.llm.extract_json(
            prompt,
            temperature=0.0,
            schema=TemplateSelection,
        )
        return TemplateSelection.model_validate(response)

    def _serialize_neo4j_types(self, data: Any) -> Any:
        """
        Recursively convert Neo4j types to JSON-serializable types.

        Args:
            data: Data from Neo4j (can be dict, list, or primitive)

        Returns:
            JSON-serializable version of the data
        """
        if isinstance(data, (Date, date)):
            return data.isoformat()
        elif isinstance(data, (DateTime, datetime)):
            return data.isoformat()
        elif isinstance(data, Time):
            return data.isoformat()
        elif isinstance(data, dict):
            return {k: self._serialize_neo4j_types(v) for k, v in data.items()}
        elif isinstance(data, (list, tuple)):
            return [self._serialize_neo4j_types(item) for item in data]
        else:
            return data
