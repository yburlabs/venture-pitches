"""One financial model for every plan, so pitches can be compared. Two independent calculations must agree.

Clients are not a guess: they come out of one sales channel. Contacts x conversion = new clients, and a channel ends
when everybody in it has been contacted.
"""
import random

INPUTS = {  # name: (what it is, direction in which it gets worse); money is in the currency of the mandate
    "price": ("деньги в месяц с клиента", -1),
    "variable_cost": ("деньги в месяц на клиента", 1),
    "churn": ("доля клиентов в месяц; 1 = разовая покупка", 1),
    "fixed_cost": ("деньги в месяц", 1),
    "launch_cost": ("деньги до первых продаж", 1),
    "launch_months": ("месяцев до первых продаж", 1),
    "ramp_months": ("месяцев до полного темпа продаж", 1),
    "contacts_month": ("новых людей или фирм в канале в месяц, когда темп полный", -1),
    "audience": ("сколько людей или фирм есть в канале за весь срок плана", -1),
    "conversion": ("доля контактов, которые заплатят", -1),
    "cost_contact": ("деньги за один контакт", 1),
    "cost_client": ("деньги за одну продажу: комиссия, подключение", 1),
}
OWN = ["price", "variable_cost", "churn", "fixed_cost", "launch_cost", "launch_months", "ramp_months"]


def simulate(a, months):
    """Month by month: contacts, clients and the money accumulated from zero."""
    wait = round(a["launch_months"])
    left, clients, total, out = a["audience"], 0.0, 0.0 if wait else -a["launch_cost"], []
    for t in range(1, months + 1):
        contacts = min(left, a["contacts_month"] * min(1.0, max(0, t - wait) / max(1.0, a["ramp_months"])))
        left -= contacts
        new = contacts * a["conversion"]
        clients = clients * (1 - a["churn"]) + new
        flow = clients * (a["price"] - a["variable_cost"]) - a["fixed_cost"] - contacts * a["cost_contact"] - new * a["cost_client"] - (a["launch_cost"] / wait if t <= wait else 0)
        total += flow
        out.append({"new": new, "clients": clients, "flow": flow, "total": total})
    return out


def total_by_cohorts(a, months):
    """The second calculation: sums every monthly cohort over its life, sharing no code with simulate()."""
    margin, keep, ramp = a["price"] - a["variable_cost"], 1 - a["churn"], max(1.0, a["ramp_months"])
    wait, whole = round(a["launch_months"]), int(max(1.0, a["ramp_months"]))

    def contacted(k):  # everybody contacted in the first k months of sales
        n = min(k, whole)
        return min(a["audience"], a["contacts_month"] * (n * (n + 1) / 2 / ramp + max(0, k - whole)))

    total = -a["launch_cost"] * (min(1, months / wait) if wait else 1) - a["fixed_cost"] * months
    for start in range(1, months - wait + 1):
        size = contacted(start) - contacted(start - 1)
        life = months - wait - start + 1
        kept = life if keep == 1 else (1 - keep**life) / (1 - keep)
        total += size * (a["conversion"] * (margin * kept - a["cost_client"]) - a["cost_contact"])
    return total


def npv(a, months, rate_year, path=None):
    r = (1 + rate_year) ** (1 / 12)
    return (0 if round(a["launch_months"]) else -a["launch_cost"]) + sum(m["flow"] / r**t for t, m in enumerate(path or simulate(a, months), 1))


def money_needed(a, path):
    return max(0.0, 0.0 if round(a["launch_months"]) else a["launch_cost"], -min(m["total"] for m in path))


def cac(a):
    return a["cost_contact"] / a["conversion"] + a["cost_client"] if a["conversion"] else None


def break_even(path):
    """The first month after which no month loses money."""
    bad = max((t for t, m in enumerate(path, 1) if m["flow"] <= 0), default=0)
    return bad + 1 if bad < len(path) else None


def served_year(path):
    """The most different clients served in any twelve months: old ones at the start and everybody new since."""
    most = 0
    for end in range(min(12, len(path)), len(path) + 1):
        before = path[end - 13] if end > 12 else None
        old = before["clients"] if before and before["clients"] > before["new"] * (1 + 1e-9) else 0
        most = max(most, old + sum(m["new"] for m in path[max(0, end - 12):end]))
    return most


def fails(a, m, profit, customers=None):
    """Every reason why these numbers do not make a business within the mandate. Nothing left: the numbers hold."""
    path, margin, out = simulate(a, m["horizon_months"]), a["price"] - a["variable_cost"], []
    if margin <= 0:
        return ["клиент приносит меньше, чем стоит"]
    price_of_client = cac(a)
    if price_of_client is None or (price_of_client and margin / max(a["churn"], 1e-9) < m["min_ltv_cac"] * price_of_client):
        out.append(f"доход с клиента меньше {m['min_ltv_cac']} цен привлечения")
    if money_needed(a, path) > m["max_ask"]:
        out.append("нужно больше денег, чем есть")
    if npv(a, m["horizon_months"], m["discount_rate_year"], path) < 0:
        out.append("стоимость бизнеса ниже нуля")
    month = break_even(path)
    if month is None or month > m["max_break_even_months"]:
        out.append("поздно выходит в плюс или уходит обратно в минус")
    if sum(x["flow"] for x in path[-12:]) < profit:
        out.append("канал не даёт нужной прибыли в год")
    sold = sum(x["new"] for x in path)
    if customers is not None and (sold > customers or max(served_year(path), sold if a["churn"] == 1 else 0) > customers * m["max_market_share"]):
        out.append("нужно больше клиентов, чем можно взять на рынке")
    return out


def worsen(a, k):
    """Everything goes wrong at once by the factor k."""
    out = {n: a[n] * k if INPUTS[n][1] > 0 else a[n] / k for n in INPUTS}
    out["churn"], out["conversion"] = min(1.0, out["churn"]), min(1.0, out["conversion"])
    return out


def margin_of_safety(a, m, profit, customers=None):
    """How many times worse everything may get at once while the numbers still hold; below 1 they do not hold now."""
    holds = lambda i: not fails(worsen(a, i / 100), m, profit, customers)
    if holds(100):
        return next((i - 1 for i in range(101, 501) if not holds(i)), 500) / 100
    return next((i for i in range(99, 0, -1) if holds(i)), 0) / 100


def edges(value, low, high):
    """The ends of a triangle in which `low` and `high` are passed in one case out of ten each, as the plan means them."""
    left, right = value - low, high - value
    u, w = left, right
    for _ in range(80):
        u, w = (left + (0.1 * u * (u + w)) ** 0.5 if left else 0.0), (right + (0.1 * w * (u + w)) ** 0.5 if right else 0.0)
    return value - u, value + w


def quantile(values, q):
    s = sorted(values)
    return s[min(len(s) - 1, int(q * len(s)))]


def breaking_value(base, key, months, rate):
    """The value of one input at which NPV reaches zero while the others hold; None if it never does up to 1000x."""
    worse = INPUTS[key][1]
    good, bad = base[key], (0.0 if worse < 0 else (1.0 if key == "churn" else base[key] * 1000))
    if npv(base, months, rate) <= 0 or npv({**base, key: bad}, months, rate) > 0:
        return None
    for _ in range(60):
        mid = (good + bad) / 2
        good, bad = (mid, bad) if npv({**base, key: mid}, months, rate) > 0 else (good, mid)
    return good


def a_size(a, months):
    """The order of the money that moves, so the tolerance fits a dollar and a billion alike."""
    return a["launch_cost"] + months * (a["fixed_cost"] + a["contacts_month"] * (a["cost_contact"] + a["conversion"] * (a["cost_client"] + months * (a["price"] + a["variable_cost"])))) or 1.0


def collapse(values, horizon):
    """From the numbers of a plan, the steps of its funnel apart, to the inputs of the model."""
    a = {k: v for k, v in values.items() if k in INPUTS}
    a["conversion"] = 1.0
    for k, v in values.items():
        if k.startswith("step:"):
            a["conversion"] *= v
    if "flow" in values:  # so many people appear in the channel every month
        a["contacts_month"], a["audience"] = min(a["contacts_month"], values["flow"]), values["flow"] * horizon
    return a


def build(spec, m, profit, customers):
    """`spec`: every number of the plan with its value, worst and best. `customers`: how many of them can be reached."""
    months, rate = m["horizon_months"], m["discount_rate_year"]
    base = collapse({k: float(x["value"]) for k, x in spec.items()}, months)
    path = simulate(base, months)
    if abs(path[-1]["total"] - total_by_cohorts(base, months)) > 1e-9 * a_size(base, months):
        raise AssertionError("два независимых расчёта модели не сошлись")
    ends = {}
    for k, x in spec.items():
        lo, hi = edges(float(x["value"]), *sorted((float(x["worst"]), float(x["best"]))))
        ends[k] = (max(1e-6 if k == "churn" else 0.0, lo), min(1.0, hi) if k == "churn" or k.startswith("step:") else hi)
    rnd, paths, needs, values = random.Random(1), [], [], []
    for _ in range(m["monte_carlo_runs"]):
        one = {}
        for k, x in spec.items():
            lo, hi = ends[k]
            one[k] = lo if lo == hi else rnd.triangular(lo, hi, float(x["value"]))
        a = collapse(one, months)
        run = simulate(a, months)
        paths.append([x["total"] for x in run])
        needs.append(money_needed(a, run))
        values.append(npv(a, months, rate, run))
    margin, price_of_client = base["price"] - base["variable_cost"], cac(base)
    r = lambda x, n=6: None if x is None else float(f"{x:.{n}g}")
    return {
        "margin": r(margin),
        "conversion": r(base["conversion"]),
        "contacts_month": r(base["contacts_month"]),
        "new_clients": r(base["contacts_month"] * base["conversion"]),
        "cac": r(price_of_client),
        "ltv": r(margin / base["churn"]),
        "ltv_cac": r(margin / base["churn"] / price_of_client) if price_of_client else None,
        "payback_months": r(price_of_client / margin) if margin > 0 and price_of_client is not None else None,
        "break_even_month": break_even(path),
        "ask": r(quantile(needs, m["funding_confidence"])),
        "npv_base": r(npv(base, months, rate, path)),
        "npv_p10": r(quantile(values, 0.1)),
        "npv_p50": r(quantile(values, 0.5)),
        "npv_p90": r(quantile(values, 0.9)),
        "loss_probability": r(sum(v < 0 for v in values) / len(values)),
        "profit_year": r(sum(x["flow"] for x in path[-12:])),
        "clients_end": r(path[-1]["clients"]),
        "clients_year": r(served_year(path)),
        "safety": margin_of_safety(base, m, profit, customers),
        "path": {q: [r(quantile([p[t] for p in paths], x)) for t in range(months)] for q, x in (("p10", 0.1), ("p50", 0.5), ("p90", 0.9))},
        "breaking": {k: r(breaking_value(base, k, months, rate)) for k in INPUTS},
    }
