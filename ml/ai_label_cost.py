"""Token and cost accounting for AI pre-label calls.

Every call reports its tokens and a dollar figure, stored with the suggestion and
summed per run, so a batch can be watched and capped while it runs.

On the CLI backend the figure is the CLI's own `total_cost_usd`: the list-price
value of the call. A subscription isn't billed it; it measures how much of the
plan's usage the run takes. On the API backend it is computed from the API's
token counts at the published rates below.
"""
import threading

# $ per million tokens: (input, output). Cache writes bill 1.25x input (5-minute)
# and cache reads 0.1x input.
PRICES_PER_MTOK = {
    "claude-haiku-5-5": (0.10, 0.50),
    "claude-sonnet-5-5": (2.00, 10.00),
    "claude-opus-5-5": (4.00, 20.00),
}


def _tokens(usage, name: str) -> int:
    value = usage.get(name) if isinstance(usage, dict) else getattr(usage, name, None)
    return int(value or 0)


def usage_record(usage, model: str, cost_usd: float | None = None) -> dict:
    """Tokens of one call plus its cost: the given figure, else computed from
    the price table (None for a model the table doesn't know)."""
    record = {
        "input_tokens": _tokens(usage, "input_tokens"),
        "output_tokens": _tokens(usage, "output_tokens"),
        "cache_write_tokens": _tokens(usage, "cache_creation_input_tokens"),
        "cache_read_tokens": _tokens(usage, "cache_read_input_tokens"),
    }
    if cost_usd is None and model in PRICES_PER_MTOK:
        price_in, price_out = PRICES_PER_MTOK[model]
        cost_usd = (record["input_tokens"] * price_in
                    + record["cache_write_tokens"] * price_in * 1.25
                    + record["cache_read_tokens"] * price_in * 0.1
                    + record["output_tokens"] * price_out) / 1e6
    record["cost_usd"] = round(cost_usd, 8) if cost_usd is not None else None
    return record


class CostTally:
    """Running totals across a batch; safe to add to from worker threads."""

    def __init__(self):
        self._lock = threading.Lock()
        self.calls = 0
        self.input_tokens = 0
        self.output_tokens = 0
        self.cached_tokens = 0
        self.cost_usd = 0.0
        self.unpriced_calls = 0

    def add(self, record: dict | None):
        if not record:
            return
        with self._lock:
            self.calls += 1
            self.input_tokens += record.get("input_tokens", 0)
            self.output_tokens += record.get("output_tokens", 0)
            self.cached_tokens += (record.get("cache_write_tokens", 0)
                                   + record.get("cache_read_tokens", 0))
            if record.get("cost_usd") is None:
                self.unpriced_calls += 1
            else:
                self.cost_usd += record["cost_usd"]

    def per_call(self) -> float:
        priced = self.calls - self.unpriced_calls
        return self.cost_usd / priced if priced else 0.0

    def summary(self) -> str:
        if not self.calls:
            return "no calls"
        text = (f"{self.calls} calls, {self.input_tokens + self.cached_tokens:,} in "
                f"({self.cached_tokens:,} cached) / {self.output_tokens:,} out tokens, "
                f"${self.cost_usd:.4f} (${self.per_call():.5f}/frame)")
        if self.unpriced_calls:
            text += f", {self.unpriced_calls} unpriced"
        return text
