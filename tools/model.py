"""One financial model for every plan, so pitches can be compared. Two independent calculations must agree."""
import random

KEYS = {  # id: (unit, direction in which it gets worse)
    "price": ("€ в месяц с клиента", -1),
    "variable_cost": ("€ в месяц на клиента", 1),
    "churn": ("доля клиентов в месяц", 1),
    "cac": ("€ за нового клиента", 1),
    "fixed_cost": ("€ в месяц", 1),
    "new_clients": ("новых клиентов в месяц", -1),
    "ramp_months": ("месяцев до полного темпа продаж", 1),
    "launch_cost": ("€ разово до первых продаж", 1),
}


def simulate(a, months):
    """Month by month: clients and the money accumulated from zero."""
    clients, total, out = 0.0, -a["launch_cost"], []
    for t in range(1, months + 1):
        new = a["new_clients"] * min(1.0, t / max(1.0, a["ramp_months"]))
        clients = clients * (1 - a["churn"]) + new
        flow = clients * (a["price"] - a["variable_cost"]) - a["fixed_cost"] - new * a["cac"]
        total += flow
        out.append({"clients": clients, "flow": flow, "total": total})
    return out


def total_by_cohorts(a, months):
    """The second calculation: sums every monthly cohort over its life, sharing no code with simulate()."""
    margin, keep = a["price"] - a["variable_cost"], 1 - a["churn"]
    total = -a["launch_cost"] - a["fixed_cost"] * months
    for start in range(1, months + 1):
        size = a["new_clients"] * min(1.0, start / max(1.0, a["ramp_months"]))
        life = months - start + 1
        kept = life if keep == 1 else (1 - keep**life) / (1 - keep)
        total += size * (margin * kept - a["cac"])
    return total


def npv(a, months, rate_year):
    r = (1 + rate_year) ** (1 / 12)
    return -a["launch_cost"] + sum(m["flow"] / r**t for t, m in enumerate(simulate(a, months), 1))


def quantile(values, q):
    s = sorted(values)
    return s[min(len(s) - 1, int(q * len(s)))]


def breaking_value(base, key, months, rate):
    """The value of one assumption at which NPV reaches zero while the others hold; None if it never does in 0..20x."""
    worse = KEYS[key][1]
    good, bad = base[key], (0.0 if worse < 0 else (1.0 if key == "churn" else base[key] * 20 + 1))
    if npv(base, months, rate) <= 0 or npv({**base, key: bad}, months, rate) > 0:
        return None
    for _ in range(60):
        mid = (good + bad) / 2
        good, bad = (mid, bad) if npv({**base, key: mid}, months, rate) > 0 else (good, mid)
    return good


def build(assumptions, mandate):
    months, rate = mandate["horizon_months"], mandate["discount_rate_year"]
    base = {k: float(assumptions[k]["value"]) for k in KEYS}
    path = simulate(base, months)
    if abs(path[-1]["total"] - total_by_cohorts(base, months)) > 0.01:
        raise AssertionError("два независимых расчёта модели не сошлись")
    rnd, paths, needs, values = random.Random(1), [], [], []
    for _ in range(mandate["monte_carlo_runs"]):
        a = {}
        for k in KEYS:
            lo, hi = sorted((float(assumptions[k]["worst"]), float(assumptions[k]["best"])))
            a[k] = lo if lo == hi else rnd.triangular(lo, hi, base[k])
        run = simulate(a, months)
        paths.append([m["total"] for m in run])
        needs.append(max(0.0, a["launch_cost"], -min(m["total"] for m in run)))
        values.append(npv(a, months, rate))
    margin = base["price"] - base["variable_cost"]
    r = lambda x, n=2: None if x is None else round(x, n)
    return {
        "margin": r(margin),
        "ltv": r(margin / base["churn"]) if base["churn"] else None,
        "ltv_cac": r(margin / base["churn"] / base["cac"]) if base["churn"] and base["cac"] else None,
        "payback_months": r(base["cac"] / margin, 1) if margin > 0 else None,
        "break_even_month": next((t for t, m in enumerate(path, 1) if m["flow"] > 0), None),
        "ask": r(quantile(needs, mandate["funding_confidence"]), 0),
        "npv_base": r(npv(base, months, rate), 0),
        "npv_p10": r(quantile(values, 0.1), 0),
        "npv_p50": r(quantile(values, 0.5), 0),
        "npv_p90": r(quantile(values, 0.9), 0),
        "loss_probability": r(sum(v < 0 for v in values) / len(values), 3),
        "clients_end": r(path[-1]["clients"], 0),
        "path": {q: [r(quantile([p[t] for p in paths], x), 0) for t in range(months)] for q, x in (("p10", 0.1), ("p50", 0.5), ("p90", 0.9))},
        "breaking": {k: r(breaking_value(base, k, months, rate), 4) for k in KEYS},
    }
