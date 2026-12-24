from collections.abc import Callable
from time import thread_time

CPU_BUDGET_SECONDS = 5.0


def assert_within_cpu_budget(
    function: Callable[[str], str], text: str, *, budget: float = CPU_BUDGET_SECONDS
) -> str:
    started = thread_time()
    result = function(text)
    used = thread_time() - started

    assert used < budget, f"used {used:.3f}s of CPU, budget {budget:.3f}s"
    return result
