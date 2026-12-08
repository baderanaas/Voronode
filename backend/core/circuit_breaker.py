"""
Circuit Breaker Pattern for Tool Execution.

Prevents repeated execution of failing tools and provides graceful degradation.
After N consecutive failures, the circuit "opens" and prevents further attempts
for a cooldown period.
"""

import threading
import time
from typing import Dict, Callable, Any, Optional, Tuple, Type, Union
from enum import Enum
from backend.core.logging import get_logger

logger = get_logger(__name__)


class CircuitState(Enum):
    """Circuit breaker states."""
    CLOSED = "closed"  # Normal operation
    OPEN = "open"      # Blocking calls due to failures
    HALF_OPEN = "half_open"  # Testing if service recovered


class CircuitBreaker:
    """
    Circuit breaker for tool execution.

    States:
    - CLOSED: Normal operation, calls go through
    - OPEN: Too many failures, calls blocked
    - HALF_OPEN: Testing recovery, limited calls allowed

    Example:
        breaker = CircuitBreaker(failure_threshold=3, timeout=60)
        result = breaker.call(lambda: risky_operation())
    """

    def __init__(
        self,
        failure_threshold: int = 5,
        timeout: int = 60,
        expected_exception: Union[Type[BaseException], Tuple[Type[BaseException], ...]] = Exception,
        is_failure: Optional[Callable[[BaseException], bool]] = None,
    ):
        """
        Initialize circuit breaker.

        Args:
            failure_threshold: Consecutive failures before opening circuit;
                any success resets the count
            timeout: Seconds to wait before attempting recovery (half-open)
            expected_exception: Exception type, or tuple of types, that counts as a
                failure (default: Exception). Other exceptions pass through
                without changing the breaker's state.
            is_failure: Optional check on an expected exception; when it
                returns False the exception passes through uncounted
        """
        self.failure_threshold = failure_threshold
        self.timeout = timeout
        self.expected_exception = expected_exception
        self.is_failure = is_failure

        self.failure_count = 0
        self.last_failure_time = None
        self.state = CircuitState.CLOSED
        self._lock = threading.Lock()

    def call(self, func: Callable, *args, **kwargs) -> Any:
        """
        Execute function with circuit breaker protection.

        Args:
            func: Function to execute
            *args: Positional arguments for func
            **kwargs: Keyword arguments for func

        Returns:
            Function result if successful

        Raises:
            CircuitOpenError: If circuit is open (too many failures)
            Exception: Original exception from func if circuit is closed
        """
        with self._lock:
            if self.state == CircuitState.OPEN:
                # Check if timeout has passed
                if self._should_attempt_reset():
                    logger.debug("circuit_breaker_half_open", timeout_passed=True)
                    self.state = CircuitState.HALF_OPEN
                else:
                    logger.warning("circuit_breaker_open", failures=self.failure_count)
                    raise CircuitOpenError(
                        f"Circuit breaker is OPEN after {self.failure_count} failures. "
                        f"Try again in {self._remaining_timeout():.0f} seconds."
                    )

        try:
            # Execute function
            result = func(*args, **kwargs)
        except self.expected_exception as e:
            if self.is_failure is not None and not self.is_failure(e):
                raise
            with self._lock:
                # Failure! Increment counter
                self.failure_count += 1
                self.last_failure_time = time.time()

                logger.warning(
                    "circuit_breaker_failure",
                    failure_count=self.failure_count,
                    threshold=self.failure_threshold,
                )

                # Open circuit if threshold reached
                if self.failure_count >= self.failure_threshold:
                    self.state = CircuitState.OPEN
                    logger.error(
                        "circuit_breaker_opened",
                        failures=self.failure_count,
                        timeout=self.timeout,
                    )

            # Re-raise original exception
            raise

        with self._lock:
            # Success! Reset failure count
            if self.state == CircuitState.HALF_OPEN:
                logger.info("circuit_breaker_recovered")
                self.state = CircuitState.CLOSED
            self.failure_count = 0

        return result

    def _should_attempt_reset(self) -> bool:
        """Check if enough time has passed to attempt recovery."""
        if self.last_failure_time is None:
            return True
        return time.time() - self.last_failure_time >= self.timeout

    def _remaining_timeout(self) -> float:
        """Calculate remaining timeout in seconds."""
        if self.last_failure_time is None:
            return 0
        elapsed = time.time() - self.last_failure_time
        return max(0, self.timeout - elapsed)

    def reset(self):
        """Manually reset circuit breaker to CLOSED state."""
        logger.info("circuit_breaker_manual_reset")
        with self._lock:
            self.state = CircuitState.CLOSED
            self.failure_count = 0
            self.last_failure_time = None


class CircuitOpenError(Exception):
    """Raised when circuit breaker is open and blocking calls."""
    pass


class ToolCircuitBreakerManager:
    """
    Manages circuit breakers for multiple tools.

    Each tool gets its own circuit breaker to prevent one failing tool
    from affecting others.
    """

    def __init__(
        self,
        failure_threshold: int = 3,
        timeout: int = 30,
        expected_exception: Union[Type[BaseException], Tuple[Type[BaseException], ...]] = Exception,
        is_failure: Optional[Callable[[BaseException], bool]] = None,
    ):
        """
        Initialize manager.

        Args:
            failure_threshold: Failures before opening circuit
            timeout: Cooldown period in seconds
            expected_exception: Exception type(s) each breaker counts as failures
            is_failure: Check each breaker applies to an expected exception
        """
        self.failure_threshold = failure_threshold
        self.timeout = timeout
        self.expected_exception = expected_exception
        self.is_failure = is_failure
        self.breakers: Dict[str, CircuitBreaker] = {}
        self._lock = threading.Lock()

    def get_breaker(self, tool_name: str) -> CircuitBreaker:
        """
        Get or create circuit breaker for a tool.

        Args:
            tool_name: Name of the tool

        Returns:
            CircuitBreaker instance for this tool
        """
        with self._lock:
            if tool_name not in self.breakers:
                self.breakers[tool_name] = CircuitBreaker(
                    failure_threshold=self.failure_threshold,
                    timeout=self.timeout,
                    expected_exception=self.expected_exception,
                    is_failure=self.is_failure,
                )
            return self.breakers[tool_name]

    def reset_all(self):
        """Reset all circuit breakers."""
        for breaker in self.breakers.values():
            breaker.reset()

    def get_status(self) -> Dict[str, Dict[str, Any]]:
        """
        Get status of all circuit breakers.

        Returns:
            Dict mapping tool names to their breaker status
        """
        return {
            tool_name: {
                "state": breaker.state.value,
                "failure_count": breaker.failure_count,
                "last_failure": breaker.last_failure_time,
            }
            for tool_name, breaker in self.breakers.items()
        }
