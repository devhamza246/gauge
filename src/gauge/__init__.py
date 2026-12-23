"""Gauge: regression-test, trace and cost-track any LLM app."""
from .budget import BudgetExceeded, SpendCap
from .models import Case, RunResult, Suite
from .runner import AppOutput, run_suite
from .tracing import UntrackedCall, observe, record_call, wrap_anthropic, wrap_openai

__all__ = ["AppOutput", "BudgetExceeded", "Case", "SpendCap", "RunResult", "Suite", "UntrackedCall", "observe", "record_call", "run_suite",
           "wrap_anthropic", "wrap_openai"]
__version__ = "0.1.0"
