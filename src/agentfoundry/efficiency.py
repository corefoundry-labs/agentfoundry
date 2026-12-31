"""Offline EFF-005. No hooks, price defaults or provider calls."""
from math import isfinite
from statistics import median, quantiles

BASE = {"prompt", "instructions", "skills", "history", "code", "docs"}
RATES = ("uncached", "read", "write", "output")
STATES = ("explore", "implement", "debug", "verify", "delegate", "rework",
          "finish", "abandon", "fail")


def require(condition):
    if not condition:
        raise ValueError("Invalid or incomparable efficiency data")


def valid(x):
    return type(x) in (int, float) and 0 <= x <= 10**13 and isfinite(x)


def contexts(base, additions, keep):
    """Exact discrete sum. keep(j,t) is cumulative retention, zero-based."""
    return [b + sum(additions[j] * keep(j, t) for j in range(t))
            for t, b in enumerate(base)]


def simulate(spec):
    require(isinstance(spec, dict) and spec.keys() <= {
        "base", "requests", "observation", "output", "window", "retention",
        "compact_every", "compact_ratio", "cache_read", "cache_write", "rates",
        "delegations", "retries", "fixed_ms", "prefill_ms", "decode_ms", "states"})
    base = spec.get("base")
    if isinstance(base, dict):
        require(base and base.keys() <= BASE and all(map(valid, base.values())))
        base = sum(base.values())
    n = spec.get("requests")
    require(valid(base) and type(n) is int and 1 <= n <= 1000)
    for key in ("window", "compact_every", "delegations", "retries"):
        v = spec.get(key, 0)
        require(type(v) is int and 0 <= v <= 1000)
    window = spec.get("window", n)
    period = spec.get("compact_every", 0)
    keep, ratio, read, write = (spec.get(k, default) for k, default in
                                zip(("retention", "compact_ratio", "cache_read", "cache_write"),
                                    (1, 1, 0, 0)))
    require(all(valid(x) and x <= 1 for x in (keep, ratio, read, write)) and read + write <= 1)
    require(bool(period) == ("compact_ratio" in spec))

    def series(key):
        v = spec.get(key)
        values = v if isinstance(v, list) else [v] * n
        require(len(values) == n and all(map(valid, values)))
        return values

    output, observation = series("output"), series("observation")
    additions = [x + y for x, y in zip(output, observation)]

    def retained(j, t):
        if t - j > window:
            return 0
        cuts = t // period - j // period if period else 0
        return keep ** (t - j) * ratio ** cuts

    inputs = contexts([base] * n, additions, retained)
    copies = 1 + spec.get("delegations", 0) + spec.get("retries", 0)
    total = sum(inputs) * copies
    cache_known = "cache_read" in spec and "cache_write" in spec
    require(cache_known or not ({"cache_read", "cache_write", "rates", "prefill_ms"} & spec.keys()))
    parts = dict(zip(RATES, (total * (1 - (read + write)), total * read,
                             total * write, sum(output) * copies)))
    cost = latency = None
    if "rates" in spec:
        rates = spec["rates"]
        require(isinstance(rates, dict) and rates.keys() == parts.keys() and all(map(valid, rates.values())))
        cost = sum(parts[k] * rates[k] for k in parts) / 1e6
    times = ("fixed_ms", "prefill_ms", "decode_ms")
    if any(k in spec for k in times):
        require(all(valid(spec.get(k)) for k in times))
        latency = (n * copies * spec["fixed_ms"] + (parts["uncached"] + parts["write"])
                   * spec["prefill_ms"] + parts["output"] * spec["decode_ms"])
    by_state = {}
    if "states" in spec:
        states = spec["states"]
        require(isinstance(states, list) and len(states) == n and all(s in STATES for s in states))
        for state, x, y in zip(states, inputs, output):
            by_state[state] = by_state.get(state, 0) + copies * (x + y)
    if not cache_known:
        parts.update(uncached=None, read=None, write=None)
    return dict(provenance="ESTIMATED", input_per_path=inputs, paths=copies, input=total,
                tokens=total + parts["output"], **parts, serial_ms=latency, cost=cost,
                state_tokens=by_state or None,
                reuse_per_path=[sum(retained(j, t) for t in range(j+1, n)) for j in range(n)])


def evaluate(groups):
    """Matched task order. Keep failures. Only compare feasible policies."""
    results = []
    for group in groups:
        require(isinstance(group, dict) and type(group.get("eligible")) is bool)
        rows = group.get("tasks")
        require(isinstance(rows, list) and rows)
        for r in rows:
            require(isinstance(r, dict) and type(r.get("success")) is bool and
                    type(r.get("task")) is int and
                    all(valid(r.get(k)) for k in ("tokens", "ms", "quality")) and r["quality"] <= 1
                    and ("cost" not in r or valid(r["cost"])))
        ids = [r["task"] for r in rows]
        require(len(set(ids)) == len(rows) and ids == [r["task"] for r in groups[0]["tasks"]])
        keys = ["tokens", "ms"]
        if any("cost" in r for r in rows):
            require(all("cost" in r for r in rows))
            keys.append("cost")
        totals = {k: sum(r[k] for r in rows) for k in keys}
        wins = sum(r["success"] for r in rows)
        results.append(dict(resources=totals, success=wins / len(rows),
                            quality=sum(r["quality"] for r in rows) / len(rows),
                            efficiency={k: wins / v if v else None for k, v in totals.items()}))
        require(len(rows) == len(groups[0]["tasks"]) and totals.keys() == results[0]["resources"].keys())
    vectors = {i: [*r["resources"].values(), -r["success"], -r["quality"]]
               for i, r in enumerate(results) if groups[i]["eligible"]}
    frontier = [i for i, v in vectors.items() if not any(
        u != v and all(x <= y for x, y in zip(u, v)) for u in vectors.values())]
    return dict(policies=results, pareto=frontier)


def backtest(samples):
    """One independent task per row (start, end, project, tokens)."""
    ordered = sorted(samples)
    result = {"tasks": len(samples), "prediction": None}
    if len(samples) < 40:
        return result
    test = ordered[-10:]
    train = [x[3] for x in ordered[:-10] if x[1] < test[0][0]
             and x[2] not in {y[2] for y in test}]
    result["training"] = len(train)
    if len(train) >= 30:
        q = quantiles(train, n=10, method="inclusive")
        point = median(train)
        result.update(prediction=point, interval80=[q[0], q[-1]],
                      mae=sum(abs(x[3] - point) for x in test)/len(test),
                      coverage=sum(q[0] <= x[3] <= q[-1] for x in test)/len(test))
    return result


def analyze(action, data):
    if action == "backtest":
        require(isinstance(data, list))
        samples, ids = [], set()
        for row in data:
            require(isinstance(row, dict) and all(type(row.get(k)) is int and valid(row[k])
                    for k in ("task", "project", "start", "end", "tokens"))
                    and row["task"] not in ids and row["end"] >= row["start"])
            ids.add(row["task"])
            samples.append((row["start"], row["end"], row["project"], row["tokens"]))
        return backtest(samples)
    require(isinstance(data, list) and 1 <= len(data) <= 12)
    if action == "evaluate":
        return evaluate(data)
    runs = [simulate(s) for s in data]
    for s, run in zip(data, runs):
        run["delta_tokens"] = run["tokens"] - runs[0]["tokens"]
        run["fixed_path"] = all(s.get(k, 0) == data[0].get(k, 0) for k in
                                ("requests", "delegations", "retries", "states", "output"))
    return dict(simulations=runs)
