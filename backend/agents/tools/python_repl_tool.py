"""
PythonREPLTool - Evaluate small calculation scripts.

Despite the name, nothing is passed to exec or eval: scripts run on
SafeEvaluator, which understands arithmetic, comparisons, variables,
comprehensions, indexing and a fixed set of math/statistics functions, and
refuses imports, attribute access, loops and file or network access.
"""

from typing import Any, Dict, Optional

from backend.agents.tools.safe_expression import (
    CalculationSyntaxError,
    EvaluationLimitError,
    SafeEvaluator,
    UnsafeCodeError,
)
from backend.core.logging import get_logger
import re

logger = get_logger(__name__)


class PythonREPLTool:
    """
    Tool for formulas beyond CalculatorTool's fixed operations.

    Use cases:
    - Statistics (statistics.mean, median, stdev, quantiles, ...)
    - Financial formulas written as arithmetic (NPV, growth, depreciation)
    - Reshaping lists of numbers with comprehensions

    Not supported: import, attribute access other than math.<fn> /
    statistics.<fn>, for/while loops, def/class, files, network.
    """

    def run(
        self,
        query: str = "",
        action: str = "",
        context: Optional[Dict[str, Any]] = None,
        code: Optional[str] = None,
        *,
        user_id: str,
    ) -> Dict[str, Any]:
        """
        Evaluate a calculation script.

        Args:
            query: User's original query (unused; kept for the tool interface)
            action: Description containing the script, optionally in a code block
            context: Previous results (unused)
            user_id: Caller; accepted like every executor tool. This tool reads no
                user data, so results do not depend on it.
            code: Script to evaluate (extracted from action if not provided)

        Returns:
            {
                "result": "<printed output or last expression value>",
                "success": true/false,
                "code": "<script>",
                "error": "<reason if refused or failed>"
            }
        """
        # Extract code from action if not provided directly
        if not code:
            code = self._extract_code_from_action(action)

        if not code:
            return {
                "error": "No calculation provided to evaluate",
                "success": False,
            }

        logger.debug("python_repl_executing", code_length=len(code))

        try:
            result = SafeEvaluator().run(code)
        except CalculationSyntaxError as e:
            logger.info("python_repl_unparseable", reason=str(e))
            return {
                "error": f"Could not parse a calculation from this step: {e}",
                "success": False,
                "code": code,
            }
        except UnsafeCodeError as e:
            logger.warning("python_repl_blocked", reason=str(e))
            return {"error": f"Not allowed: {e}", "success": False, "code": code}
        except EvaluationLimitError as e:
            logger.warning("python_repl_limit", reason=str(e))
            return {"error": f"Limit exceeded: {e}", "success": False, "code": code}
        except Exception as e:
            logger.info("python_repl_failed", error_type=type(e).__name__, error=str(e)[:200])
            return {
                "error": f"{type(e).__name__}: {e}",
                "success": False,
                "code": code,
            }

        logger.debug("python_repl_success", output_length=len(result))
        return {
            "result": result or "Calculation finished (no output)",
            "success": True,
            "code": code,
        }

    def _extract_code_from_action(self, action: str) -> Optional[str]:
        """
        Extract Python code from action string.

        Looks for code blocks in markdown format or raw Python code.
        """
        # Try to find code in markdown code blocks
        code_block_match = re.search(r'```python\s*(.*?)\s*```', action, re.DOTALL)
        if code_block_match:
            return code_block_match.group(1).strip()

        code_block_match = re.search(r'```\s*(.*?)\s*```', action, re.DOTALL)
        if code_block_match:
            return code_block_match.group(1).strip()

        # If no code blocks, treat entire action as code if it looks like Python
        if any(keyword in action for keyword in ["import", "def ", "print(", "="]):
            return action.strip()

        return None
