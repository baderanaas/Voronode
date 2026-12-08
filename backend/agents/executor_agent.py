"""
Executor Agent - Tool execution engine.

Executes tools according to plans from PlannerAgent. Supports two execution modes:
- one_way: Execute all steps sequentially (for simple queries)
- react: Execute single step at a time with dynamic planning (for complex queries)

Enhanced with:
- Circuit breaker pattern for failing tools. Breakers are shared by all
  users, so only OUTAGE_ERRORS (a dependency is down) count as
  failures; errors caused by one user's input never block a tool for others
- Timeout handling for long-running tools
- User-friendly error messages
- Graceful degradation
"""

from backend.core.logging import get_logger
import importlib
import threading
import time
from typing import Callable, Dict, Any, List, Optional
from concurrent.futures import ThreadPoolExecutor, wait

from backend.core.circuit_breaker import ToolCircuitBreakerManager, CircuitOpenError
from backend.core.outages import OUTAGE_ERRORS, ToolTimedOut, is_outage

logger = get_logger(__name__)


TOOL_MODULES: Dict[str, str] = {
    "CypherQueryTool": "cypher_query_tool",
    "VectorSearchTool": "vector_search_tool",
    "CalculatorTool": "calculator_tool",
    "GraphExplorerTool": "graph_explorer_tool",
    "ComplianceCheckTool": "compliance_check_tool",
    "DateTimeTool": "datetime_tool",
    "WebSearchTool": "web_search_tool",
    "PythonREPLTool": "python_repl_tool",
    "WorkflowTool": "workflow_tool",
}
"""Executor tool name -> module in backend.agents.tools defining a class of that name."""


def load_tool_class(tool_name: str) -> type:
    """Import the class for one of the executor's tools."""
    module = importlib.import_module(f"backend.agents.tools.{TOOL_MODULES[tool_name]}")
    return getattr(module, tool_name)


def tool_run_kwargs(
    query: str, action: str, user_id: str, context: Optional[Dict[str, Any]] = None
) -> Dict[str, Any]:
    """The keyword arguments the executor passes to every tool's run()."""
    kwargs: Dict[str, Any] = {"query": query, "action": action, "user_id": user_id}
    if context:
        kwargs["context"] = context
    return kwargs


TOOL_FACTORIES: Dict[str, Callable[[], Any]] = {
    name: (lambda name=name: load_tool_class(name)()) for name in TOOL_MODULES
}

_shared_executor: Optional["ExecutorAgent"] = None
_shared_executor_lock = threading.Lock()


def get_shared_executor() -> "ExecutorAgent":
    """The process-wide ExecutorAgent.

    Reusing it keeps tool clients (Neo4j drivers, HTTP clients) and circuit
    breaker state across requests instead of rebuilding them on every call.
    Tools hold no per-request state; each call passes user_id explicitly.
    """
    global _shared_executor
    if _shared_executor is None:
        with _shared_executor_lock:
            if _shared_executor is None:
                _shared_executor = ExecutorAgent()
    return _shared_executor


class ExecutorAgent:
    """
    Agent that executes tools based on plan.

    Responsibilities:
    1. Execute tools in one_way mode (all steps at once)
    2. Execute single step in react mode
    3. Handle tool errors gracefully
    4. Track execution metadata (time, tools used, success rate)
    """

    def __init__(
        self,
        tool_timeout: int = 30,
        circuit_breaker_threshold: int = 3,
        circuit_breaker_timeout: int = 60,
    ):
        """
        Initialize Executor with all available tools.

        Args:
            tool_timeout: Maximum seconds to wait for tool execution (default: 30)
            circuit_breaker_threshold: Failures before opening circuit (default: 3)
            circuit_breaker_timeout: Cooldown period in seconds (default: 60)
        """
        self.tools = {}
        self.tool_timeout = tool_timeout
        self.circuit_breaker_manager = ToolCircuitBreakerManager(
            failure_threshold=circuit_breaker_threshold,
            timeout=circuit_breaker_timeout,
            expected_exception=OUTAGE_ERRORS,
            is_failure=is_outage,
        )
        self._tools_lock = threading.Lock()
        self._initialize_tools()

    def _initialize_tools(self):
        """Build every tool that can be built now.

        A tool whose construction fails (for example ChromaDB is down) is not
        cached; _get_tool tries again on the next call that needs it.
        """
        for name in TOOL_FACTORIES:
            self._get_tool(name)

    def _get_tool(self, tool_name: str) -> Optional[Any]:
        """The cached tool, built on first use; None if unknown or not buildable.

        Building goes through the tool's circuit breaker: a dependency outage
        during construction counts as a failure, and while the circuit is
        open the tool is not rebuilt on every request.
        """
        tool = self.tools.get(tool_name)
        if tool is not None or tool_name not in TOOL_FACTORIES:
            return tool
        breaker = self.circuit_breaker_manager.get_breaker(tool_name)
        try:
            built = breaker.call(TOOL_FACTORIES[tool_name])
        except CircuitOpenError:
            logger.debug("tool_init_skipped_circuit_open", tool=tool_name)
            return None
        except Exception as e:
            logger.warning("tool_init_failed", tool=tool_name, error=str(e))
            return None
        with self._tools_lock:
            return self.tools.setdefault(tool_name, built)

    def _missing_tool_error(self, tool_name: str) -> str:
        """Error for a tool that is unknown, or known but could not be built."""
        if tool_name in TOOL_FACTORIES:
            return f"Tool {tool_name} is temporarily unavailable"
        return f"Tool {tool_name} not found"

    def _run_with_deadline(self, run_tool: Callable[[], Any]) -> Any:
        """run_tool's result, or ToolTimedOut once tool_timeout passes.

        Called through breaker.call in the caller's thread, so an open breaker
        stops the tool before it starts and the breaker counts the deadline
        itself. A call abandoned at the deadline that finishes later never
        reaches the breaker, so it cannot reset the failure count. A
        TimeoutError the tool raises itself is passed on as it is, uncounted.
        An abandoned call keeps its thread until the tool returns; the breaker
        bounds how many pile up, since it refuses calls once it opens.
        """
        pool = ThreadPoolExecutor(max_workers=1)
        try:
            future = pool.submit(run_tool)
            done, _ = wait([future], timeout=self.tool_timeout)
            if not done:
                raise ToolTimedOut(f"Tool exceeded {self.tool_timeout}s timeout")
            return future.result()
        finally:
            pool.shutdown(wait=False)

    def _execute_tool_with_protection(
        self,
        tool_name: str,
        tool: Any,
        user_query: str,
        action: str,
        context: Optional[Dict[str, Any]] = None,
        *,
        user_id: str,
    ) -> Dict[str, Any]:
        """
        Execute tool with circuit breaker and timeout protection.

        Args:
            tool_name: Name of the tool
            tool: Tool instance
            user_query: Original user query
            action: Action to perform
            context: Optional context (for ReAct mode)

        Returns:
            Dict with result or error information
        """
        breaker = self.circuit_breaker_manager.get_breaker(tool_name)

        try:
            # Execute with circuit breaker protection
            def run_tool():
                return tool.run(**tool_run_kwargs(user_query, action, user_id, context))

            # Execute with timeout using ThreadPoolExecutor
            result = breaker.call(self._run_with_deadline, run_tool)

            return {
                "result": result,
                "status": "success",
            }

        except CircuitOpenError as e:
            # Circuit breaker is open - tool has been failing repeatedly
            logger.warning(
                "tool_circuit_open",
                tool=tool_name,
                error=str(e),
            )
            return {
                "error": self._user_friendly_error(tool_name, "circuit_open"),
                "error_type": "circuit_open",
                "status": "failed",
                "technical_error": str(e),
            }

        except ToolTimedOut:
            # Tool exceeded timeout
            logger.error(
                "tool_timeout",
                tool=tool_name,
                timeout=self.tool_timeout,
            )
            return {
                "error": self._user_friendly_error(tool_name, "timeout"),
                "error_type": "timeout",
                "status": "failed",
                "technical_error": f"Tool exceeded {self.tool_timeout}s timeout",
            }

        except Exception as e:
            # General tool error
            error_type = type(e).__name__
            logger.error(
                "tool_execution_failed",
                tool=tool_name,
                error=str(e),
                error_type=error_type,
            )
            return {
                "error": self._user_friendly_error(tool_name, "general", str(e)),
                "error_type": "execution_error",
                "status": "failed",
                "technical_error": str(e),
            }

    def _user_friendly_error(
        self,
        tool_name: str,
        error_type: str,
        technical_msg: str = "",
    ) -> str:
        """
        Convert technical errors to user-friendly messages.

        Args:
            tool_name: Name of the tool that failed
            error_type: Type of error (circuit_open, timeout, general)
            technical_msg: Technical error message

        Returns:
            User-friendly error message
        """
        tool_descriptions = {
            "CypherQueryTool": "database query",
            "VectorSearchTool": "document search",
            "CalculatorTool": "calculation",
            "GraphExplorerTool": "data exploration",
            "ComplianceCheckTool": "compliance check",
            "DateTimeTool": "date/time operation",
            "WebSearchTool": "web search",
            "PythonREPLTool": "code execution",
        }

        tool_desc = tool_descriptions.get(tool_name, "operation")

        if error_type == "circuit_open":
            return (
                f"The {tool_desc} service is temporarily unavailable due to repeated errors. "
                f"Please try again in a minute or rephrase your question to use a different approach."
            )
        elif error_type == "timeout":
            return (
                f"The {tool_desc} took too long to complete. "
                f"Try simplifying your query or breaking it into smaller parts."
            )
        elif "not found" in technical_msg.lower() or "no results" in technical_msg.lower():
            return (
                "I couldn't find any matching data for your query. "
                "Try rephrasing or checking if the data exists in the system."
            )
        elif "connection" in technical_msg.lower():
            return (
                "I'm having trouble connecting to the database. "
                "Please try again in a moment."
            )
        else:
            # Generic error - still make it friendlier
            return (
                f"I encountered an issue while performing the {tool_desc}. "
                f"Please try rephrasing your question or contact support if this persists."
            )

    def execute_one_way(self, plan: Dict[str, Any], user_query: str, *, user_id: str) -> Dict[str, Any]:
        """
        Execute all steps sequentially (one-way mode).

        Used for simple queries where all steps can be planned upfront
        and don't depend on intermediate results.

        Args:
            plan: Execution plan from Planner (contains "steps" list)
            user_query: Original user query for context

        Returns:
            {
                "results": [...],  # List of step results
                "status": "success" | "partial" | "failure",
                "metadata": {
                    "execution_mode": "one_way",
                    "execution_time": 1.2,
                    "steps_completed": 2,
                    "steps_total": 2,
                    "tools_used": ["CypherQueryTool", "CalculatorTool"]
                }
            }
        """
        logger.debug("executor_one_way_started", steps=len(plan.get("steps", [])))

        results = []
        start_time = time.time()
        steps = plan.get("steps", [])

        for idx, step in enumerate(steps):
            tool_name = step["tool"]
            action = step["action"]

            logger.debug("executor_step", step=idx + 1, tool=tool_name)

            # Get tool
            tool = self._get_tool(tool_name)
            if not tool:
                results.append({
                    "step": idx + 1,
                    "tool": tool_name,
                    "error": self._missing_tool_error(tool_name),
                    "status": "failed",
                })
                continue

            # Execute tool with protection (circuit breaker + timeout)
            execution_result = self._execute_tool_with_protection(
                tool_name=tool_name,
                tool=tool,
                user_query=user_query,
                action=action,
                user_id=user_id,
            )

            # Add step metadata
            step_result = {
                "step": idx + 1,
                "tool": tool_name,
                "action": action,
                **execution_result,
            }
            results.append(step_result)

            if execution_result["status"] == "success":
                logger.debug("executor_step_success", step=idx + 1, tool=tool_name)
            else:
                logger.warning(
                    "executor_step_failed",
                    step=idx + 1,
                    tool=tool_name,
                    error_type=execution_result.get("error_type"),
                )

        execution_time = time.time() - start_time

        # Determine overall status
        success_count = sum(1 for r in results if r["status"] == "success")
        if success_count == len(results):
            overall_status = "success"
        elif success_count > 0:
            overall_status = "partial"
        else:
            overall_status = "failure"

        logger.debug(
            "executor_one_way_complete",
            status=overall_status,
            steps_completed=success_count,
            steps_total=len(results),
            execution_time=execution_time,
        )

        return {
            "results": results,
            "status": overall_status,
            "metadata": {
                "execution_mode": "one_way",
                "execution_time": execution_time,
                "steps_completed": success_count,
                "steps_total": len(results),
                "tools_used": [step["tool"] for step in steps],
            },
        }

    def execute_react_step(
        self,
        step: Dict[str, Any],
        user_query: str,
        previous_results: List[Dict[str, Any]],
        *,
        user_id: str,
    ) -> Dict[str, Any]:
        """
        Execute single step in ReAct mode.

        Used for complex queries where each step depends on previous results
        and dynamic planning is needed.

        Args:
            step: Single step to execute (contains "tool" and "action")
            user_query: Original user query for context
            previous_results: Results from previous steps (for context)

        Returns:
            {
                "tool": "CypherQueryTool",
                "action": "Find most expensive project",
                "result": {...},
                "status": "success" | "failed",
                "error": "..." # If failed
            }
        """
        tool_name = step["tool"]
        action = step["action"]

        logger.debug("executor_react_step", tool=tool_name, action=action[:50])

        # Get tool
        tool = self._get_tool(tool_name)
        if not tool:
            return {
                "tool": tool_name,
                "action": action,
                "error": self._missing_tool_error(tool_name),
                "status": "failed",
            }

        # Execute tool with protection (circuit breaker + timeout)
        execution_result = self._execute_tool_with_protection(
            tool_name=tool_name,
            tool=tool,
            user_query=user_query,
            action=action,
            context={"previous_results": previous_results},
            user_id=user_id,
        )

        # Add tool and action to result
        result = {
            "tool": tool_name,
            "action": action,
            **execution_result,
        }

        if execution_result["status"] == "success":
            logger.debug("executor_react_step_success", tool=tool_name)
        else:
            logger.warning(
                "executor_react_step_failed",
                tool=tool_name,
                error_type=execution_result.get("error_type"),
            )

        return result
