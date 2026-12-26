"""One financial model for every plan, so pitches can be compared. Two independent calculations must agree.

The formulas are the usual ones: a funnel for each sales channel, monthly cohorts of clients, NPV, LTV and CAC, the
profitability index and switching values. The thresholds and their sources are in config/rules.json.
"""
import math
import random

OWN = {  # name: (what it is, direction in which it gets worse); money is in the currency of the mandate
    "price_once": ("деньги с клиента один раз, в начале", -1),
    "cost_once": ("деньги на клиента один раз, в начале", 1),
    "price": ("деньги в месяц с клиента, который остался платить", -1),
    "variable_cost": ("деньги в месяц на такого клиента", 1),
    "stay": ("доля новых клиентов, которые платят каждый месяц", -1),
    "churn": ("доля таких клиентов, которая уходит за месяц", 1),
    "fixed_cost": ("деньги в месяц с начала продаж", 1),
    "launch_cost": ("деньги один раз, чтобы начать", 1),
    "launch_monthly": ("деньги в месяц до первых продаж", 1),
    "launch_months": ("месяцев до первых продаж", 1),
    "ramp_months": ("месяцев до полного темпа продаж", 1),
    "hours_once": ("часов своей работы на нового клиента", 1),
    "hours_client": ("часов своей работы в месяц на клиента, который платит каждый месяц", 1),
    "referral": ("новых клиентов, которых приводит один клиент", -1),
    "repeat": ("разовых заказов, которые тот же клиент делает после каждого заказа", -1),
    "back_months": ("за сколько месяцев приходят рекомендации и повторные заказы", 1),
}
HIRE = {"hour_cost": ("деньги за час нанятого человека, со взносами", 1)}  # only where the budget lets hire
RESOURCES = ("hours_month",)  # what the business has, not a guess about the world: nothing has to prove it, and no limit when it is left out
CHANNEL = {
    "audience": ("сколько людей или фирм есть в канале за весь срок плана", -1),
    "contacts_month": ("новых людей или фирм в канале в месяц, когда темп полный", -1),
    "conversion": ("доля контактов, которые заплатят", -1),
    "cost_contact": ("деньги за один контакт", 1),
    "cost_client": ("деньги за одну продажу: комиссия, подключение", 1),
    "hours_contact": ("часов своей работы на один контакт", 1),
}
INPUTS = {**OWN, **HIRE, **CHANNEL}
SHARES = {"stay", "churn", "conversion", "referral", "repeat"}
APART = {"referral", "repeat"}  # they add to the income instead of being a factor of all of it, so each has its own correction


def own(values):
    """The names of the numbers that are not of a channel: the cost of an hour is among them only where people are hired."""
    return [*OWN, *(k for k in HIRE if k in values)]


def ltv(a, months, rate_year):
    """What one new client leaves over the horizon, discounted, before the price of finding him.

    Where people are hired, every hour costs money here and in the price of finding him, own hours too: they run out,
    and each next client is served by somebody who is paid.
    """
    hour = a.get("hour_cost", 0)
    keep = (1 - a["churn"]) / (1 + rate_year) ** (1 / 12)
    kept = months if keep == 1 else (1 - keep**months) / (1 - keep)
    r = (1 + rate_year) ** (1 / 12)
    orders = sum(x / r**t for t, x in enumerate(echo(a["repeat"], lag(a), months))) if a["repeat"] else 1
    return (a["price_once"] - a["cost_once"] - a["hours_once"] * hour) * orders + a["stay"] * (a["price"] - a["variable_cost"] - a["hours_client"] * hour) * kept


def cac(ch, hour=0):
    return (ch["cost_contact"] + ch["hours_contact"] * hour) / ch["conversion"] + ch["cost_client"] if ch["conversion"] else None


def lag(a):
    return max(1, round(a["back_months"]))


def echo(share, n, months):
    """How many come in each month after one that came at the start, when each brings `share` more, spread over the next n months."""
    out = [1.0]
    for t in range(1, months):
        out.append(share / n * sum(out[max(0, t - n):t]))
    return out


def simulate(a, months):
    """Month by month: contacts, clients, hours of own work and the money accumulated from zero.

    `hours_month` is the constraint of the business, and the rest is subordinated to it: the clients it has are served
    first, then repeat orders and those who were recommended, and the hours that are left go to the channels in their
    order. Work that finds no free hour is turned away. With `hour_cost` nothing is turned away: people are hired for the
    hours over the own ones, and those hours are paid.
    """
    wait, hour, mine = round(a["launch_months"]), a.get("hour_cost"), a.get("hours_month", math.inf)
    left, clients, total, out = [ch["audience"] for ch in a["channels"]], 0.0, -a["launch_cost"], []
    n, came, orders = lag(a), [], []  # by month: new clients, and one-time orders of new and old ones
    per_client = a["hours_once"] + a["stay"] * a["hours_client"]
    for t in range(1, months + 1):
        pace, spent = min(1.0, max(0, t - wait) / max(1.0, a["ramp_months"])), 0.0
        clients *= 1 - a["churn"]
        free, busy = math.inf if hour is not None else mine - clients * a["hours_client"], False
        hours = clients * a["hours_client"]

        def taken(amount, each):
            """How much of this work the free hours of the month are enough for."""
            nonlocal free, busy, hours
            if amount * each > free:
                amount, busy = max(0.0, free) / each, True
            free, hours = free - amount * each, hours + amount * each
            return amount

        again = taken(a["repeat"] and a["repeat"] / n * sum(orders[-n:]), a["hours_once"])
        new = taken(a["referral"] and a["referral"] / n * sum(came[-n:]), per_client)
        for i, ch in enumerate(a["channels"]):
            contacts = taken(min(left[i], ch["contacts_month"] * pace), ch["hours_contact"] + ch["conversion"] * per_client)
            left[i] -= contacts
            won = contacts * ch["conversion"]
            new += won
            spent += contacts * ch["cost_contact"] + won * ch["cost_client"]
        came.append(new)
        orders.append(new + again)
        clients += new * a["stay"]
        flow = clients * (a["price"] - a["variable_cost"]) + (new + again) * (a["price_once"] - a["cost_once"]) - spent - (a["fixed_cost"] if t > wait else a["launch_monthly"])
        if hour is not None and hours > mine:
            flow, busy = flow - (hours - mine) * hour, True
        total += flow
        out.append({"new": new, "clients": clients, "flow": flow, "total": total, "hours": hours, "busy": busy})
    return out


def total_by_cohorts(a, months):
    """The second calculation, sharing no code with simulate(): a calendar of hours says how large every monthly cohort is, and the money is summed over the life of each."""
    margin, keep, n = a["price"] - a["variable_cost"], 1 - a["churn"], lag(a)
    wait, mine = round(a["launch_months"]), a.get("hours_month", math.inf)
    limit, hired = math.inf if "hour_cost" in a else mine, 0.0
    cohorts, orders, reached = [0.0] * months, [0.0] * months, [[0.0] * months for _ in a["channels"]]
    for t in range(months):
        spent = a["hours_client"] * sum(cohorts[s] * a["stay"] * keep ** (t - s) for s in range(t))
        recent = range(max(0, t - n), t)
        # every kind of work of this month in the order it is served: (whose, how much, hours of one, clients in one, orders in one)
        queue = [(None, sum(orders[s] for s in recent) * a["repeat"] / n, a["hours_once"], 0, 1)]
        queue.append((None, sum(cohorts[s] for s in recent) * a["referral"] / n, a["hours_once"] + a["hours_client"] * a["stay"], 1, 1))
        for i, ch in enumerate(a["channels"]):
            full = ch["contacts_month"] * min(1.0, max(0, t + 1 - wait) / max(1.0, a["ramp_months"]))
            once = ch["conversion"]
            queue.append((i, min(full, ch["audience"] - sum(reached[i][:t])), ch["hours_contact"] + once * (a["hours_once"] + a["hours_client"] * a["stay"]), once, once))
        for whose, amount, each, clients, sold in queue:
            done = amount if not each else min(amount, max(0.0, limit - spent) / each)
            spent += done * each
            cohorts[t] += done * clients
            orders[t] += done * sold
            if whose is not None:
                reached[whose][t] = done
        hired += max(0.0, spent - mine)
    lives = [months - t for t in range(months)]
    total = -a["launch_cost"] - hired * a.get("hour_cost", 0) - a["launch_monthly"] * min(wait, months) - a["fixed_cost"] * max(0, months - wait)
    total += (a["price_once"] - a["cost_once"]) * sum(orders)
    total += a["stay"] * margin * sum(size * (life if keep == 1 else (1 - keep**life) / (1 - keep)) for size, life in zip(cohorts, lives))
    return total - sum(sum(r) * (ch["cost_contact"] + ch["conversion"] * ch["cost_client"]) for r, ch in zip(reached, a["channels"]))


def npv(a, months, rate_year, path=None):
    r = (1 + rate_year) ** (1 / 12)
    return -a["launch_cost"] + sum(m["flow"] / r**t for t, m in enumerate(path or simulate(a, months), 1))


def money_needed(a, path):
    return max(0.0, a["launch_cost"], -min(m["total"] for m in path))


def break_even(path):
    """The first month after which no month loses money."""
    bad = max((t for t, m in enumerate(path, 1) if m["flow"] <= 0), default=0)
    return bad + 1 if bad < len(path) else None


def planned(a):
    """The same plan with as many clients as it hopes for: the market has to have all of them."""
    return {**a, **a.get("full", {}), "channels": [{**ch, "conversion": ch["conversion"] / ch.get("sure", 1)} for ch in a["channels"]]}


def fails(a, m, customers=None):
    """Every reason why these numbers do not make a business within the mandate. Nothing left: the numbers hold."""
    out = short(a, m, customers)
    if out and "hours_month" in a and "hour_cost" not in a and not short({k: v for k, v in a.items() if k != "hours_month"}, m, customers):
        return ["своих часов не хватает на столько клиентов, сколько нужно: " + "; ".join(out)]
    return out


def short(a, m, customers=None):
    months, rate, out = m["horizon_months"], m["discount_rate_year"], []
    path, value, full = simulate(a, months), ltv(a, months, rate), simulate(planned(a), months)
    if value <= 0:
        return ["клиент приносит меньше, чем стоит"]
    price = [cac(ch, a.get("hour_cost", 0)) for ch in a["channels"]]
    if any(x is None or value < m["min_ltv_cac"] * x for x in price):
        out.append(f"доход с клиента меньше {m['min_ltv_cac']} цен привлечения")
    if money_needed(a, path) > m["max_ask"]:
        out.append("нужно больше денег, чем есть")
    if npv(a, months, rate, path) < 0:
        out.append("стоимость бизнеса ниже нуля")
    if sum(x["flow"] for x in path[-12:]) < m.get("min_profit_year", 0):
        out.append("нет нужной прибыли в год")
    if customers is not None and sum(x["new"] for x in full) > customers * (1 + 1e-9):
        out.append("нужно больше клиентов, чем есть на рынке")
    return out


def edges(value, low, high, q):
    """The ends of a triangle in which `low` and `high` are passed with the chance `q` each."""
    left, right = value - low, high - value
    u, w = left, right
    for _ in range(80):
        u, w = (left + (q * u * (u + w)) ** 0.5 if left else 0.0), (right + (q * w * (u + w)) ** 0.5 if right else 0.0)
    return value - u, value + w


def quantile(values, q):
    s = sorted(values)
    return s[min(len(s) - 1, int(q * len(s)))]


def scaled(a, key, k):
    """The same plan with one number k times as large; a number of the channels changes in all of them."""
    top = 1.0 if key in SHARES else math.inf
    if key not in CHANNEL:
        return {**a, key: min(top, a[key] * k)}
    return {**a, "channels": [{**ch, key: min(top, ch[key] * k)} for ch in a["channels"]]}


def switching(a, key, holds):
    """How many times this number has to get worse for the plan to stop passing while the others stay; None: it never does."""
    base = [a[key]] if key not in CHANNEL else [ch[key] for ch in a["channels"]]
    good, bad = 1.0, 0.0 if INPUTS[key][1] < 0 else 1000.0
    if not any(base) or not holds(a) or holds(scaled(a, key, bad)):
        return None
    for _ in range(40):
        mid = (good + bad) / 2
        good, bad = (mid, bad) if holds(scaled(a, key, mid)) else (good, mid)
    return good


def a_size(a, months):
    """The order of the money that moves, so the tolerance fits a dollar and a billion alike."""
    hour = a.get("hour_cost", 0)
    client = a["price_once"] + a["cost_once"] + a["hours_once"] * hour + months * (a["price"] + a["variable_cost"] + a["hours_client"] * hour)
    return a["launch_cost"] + months * (a["launch_monthly"] + a["fixed_cost"] + sum(ch["contacts_month"] * (ch["cost_contact"] + ch["hours_contact"] * hour + ch["conversion"] * (ch["cost_client"] + client)) for ch in a["channels"])) or 1.0


def collapse(values, horizon):
    """From the flat numbers of a plan (`0:step:name` is a step of the first channel) to the inputs of the model."""
    a, channels = {k: values[k] for k in (*own(values), *RESOURCES) if k in OWN or k in values}, {}
    for k, v in values.items():
        if ":" in k:
            i, name = k.split(":", 1)
            channels.setdefault(int(i), {})[name] = v
    a["channels"] = []
    for i in sorted(channels):
        c = channels[i]
        ch = {k: c[k] for k in CHANNEL if k != "conversion"}
        ch["conversion"] = math.prod(v for k, v in c.items() if k.startswith("step:"))
        if c.get("monthly"):  # so many people appear in the channel every month
            ch["contacts_month"], ch["audience"] = min(ch["contacts_month"], ch["audience"]), ch["audience"] * horizon
        a["channels"].append(ch)
    return a


def direction(name):
    last = name.split(":", 1)[-1]
    return -1 if last.startswith("step:") else INPUTS[last][1]


def corrected(a, grades, m):
    """Optimism bias: costs, times and hours grow by the grade of their own source, and the income shrinks by the worst
    grade among everything it is made of. The income is one product, so the guidance corrects it once: the price by the
    grade of the price, and what is left of the correction by the number of buyers.
    """
    share = lambda k: m["grade_correction"][grades[k] - 1] if grades.get(k) else 0
    out = {k: v * (1 + share(k)) if INPUTS[k][1] > 0 and k != "churn" else v for k, v in a.items() if k in OWN or k in HIRE}
    out.update({k: a[k] for k in RESOURCES if k in a})
    if share("launch_months"):
        out["launch_months"] = math.ceil(out["launch_months"] - 1e-9)  # a month that has begun is paid
    out["full"] = {k: a[k] for k in APART}
    out.update({k: a[k] * (1 - share(k)) for k in APART})
    less = 1 - max([share(k) for k in ("price_once", "price")])
    sure = min(1.0, (1 - max([share(k) for k in grades if gain(k)], default=0)) / less)
    out["price_once"], out["price"] = out["price_once"] * less, out["price"] * less
    out["channels"] = [{k: v * (1 + share(f"{i}:{k}")) if CHANNEL[k][1] > 0 else v for k, v in ch.items()} for i, ch in enumerate(a["channels"])]
    for ch in out["channels"]:
        ch["conversion"], ch["sure"] = ch["conversion"] * sure, sure
    return out


def gain(name):
    """Is this one of the numbers the income is made of?"""
    return name == "churn" or name not in (*APART, *RESOURCES) and not name.endswith(":monthly") and direction(name) < 0


def scenarios(spec, m, change=lambda a: a, raw=False):
    """Monte Carlo: the plans that come out when every number moves inside the error of its source."""
    ends = {}
    for k, x in spec.items():
        v, e = float(x["value"]), m["grade_error"][x["grade"] - 1] if x.get("grade") else 0
        named = [float(x[n]) for n in ("worst", "best") if n in x]
        lo, hi = edges(v, min([v * (1 - e), *named]), max([v * (1 + e), *named]), m["bounds_percentile"])
        share = k in SHARES or ":step:" in k
        ends[k] = max(0.0, lo), min(1.0, hi) if share else hi
    grades, rnd = {} if raw else {k: x.get("grade") for k, x in spec.items()}, random.Random(1)
    for _ in range(m["monte_carlo_runs"]):
        one = {k: lo if lo == hi else rnd.triangular(lo, hi, float(spec[k]["value"])) for k, (lo, hi) in ends.items()}
        yield change(corrected(collapse(one, m["horizon_months"]), grades, m))


def ask(spec, m, change=lambda a: a, raw=False):
    """The money that is enough in as many scenarios as the rules want."""
    return quantile([money_needed(a, simulate(a, m["horizon_months"])) for a in scenarios(spec, m, change, raw)], m["funding_confidence"])


def build(spec, m, customers=None):
    """`spec`: every number of the plan by its flat name: value, grade of its source, and bounds if they are wider."""
    months, rate = m["horizon_months"], m["discount_rate_year"]
    base = corrected(collapse({k: float(x["value"]) for k, x in spec.items()}, months), {k: x.get("grade") for k, x in spec.items()}, m)
    path = simulate(base, months)
    if abs(path[-1]["total"] - total_by_cohorts(base, months)) > 1e-9 * a_size(base, months):
        raise AssertionError("два независимых расчёта модели не сошлись")
    paths, needs, values = [], [], []
    for a in scenarios(spec, m):
        run = simulate(a, months)
        paths.append([x["total"] for x in run])
        needs.append(money_needed(a, run))
        values.append(npv(a, months, rate, run))
    r = lambda x, n=6: None if x is None else float(f"{x:.{n}g}")
    value, worth, money = ltv(base, months, rate), npv(base, months, rate, path), quantile(needs, m["funding_confidence"])
    contacts, won = sum(ch["contacts_month"] for ch in base["channels"]), sum(ch["contacts_month"] * ch["conversion"] for ch in base["channels"])
    price_of_client = sum(ch["contacts_month"] * (ch["cost_contact"] + ch["hours_contact"] * base.get("hour_cost", 0) + ch["conversion"] * ch["cost_client"]) for ch in base["channels"]) / won if won else None
    return {
        "margin": r(base["price"] - base["variable_cost"]),
        "margin_once": r(base["price_once"] - base["cost_once"]),
        "conversion": r(won / contacts) if contacts else None,
        "contacts_month": r(contacts),
        "new_clients": r(won),
        "cac": r(price_of_client),
        "ltv": r(value),
        "ltv_cac": r(value / price_of_client) if price_of_client else None,
        "break_even_month": break_even(path),
        "ask": r(money),
        "npv_base": r(worth),
        "npv_p10": r(quantile(values, 0.1)),
        "npv_p50": r(quantile(values, 0.5)),
        "npv_p90": r(quantile(values, 0.9)),
        "index": r(worth / money) if money else None,
        "loss_probability": r(sum(v < 0 for v in values) / len(values)),
        "profit_year": r(sum(x["flow"] for x in path[-12:])),
        "clients_all": r(sum(x["new"] for x in path)),
        "clients_end": r(path[-1]["clients"]),
        "hours_most": r(max(x["hours"] for x in path)),
        "hours_full_month": next((t for t, x in enumerate(path, 1) if x["busy"]), None),  # from here on work is turned away, or people are hired for it
        "path": {q: [r(quantile([p[t] for p in paths], x)) for t in range(months)] for q, x in (("p10", 0.1), ("p50", 0.5), ("p90", 0.9))},
        "switching": {k: r(switching(base, k, lambda a: not fails(a, m, customers))) for k in (*own(base), *CHANNEL)},
    }
