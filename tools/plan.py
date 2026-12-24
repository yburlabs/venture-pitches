"""Checks a plan, decides its gates by calculation and draws its pitch.

  python3 tools/plan.py check [plans/<slug> ...] [--online]   every rule; --online also finds each quote at its source
  python3 tools/plan.py status plans/<slug>                   the stage and the gate decisions, as JSON
  python3 tools/plan.py need <profile> <costs a month>       how much any business must sell to pass on this budget
  python3 tools/plan.py rank plans/<slug>                     the ideas of longlist.json and the channels, the strongest first
  python3 tools/plan.py model plans/<slug>                    writes model.json
  python3 tools/plan.py audit plans/<slug>                    writes the empty rows of audit.json, keeps the ones still valid
  python3 tools/plan.py pitch plans/<slug>                    writes pitch.svg
  python3 tools/plan.py gallery                               writes PITCHES.md (CI does it on main, never a plan)
"go": the numbers hold. "kill": they do not. "unproven": they hold only on numbers without a source.
All three are good results and pass the check. Only a broken rule fails it.
"""
import concurrent.futures
import copy
import datetime
import hashlib
import html
import json
import os
import pathlib
import re
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib

import model
import pitch

HOME = pathlib.Path(__file__).resolve().parent.parent
# CI runs the rules of the main branch on the plans of a pull request: PLANS_ROOT names the pull request's folder.
ROOT = pathlib.Path(os.environ.get("PLANS_ROOT") or HOME)
RULES = json.loads((HOME / "config/rules.json").read_text())
# One file per budget. A plan names its own, so a new budget never changes an old decision.
MANDATES = {f.stem: json.loads(f.read_text()) for f in (HOME / "config/mandates").glob("*.json")}
STAGES = {  # the cheap checks that can stop an idea come first
    "idea": ["idea.json", "longlist.json", "claims/ideas.json"],
    "market": ["market.json", "claims/market.json", "gtm.json", "claims/gtm.json"],
    "rivals": ["competitors.json", "claims/competitors.json", "customers.json", "claims/customers.json"],
    "finance": ["assumptions.json", "risks.json", "model.json", "claims/finance.json"],
    "audit": ["audit.json"],
    "committee": ["committee.json", "claims/committee.json", "pitch.json", "pitch.svg"],
}
TOGETHER = {"market", "rivals"}  # two scopes work side by side
ROLES = {"клиент", "конкурент", "продавец", "финансист", "юрист"}
CHANNEL = ["audience", "contacts_month", "cost_contact", "cost_client"]
MEASURED = {"price", "churn", "audience", "cost_contact"}  # numbers of the market, never exact; the steps of the funnel too
VERDICTS = {"go": "Сходится", "kill": "Не сходится", "unproven": "Не доказано", "return": "Возврат фактов", "redo": "Проверить заново"}


def wanted_profit(m):
    """Enough to live on, when the mandate says so, and to return the whole budget in time."""
    return max(m.get("min_profit_year", 0), m["max_ask"] * 12 / m["max_payback_months"])


class Plan:
    def __init__(self, path):
        self.dir, self.errors, self.data = pathlib.Path(path).resolve(), [], {}
        for f in self.dir.rglob("*.json"):
            try:
                self.data[f.relative_to(self.dir).as_posix()] = json.loads(f.read_text())
            except ValueError as e:
                self.err(f"{f.name}: не читается JSON: {e}")
        name = self.get("idea.json").get("mandate")
        if name not in MANDATES and self.data:
            self.err(f"idea: mandate должен называть профиль из config/mandates: {', '.join(sorted(MANDATES))}")
        self.m = {**RULES, **MANDATES.get(name, next(iter(MANDATES.values())))}
        self.profit = wanted_profit(self.m)
        self.claims, self.file = {}, {}
        for name in sorted(n for n in self.data if n.startswith("claims/")):
            for c in self.data[name]:
                if c.get("id") in self.claims:
                    self.err(f"факт {c.get('id')} описан дважды")
                self.claims[c.get("id")] = c
                self.file[c.get("id")] = name

    def err(self, text):
        self.errors.append(text)

    def get(self, name):
        return self.data.get(name, {})

    def has(self, stage):
        return all((self.dir / f).exists() for f in STAGES[stage])

    def upto(self, stage):
        """The plan as it stood at that stage: later numbers do not change an earlier decision."""
        names = list(STAGES)
        seen = {f for s in names[: names.index(stage) + 1] for f in STAGES[s]}
        view = copy.copy(self)
        view.data = {k: v for k, v in self.data.items() if k in seen}
        return view

    def stage(self):
        done = [s for s in STAGES if self.has(s)]
        return done[-1] if done else None

    def need(self, where, obj, *keys):
        ok = True
        for k in keys:
            if not isinstance(obj, dict) or obj.get(k) in (None, "", [], {}):
                self.err(f"{where}: пустое поле {k}")
                ok = False
        return ok

    def known(self, where, ids):
        for i in ids or []:
            if i not in self.claims:
                self.err(f"{where}: нет факта {i}")

    def value(self, where, cid):
        c = self.claims.get(cid)
        if c is None or not isinstance(c.get("value"), (int, float)):
            self.err(f"{where}: у факта {cid} нет числа value")
            return None
        return float(c["value"])

    def text(self, raw):
        """Puts numbers in place of {c:claim}, {a:assumption} and {m:model field}."""
        def sub(m):
            kind, key = m.group(1), m.group(2)
            v = {"c": lambda: self.claims[key]["value"], "a": lambda: spec(self)[key]["value"], "m": lambda: self.get("model.json")[key]}[kind]()
            return pitch.num(v)
        try:
            return re.sub(r"\{([cam]):([\w-]+)\}", sub, raw)
        except (KeyError, TypeError):
            self.err(f"неизвестная ссылка на число: {raw}")
            return raw

    def shown(self, where, raw, room, lines=1, size=14, bold=False, names=False):
        """Text of the screen is checked in the stage that writes it: later scopes may not touch the file."""
        if not names:
            self.no_digits(where, str(raw))
        c = pitch.Canvas()
        c.text(0, 0, self.text(str(raw)), size, bold, room, lines=lines)
        for x in c.bad:
            self.err(f"{where}: {x}")

    def no_digits(self, where, obj):
        """A number on the pitch comes only from a claim, an assumption or the model."""
        if isinstance(obj, str):
            if re.search(r"\d", re.sub(r"\{[cam]:[\w-]+\}", "", obj)):
                self.err(f"{where}: число вписано руками, нужна ссылка {{c:}}, {{a:}} или {{m:}}: {obj}")
            self.text(obj)
        elif isinstance(obj, dict):
            for k, v in obj.items():
                self.no_digits(f"{where}.{k}", v)
        elif isinstance(obj, list):
            for i, v in enumerate(obj):
                self.no_digits(f"{where}[{i}]", v)


def digits(s):
    return re.sub(r"(?<=\d)[\s\u00a0\u202f,.'’](?=\d{3}(?!\d))", "", s)


def host(url):
    """The site: stats.gov.uk and tax.gov.uk are two, www.a.com and blog.a.com are one."""
    parts = urllib.parse.urlparse(url).netloc.lower().split(".")
    shared = len(parts) > 2 and len(parts[-1]) == 2 and parts[-2] in ("co", "com", "gov", "gob", "gouv", "org", "ac", "net", "edu")
    return ".".join(parts[-3 if shared else -2:])


def stamp(x):
    """A short print of what was audited: change the fact or the number, and the audit of it no longer counts."""
    return hashlib.sha256(json.dumps(x, ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:10]


def check_claims(p):
    today, old = datetime.date.today(), proven_before(p)
    for cid, c in p.claims.items():
        w = f"факт {cid}"
        if not p.need(w, c, "id", "text", "quote", "url", "publisher", "published"):
            continue
        if not c["url"].startswith("https://") and not c["url"].startswith("http://"):
            p.err(f"{w}: url не ссылка")
        if not 15 <= len(c["quote"]) <= 300:
            p.err(f"{w}: цитата должна быть от 15 до 300 знаков")
        if "value" in c:
            found = [float(x.replace(",", ".")) for x in re.findall(r"\d+(?:[.,]\d+)?", c["quote"] + " | " + digits(c["quote"]))]  # 1.250 is read both ways
            scale = float(c.get("scale", 1))
            if not isinstance(c["value"], (int, float)) or not any(abs(x * scale - c["value"]) < 1e-6 * max(1, abs(c["value"])) for x in found):
                p.err(f"{w}: числа {c['value']} нет в цитате (scale={scale:g})")
        try:
            y, m = map(int, c["published"].split("-")[:2])
            age = (today.year - y) * 12 + today.month - m
            if c not in old and (age < 0 or age > p.m["max_claim_age_months"] and not c.get("why_old")):
                p.err(f"{w}: дата {c['published']} вне срока; для старого источника нужно why_old")
        except ValueError:
            p.err(f"{w}: published в виде ГГГГ-ММ")
        if c.get("critical"):
            other = p.claims.get(c.get("confirmed_by"))
            if other is None or other is c or host(other.get("url", "")) == host(c["url"]) or other.get("publisher") == c["publisher"]:
                p.err(f"{w}: важный факт должен подтверждать факт другого издателя (confirmed_by)")


def chosen(p):
    """The row of longlist.json that became the idea."""
    name = p.get("idea.json").get("chosen")
    return next((x for x in p.get("longlist.json").get("ideas") or [] if x.get("title") == name), {})


def screen(row):
    return {k: float(row["numbers"][k]) for k in model.INPUTS}


def ranked(rows, safety):
    """[(margin of safety, row)], the strongest first; a row with `out` is left aside with its reason."""
    return sorted(((safety(x), x) for x in rows if not x.get("out")), key=lambda t: -t[0])


def idea_safety(p):
    return lambda x: model.margin_of_safety(screen(x), p.m, p.profit, float(x["numbers"]["customers"]))


INCOME = ("разовая продажа", "подписка", "услуга", "комиссия", "аренда", "реклама")


def check_variety(p, rows):
    """Thirty goods sold one way are one idea: they all fall together."""
    if p.get("longlist.json") in base_files(p, "longlist.json"):
        return  # merged before, by the rules of that day
    for key, word, least in (("channel", "каналов", p.m["min_idea_channels"]), ("income", "способов заработка", p.m["min_incomes"])):
        names = [str(x.get(key) or "").strip().lower() for x in rows]
        top = max(set(names), key=names.count)
        if "" in names:
            p.err(f"longlist: у каждой идеи нужно поле {key}")
        elif len(set(names)) < least:
            p.err(f"longlist: нужно не меньше {least} разных {word} ({key}), есть {len(set(names))}")
        elif names.count(top) > len(rows) * p.m["max_same_share"]:
            p.err(f"longlist: «{top}» у {names.count(top)} идей из {len(rows)}, а можно не больше чем у {p.m['max_same_share']:.0%} ({key})")
        if key == "income" and set(names) - {*INCOME, ""}:
            p.err(f"longlist.income: одно из {', '.join(INCOME)}")


def check_idea(p):
    d, rows = p.get("idea.json"), p.get("longlist.json").get("ideas") or []
    p.need("idea", d, "mandate", "title", "chosen", "customer", "problem", "today", "solution", "why_now", "spend_claims", "customers_claim", "method", "why")
    p.known("idea", d.get("spend_claims"))
    if len(rows) < p.m["min_ideas"]:
        p.err(f"longlist: нужно не меньше {p.m['min_ideas']} идей, есть {len(rows)}")
    if len({x.get("title") for x in rows}) != len(rows):
        p.err("longlist: названия идей повторяются")
    if len({x.get("angle") for x in rows}) < p.m["min_angles"]:
        p.err(f"longlist: нужно не меньше {p.m['min_angles']} разных углов поиска (angle)")
    if rows:
        check_variety(p, rows)
    for x in rows:
        p.need(f"longlist {x.get('title')}", x, "title", "angle", "client", "pays_now", "numbers")
        n = x.get("numbers") or {}
        bad = [k for k in (*model.INPUTS, "customers") if not isinstance(n.get(k), (int, float)) or n[k] < 0]
        if bad:
            p.err(f"longlist {x.get('title')}: нужны числа от нуля: {', '.join(bad)}")
        elif not 0 < n["churn"] <= 1 or not n["conversion"] <= 1:
            p.err(f"longlist {x.get('title')}: churn больше 0 и не больше 1, conversion не больше 1")
    if p.errors:
        return
    row = chosen(p)
    if not row:
        p.err("idea.chosen: такой идеи нет в longlist")
        return
    if row.get("out"):
        p.err("idea.chosen: выбрана идея, отложенная по причине out")
        return
    if p.value("idea.customers_claim", d["customers_claim"]) != row["numbers"]["customers"]:
        p.err("idea: customers в longlist должно равняться числу факта customers_claim")
    if not p.claims.get(d["customers_claim"], {}).get("critical"):
        p.err("idea.customers_claim: число клиентов — важный факт, нужен critical и второе подтверждение")
    best, first = ranked(rows, idea_safety(p))[0]
    if idea_safety(p)(row) < best:
        p.err(f"idea.chosen: у идеи «{first['title']}» запас прочности больше ({best:g}). Возьми её или напиши в out, почему она не годится")


def check_source(p, where, x):
    """A sourced number is a sum of facts, each times a factor, so the way from the quote to the number is seen."""
    parts = x.get("from")
    if bool(parts) == bool(x.get("untested")):
        p.err(f"{where}: нужен либо from с фактами, либо честная пометка untested: true")
    if not parts:
        return
    total = 0.0
    for t in parts:
        c = p.claims.get(t.get("claim"), {})
        if not isinstance(c.get("value"), (int, float)) or not isinstance(t.get("factor"), (int, float)):
            p.err(f"{where}: в from нужен claim с числом value и factor: {t.get('claim')}")
            return
        total += c["value"] * t["factor"]
    if abs(total - x["value"]) > 0.01 * abs(x["value"]):
        p.err(f"{where}: из фактов выходит {pitch.num(total)}, а в плане {pitch.num(x['value'])}")


def check_number(p, where, x, worse, measured=False):
    """One number of the plan: its value, how bad and how good it can be, and where it comes from."""
    if any(not isinstance(x.get(f), (int, float)) or x[f] < 0 for f in ("value", "worst", "best")) or not x.get("why"):
        p.err(f"{where}: нужны value, worst, best от нуля и why")
        return
    if (x["worst"] - x["value"]) * worse < 0 or (x["best"] - x["value"]) * worse > 0:
        p.err(f"{where}: worst должен быть хуже value, best лучше")
    check_source(p, where, x)
    price = spec(p)["price"]["value"]
    k = p.m["untested_spread"] if x.get("untested") else p.m["measured_spread"] if measured else 1
    top = 1 if where.endswith("churn") else float("inf")
    far = min(top, x["value"] * k) if worse > 0 else x["value"] / k
    if (x["worst"] - far) * worse < -1e-9 * max(1e-9, abs(far)):
        p.err(f"{where}: worst должен быть хуже value хотя бы в {k:g} раза ({'нет источника' if x.get('untested') else 'рыночное число не бывает точным'})")
    if x.get("untested") and worse > 0 and x["value"] == 0:
        least = {"launch_months": 1, "ramp_months": 1, "cost_client": 0.1 * price, "cost_contact": 0.001 * price}.get(where.split(".")[-1])
        if least is None:
            p.err(f"{where}: расход не бывает нулём без источника")
        elif x["worst"] < least * (1 - 1e-9):
            p.err(f"{where}: ноль без источника не доказан, поставь worst не меньше {pitch.num(least)}")


def channel_spec(ch):
    """The numbers of one channel for the model: the steps of the funnel stay apart."""
    out = {k: ch[k] for k in CHANNEL}
    if ch["audience"].get("per") == "month":
        out["flow"] = out["audience"]
    return {**out, **{f"step:{s['name']}": s for s in ch["steps"]}}


def main_channel(p):
    g = p.get("gtm.json")
    return next((c for c in g.get("channels") or [] if c.get("name") == g.get("main")), None)


def spec(p):
    """Every number of the plan with its spread. What no scope has worked out yet comes from the longlist."""
    row = screen(chosen(p))
    out = {k: {"value": v, "worst": v, "best": v} for k, v in row.items()}
    if p.get("assumptions.json"):
        out.update({k: p.get("assumptions.json")[k] for k in model.OWN})
    ch = main_channel(p)
    if ch:
        out.pop("conversion")
        out.update(channel_spec(ch))
    else:
        out["step:conversion"] = out.pop("conversion")
    return out


def direction(name):
    return -1 if name == "flow" or name.startswith("step:") else model.INPUTS[name][1]


def numbers(p, doubt=(), **change):
    """The inputs of the model; the names in `doubt` stand at their worst."""
    a = model.collapse({k: float(x["worst" if k in doubt else "value"]) for k, x in spec(p).items()}, p.m["horizon_months"])
    return {**a, **change}


def untested(p):
    return [k for k, x in spec(p).items() if x.get("untested") and k != "flow"]


def with_flow(names):
    return [*names, "flow"] if "audience" in names else list(names)


def market_sizes(p):
    """How many clients the plan may count on: `high` as the scope says, `low` as it is proven."""
    m, i = p.get("market.json"), p.get("idea.json")
    if not m:
        n = p.value("idea", i.get("customers_claim"))
        return {"customers": n, "reachable": n, "high": n, "low": n, "cross": None}
    n, reach, x = p.value("market", m["customers_claim"]), m["reachable_share"], m.get("cross_check")
    price, once = spec(p)["price"]["value"], spec(p)["churn"]["value"] == 1
    cross = p.value("market.cross_check", x["claim"]) * x["factor"] if x else None
    if x and x["kind"] == "spend":  # so many clients at our price would spend as much as the segment spends now
        cross /= price * (1 if once else 12)
    sure = reach["value"] / (p.m["untested_spread"] if reach.get("untested") else 1)
    return {"customers": n, "reachable": n * reach["value"], "high": n * reach["value"], "low": min(n, cross or 0) * sure, "cross": cross}


def missing(p, low, high):
    """The numbers without a source that the decision hangs on, with the scope that has to find them."""
    names, out = untested(p), []
    fails = lambda doubt, customers: model.fails(numbers(p, with_flow(doubt)), p.m, p.profit, customers)
    m = p.get("market.json")
    if m and fails([], low):
        out += [] if m.get("cross_check") else ["market: независимая вторая оценка числа клиентов"]
        out += ["market: доля доступных клиентов"] if m["reachable_share"].get("untested") else []
        out = out or ["market: по меньшей из двух оценок клиентов не хватает"]
    alone = [k for k in names if fails([k], high)]
    for k in alone or (names if fails(names, high) else []):
        out.append(f"{'finance' if k in model.OWN else 'go-to-market'}: {k.removeprefix('step:')}")
    return out or ["вместе числа без источника не выдерживают: " + ", ".join(k.removeprefix("step:") for k in names)]


def prove(p):
    """The decision by the numbers as they stand in the plan now."""
    s = market_sizes(p)
    bad = model.fails(numbers(p), p.m, p.profit, s["high"])
    if bad:
        return {"decision": "kill", "why": "; ".join(bad)}
    bad = model.fails(numbers(p, with_flow(untested(p))), p.m, p.profit, s["low"])
    if bad:
        return {"decision": "unproven", "why": "без источников не держится: " + "; ".join(bad), "missing": missing(p, s["low"], s["high"])}
    return {"decision": "go", "why": f"числа держатся, запас прочности {pitch.num(model.margin_of_safety(numbers(p), p.m, p.profit, s['high']))}"}


def anchors(p):
    """What clients already pay for the same job, in the money of the mandate a month, one per site."""
    out = {}
    for x in p.get("customers.json").get("price_anchors") or []:
        c = p.claims[x["claim"]]
        out[host(c["url"])] = max(out.get(host(c["url"]), 0), c["value"] * x["factor"])
    return sorted(out.values(), reverse=True)


def price_proof(p):
    price, a, need = spec(p)["price"]["value"], anchors(p), p.m["min_price_anchors"]
    n = sum(v >= price * (1 - 1e-9) for v in a)
    if n >= need:
        return {"decision": "go", "why": f"столько или больше уже платят, источников: {n}"}
    return {"decision": "unproven", "why": f"цену {pitch.num(price)} подтверждают {n} из {need} источников", "missing": ["customers: сколько клиенты уже платят за то же дело"]}


def check_market(p):
    """Two scopes work side by side, so each file is checked as soon as it is there."""
    m = p.get("market.json")
    if "market.json" in p.data and p.need("market", m, "segment", "customers_claim", "reachable_share", "drivers"):
        r = m["reachable_share"]
        if p.need("market.reachable_share", r, "value", "why") and not 0 < r["value"] <= 1:
            p.err("market.reachable_share: доля от 0 до 1")
        check_source(p, "market.reachable_share", r)
        first = p.claims.get(m["customers_claim"], {})
        if not first.get("critical"):
            p.err("market.customers_claim: размер рынка — важный факт, нужен critical и второе подтверждение")
        for d in m["drivers"]:
            p.need("market.drivers", d, "text", "claims")
            p.known("market.drivers", d.get("claims"))
        x = m.get("cross_check")
        if x and p.need("market.cross_check", x, "kind", "claim", "factor", "why"):
            c = p.claims.get(x["claim"], {})
            if not isinstance(x["factor"], (int, float)) or x["factor"] <= 0:
                p.err("market.cross_check.factor: число больше нуля")
            if x["kind"] not in ("customers", "spend"):
                p.err("market.cross_check.kind: customers или spend")
            if not c or x["claim"] in (m["customers_claim"], first.get("confirmed_by")) or host(c["url"]) == host(first.get("url", "")):
                p.err("market.cross_check: нужен другой факт с другого сайта, а не подтверждение первого")
            elif not p.errors:
                s = market_sizes(p)
                ratio = max(s["cross"], s["customers"]) / max(1e-9, min(s["cross"], s["customers"]))
                if ratio > p.m["max_market_estimates_ratio"] and not x.get("why_apart"):
                    p.err(f"market.cross_check: оценки расходятся в {pitch.num(ratio)} раза. Сравни одинаковое с одинаковым или объясни в why_apart")
        elif not x and not m.get("cross_missing"):
            p.err("market: нужен cross_check или cross_missing: где искали вторую оценку и чего нет")
    g = p.get("gtm.json")
    if "gtm.json" in p.data and p.need("gtm", g, "buyer", "channels", "main", "hours_month", "mvp", "team", "milestones"):
        if len(g["channels"]) < p.m["min_channels"]:
            p.err(f"gtm: сравни не меньше {p.m['min_channels']} каналов")
        for c in g["channels"]:
            check_channel(p, c, g["hours_month"])
        if not main_channel(p) or main_channel(p).get("out"):
            p.err("gtm.main: назови канал из channels, не отложенный по причине out")
        if not p.errors:
            best, first = ranked(g["channels"], channel_safety(p))[0]
            if channel_safety(p)(main_channel(p)) < best:
                p.err(f"gtm.main: у канала «{first['name']}» запас прочности больше ({best:g}). Возьми его или напиши в out, почему он не годится")
        if abs(sum(x.get("share", 0) for x in g["milestones"]) - 1) > 1e-6:
            p.err("gtm: доли денег по вехам в сумме не дают 1")
        for x in g["milestones"]:
            p.need("gtm.milestones", x, "month", "goal", "share", "stop")
            p.shown("gtm.milestones.goal", x.get("goal"), 268, 2)
        p.shown("gtm.main", f"Канал: {g['main']}", 440, bold=True, names=True)


def channel_safety(p):
    """A channel is judged on its numbers without a source at their worst, with the price and costs of the idea."""
    row, h = screen(chosen(p)), p.m["horizon_months"]
    own = {k: row[k] for k in model.OWN}

    def safety(ch):
        s = channel_spec(ch)
        a = model.collapse({**own, **{k: float(x["worst" if x.get("untested") else "value"]) for k, x in s.items()}}, h)
        return model.margin_of_safety(a, p.m, p.profit)
    return safety


def check_channel(p, c, hours):
    w = f"gtm канал {c.get('name')}"
    if not p.need(w, c, "name", *CHANNEL, "steps") or not isinstance(c.get("hours_contact"), (int, float)):
        p.err(f"{w}: нужны все числа воронки и hours_contact")
        return
    for k in CHANNEL:
        check_number(p, f"{w}.{k}", c[k], model.INPUTS[k][1], k in MEASURED)
    if c["audience"].get("per") not in ("total", "month"):
        p.err(f"{w}.audience: per должно быть total (всего) или month (столько появляется в месяц)")
    if len({s.get("name") for s in c["steps"]}) != len(c["steps"]):
        p.err(f"{w}: названия шагов повторяются")
    for s in c["steps"]:
        check_number(p, f"{w}, шаг {s.get('name')}", s, -1, True)
        if s.get("best", 0) > 1:
            p.err(f"{w}, шаг {s.get('name')}: доля не больше 1")
    if c["contacts_month"].get("value", 0) * c["hours_contact"] > hours.get("value", 0) + 1e-9:
        p.err(f"{w}: на столько контактов не хватает часов (hours_contact, hours_month)")


def check_rivals(p):
    c = p.get("competitors.json")
    if "competitors.json" in p.data and p.need("competitors", c, "criteria", "us", "rows", "difference", "why_hard_to_copy"):
        if len(c["criteria"]) != 3 or len(c["us"]) != 3:
            p.err("competitors: ровно три критерия")
        kinds = {r.get("kind") for r in c["rows"]}
        if len(c["rows"]) < 4 or not {"direct", "substitute", "nothing"} <= kinds:
            p.err("competitors: не меньше четырёх строк, среди них direct, substitute и nothing")
        for r in c["rows"]:
            p.need(f"competitors {r.get('name')}", r, "name", "kind", "scores", "claims")
            p.known(f"competitors {r.get('name')}", r.get("claims"))
            if len(r.get("scores") or []) != 3:
                p.err(f"competitors {r.get('name')}: три оценки")
            p.shown("competitors.name", r.get("name"), 165, bold=True, names=True)
        for s in c["criteria"]:
            p.shown("competitors.criteria", s, 88, size=13)
        for row, bold in ((c["us"], True), *((r.get("scores") or [], False) for r in c["rows"])):
            for s in row:
                p.shown("competitors.scores", s, 88, bold=bold)
    k = p.get("customers.json")
    if "customers.json" in p.data and p.need("customers", k, "jobs", "triggers", "reasons_not_to_buy", "price_anchors"):
        for x in k["price_anchors"]:
            if p.need("customers.price_anchors", x, "claim", "factor", "why"):
                if not isinstance(x["factor"], (int, float)) or x["factor"] <= 0:
                    p.err("customers.price_anchors.factor: число больше нуля")
                p.value("customers.price_anchors", x["claim"])


def check_finance(p):
    a = p.get("assumptions.json")
    if set(a) != set(model.OWN):
        p.err(f"assumptions: нужны ровно {', '.join(model.OWN)}. Числа канала программа берёт из gtm.json")
        return
    for k in model.OWN:
        check_number(p, f"assumptions.{k}", a[k], model.INPUTS[k][1], k in MEASURED)
    if a["churn"]["worst"] > 1 or a["churn"]["best"] <= 0:
        p.err("assumptions: отток больше 0 и не больше 1 (1: разовая покупка)")
    if p.errors:
        return
    if p.get("model.json") != build(p):
        p.err("model.json не совпал с пересчётом: запусти tools/plan.py model")
    r = p.get("risks.json")
    if len(r) != 5:
        p.err("risks: ровно пять рисков")
    for x in r:
        if p.need("risks", x, "name", "input", "stressed", "stop_rule", "response") and x["input"] not in model.INPUTS:
            p.err(f"risks: нет числа {x['input']}")
        p.shown("risks.name", x.get("name"), 165, 2, bold=True, names=True)
        p.shown("risks.stop_rule", x.get("stop_rule"), 268, 2)


def build(p):
    return model.build(spec(p), p.m, p.profit, market_sizes(p)["high"])


def audited(p):
    """{id: what is audited}: every fact, and every step from a fact to a number of the plan."""
    out = {cid: c for cid, c in p.claims.items() if p.file[cid] != "claims/committee.json"}
    out.update({f"число {k.removeprefix('step:')}": x for k, x in spec(p).items() if x.get("from") and k != "flow"})
    m = p.get("market.json")
    if m.get("reachable_share", {}).get("from"):
        out["число reachable_share"] = m["reachable_share"]
    if m.get("cross_check"):
        out["число cross_check"] = m["cross_check"]
    out.update({f"цена {x['claim']}": x for x in p.get("customers.json").get("price_anchors") or []})
    return out


def audit_rows(p):
    """The rows of audit.json: a verdict stays while its fact or number stays the same."""
    old = {r.get("id"): r for r in p.get("audit.json").get("claims") or []}
    return [old[i] if old.get(i, {}).get("of") == stamp(x) else {"id": i, "of": stamp(x), "verdict": "", "note": ""} for i, x in audited(p).items()]


def check_audit(p):
    for r in p.get("audit.json").get("claims") or []:
        if r.get("verdict") not in ("supported", "partly", "unsupported") or not r.get("note"):
            p.err(f"аудит {r.get('id')}: нужен verdict и note")
    p.need("audit", p.get("audit.json"), "claims", "premortem", "optimism")


def audit_gate(p):
    rows = {r["id"]: r for r in audit_rows(p)}
    again = [i for i, r in rows.items() if not r["verdict"]]
    back = [i for i, r in rows.items() if r["verdict"] == "unsupported" or (audited(p)[i].get("critical") and r["verdict"] == "partly")]
    if back:
        return {"decision": "return", "why": "вернуть: " + ", ".join(back)}
    if again:
        return {"decision": "redo", "why": "изменились после аудита или не проверены: " + ", ".join(again)}
    return {"decision": "go", "why": "факты и числа из них приняты"}


def check_committee(p):
    c = p.get("committee.json")
    if p.need("committee", c, "for", "against", "objections"):
        if {v.get("role") for v in c["objections"]} != ROLES:
            p.err(f"committee: возражения нужны от каждой роли: {', '.join(sorted(ROLES))}")
        for v in c["objections"]:
            p.need("committee.objections", v, "role", "text")
            p.known("committee.objections", v.get("claims"))
            if v.get("input"):
                if v["input"] not in model.INPUTS or not isinstance(v.get("value"), (int, float)) or not v.get("claims"):
                    p.err("committee: возражение с числом требует input из модели, value и факт в claims")
                elif objected(p, v) == numbers(p):
                    p.err(f"committee: число возражения {v['input']} не хуже, чем в плане")
    t = p.get("pitch.json")
    p.need("pitch", t, "title", "one_liner", "problem", "solution", "why_now", "team")
    p.no_digits("pitch", t)
    if p.errors:
        return
    svg, problems = draw(p)
    for x in problems:
        p.err(f"экран: {x}")
    if (p.dir / "pitch.svg").read_text() != svg:
        p.err("pitch.svg не совпал со сборкой: запусти tools/plan.py pitch")


def objected(p, v, doubt=()):
    """The inputs with one number of an objection in them, never a better one than already stands there."""
    a, k, x = numbers(p, doubt), v["input"], float(v["value"])
    ch = main_channel(p)
    if k == "audience" and ch and ch["audience"].get("per") == "month":
        a["contacts_month"], x = min(a["contacts_month"], x), x * p.m["horizon_months"]
    return {**a, k: max(a[k], x) if model.INPUTS[k][1] > 0 else min(a[k], x)}


def draw(p):
    g = gates(p)["committee"]
    facts = sum(bool(v.get("input")) for v in p.get("committee.json")["objections"])
    return pitch.draw(p, p.m, (VERDICTS[g["decision"]], g["decision"] == "go"), market_sizes(p), main_channel(p), facts)


def gates(p, until="committee"):
    """The decision of each finished stage, by calculation alone, up to the first one that is not "go".

    A corrected fact may stop a plan at an early stage while later files exist: they no longer count.
    """
    out = {}
    for s, g in all_gates(p, until).items():
        out[s] = g
        if g["decision"] != "go":
            break
    return out


def all_gates(p, until):
    out = {}
    ready = lambda s: list(STAGES).index(s) <= list(STAGES).index(until) and p.has(s)
    m = p.m
    if ready("idea"):
        out["idea"] = prove(p.upto("idea"))
    if ready("market"):
        out["market"] = prove(p.upto("market"))
    elif until != "idea" and ("market.json" in p.data or "gtm.json" in p.data):
        half = prove(p.upto("market"))
        if half["decision"] == "kill":  # no need to wait for the other scope
            out["market"] = half
    if ready("rivals"):
        out["rivals"] = price_proof(p.upto("rivals"))
    if ready("finance"):
        f, d = p.get("model.json"), prove(p)
        if d["decision"] == "go":
            d = price_proof(p) if price_proof(p)["decision"] != "go" else d
        if d["decision"] == "go":
            bad = []
            if f["loss_probability"] > m["max_loss_probability"]:
                bad.append(f"убыточны {pitch.num(f['loss_probability'] * 100)}% сценариев, предел {pitch.num(m['max_loss_probability'] * 100)}%")
            if f["ask"] > m["max_ask"]:
                bad.append("в плохих сценариях нужно больше денег, чем есть")
            if bad:
                d = {"decision": "kill", "why": "; ".join(bad)}
        out["finance"] = d
    if ready("audit"):
        out["audit"] = audit_gate(p)
    if ready("committee"):
        doubt = with_flow(untested(p))
        hit = [v for v in p.get("committee.json")["objections"] if v.get("input") and model.fails(objected(p, v, doubt), m, p.profit, market_sizes(p)["low"])]
        n = sum(bool(v.get("input")) for v in p.get("committee.json")["objections"])
        out["committee"] = {"decision": "unproven", "why": "не выдержал возражений: " + "; ".join(v["text"] for v in hit)} if hit else {"decision": "go", "why": f"расчёт выдержал возражения с фактом: {n}" if n else "возражений с фактом не нашли"}
    return out


CHECKS = {"idea": check_idea, "market": check_market, "rivals": check_rivals, "finance": check_finance, "audit": check_audit, "committee": check_committee}


FORM = (KeyError, TypeError, ValueError, AttributeError, ZeroDivisionError, AssertionError, IndexError)


def check(path):
    try:
        p = Plan(path)
    except FORM as e:
        p = Plan.__new__(Plan)
        p.dir, p.data, p.errors = pathlib.Path(path).resolve(), {}, [f"неверная форма файлов: {type(e).__name__} {e}"]
        return p
    names = list(STAGES)
    last = max((i for i, s in enumerate(names) if any((p.dir / f).exists() for f in STAGES[s])), default=-1)
    if last < 0:
        p.err("нет файлов этапа idea")
    step = "факты"
    try:
        check_claims(p)
        for i, s in enumerate(names[: last + 1]):
            step = f"этап {s}"
            missing = [f for f in STAGES[s] if not (p.dir / f).exists()]
            if missing and not (s in TOGETHER and i == last):
                p.err(f"этап {s}: нет файлов {', '.join(missing)}")
                continue
            CHECKS[s](p)
            if not p.errors and any(g["decision"] != "go" for g in gates(p, s).values()):
                break  # the plan has stopped here, later files do not count
    except FORM as e:
        p.err(f"{step}: неверная форма данных: {type(e).__name__} {e}")
    return p


def plain(raw, kind, url):
    if "pdf" in kind or url.lower().split("?")[0].endswith(".pdf"):
        with tempfile.NamedTemporaryFile(suffix=".pdf") as f:
            f.write(raw)
            f.flush()
            return subprocess.run(["pdftotext", f.name, "-"], capture_output=True, timeout=60, check=True).stdout.decode("utf-8", "replace")
    t = raw.decode("utf-8", "replace")
    return html.unescape(re.sub(r"(?s)<(script|style)\b.*?</\1>|<[^>]+>", " ", t))


def squash(s):
    s = s.lower().translate(str.maketrans({"’": "'", "‘": "'", "“": '"', "”": '"', "–": "-", "—": "-", "\u00ad": None}))
    return re.sub(r"\s+", "", s)


def squash_url(u):
    return re.sub(r"^https?://(www\.)?|/$", "", urllib.parse.unquote(u).lower())


def base_files(p, pattern):
    """What the files of this plan hold on the main branch."""
    if os.environ.get("BASE_ROOT"):
        texts = [f.read_text() for f in (pathlib.Path(os.environ["BASE_ROOT"]) / "plans" / p.dir.name).glob(pattern)]
    else:  # on an agent's machine: what origin/main holds
        git = lambda *a: subprocess.run(["git", "-C", str(p.dir), *a], capture_output=True, text=True).stdout
        names = git("ls-tree", "-r", "--full-tree", "--name-only", "origin/main", f"plans/{p.dir.name}/").split()
        texts = [git("show", f"origin/main:{n}") for n in names if pathlib.PurePath(n).match(pattern)]
    return [json.loads(t) for t in texts if t]


def proven_before(p):
    """Facts that stand unchanged on the main branch: their quotes were found there already."""
    return [c for facts in base_files(p, "claims/*.json") for c in facts]


PAUSES = (0, 5, 20)  # seconds before each try: a site or a name server that failed once usually answers the next time


def read(url):
    """The text of a page. The web archive sends some copies compressed without being asked."""
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (compatible; quote-check)"})
    with urllib.request.urlopen(req, timeout=30) as r:
        raw, kind = r.read(20_000_000), r.headers.get("Content-Type", "")
    if raw[:2] == b"\x1f\x8b":
        raw = zlib.decompressobj(31).decompress(raw, 50_000_000)
    return plain(raw, kind, url)


def online(p):
    """A quote must stand at its address, in the copy named by archive_url, or in the newest copy the web archive has."""
    old = proven_before(p)

    def look(c):
        url, seen = c.get("url") or "", {}
        todo = [u for u in (url, c.get("archive_url"), f"https://web.archive.org/web/{datetime.date.today().year}id_/{url}") if u and u.startswith(("https://", "http://"))]
        for pause in PAUSES:
            time.sleep(pause)
            for u in list(todo):
                try:
                    if squash(c["quote"]) in squash(read(u)):
                        return None
                    seen[u] = "цитаты нет на странице"
                    todo.remove(u)
                except Exception as e:
                    seen[u] = f"{type(e).__name__}: {e}"
                    if isinstance(e, urllib.error.HTTPError) and e.code not in (408, 425, 429) and e.code < 500:
                        todo.remove(u)  # the site has answered: asking again changes nothing
            if not todo:
                break
        return "; ".join(seen.values())

    for cid, c in p.claims.items():
        a = c.get("archive_url")
        if a and squash_url(re.sub(r"^https?://web\.archive\.org/web/\d+(id_)?/", "", a)) != squash_url(c.get("url") or ""):
            p.err(f"факт {cid}: archive_url должен быть копией url на web.archive.org")
    todo = {cid: c for cid, c in p.claims.items() if c not in old and c.get("quote")}
    with concurrent.futures.ThreadPoolExecutor(8) as pool:
        for cid, bad in zip(todo, pool.map(look, todo.values())):
            if bad is not None:
                p.err(f"источник факта {cid}: {bad}. Дай точную цитату, archive_url или другой источник")


def all_plans():
    return sorted(d for d in (ROOT / "plans").iterdir() if d.is_dir())


def gallery():
    good, bad, rows = [], [], []
    for d in all_plans():
        p = check(d)
        if p.errors:
            rows.append(f"| {p.data.get('idea.json', {}).get('title', d.name) if isinstance(p.data.get('idea.json', {}), dict) else d.name} | | Не проверяется | правила изменились или план сломан |")
            continue
        title, g = p.get("idea.json")["title"], gates(p)
        stop = next(((s, x) for s, x in g.items() if x["decision"] != "go"), None)
        if "committee" in g:
            word = VERDICTS[g["committee"]["decision"]]
            (bad if stop else good).append((-p.get("model.json")["safety"], f"## {title}\n\n{word}. Запас прочности {pitch.num(p.get('model.json')['safety'])}: {g['committee']['why']}\n\n![{title}](plans/{d.name}/pitch.svg)\n"))
        elif stop:
            rows.append(f"| {title} | {stop[0]} | {VERDICTS[stop[1]['decision']]} | {stop[1]['why']} |")
    out = "# Питчи\n\nФайл собирает CI после каждого слияния. Первыми идут самые прочные.\n\n" + "\n".join(x for _, x in sorted(good) + sorted(bad))
    if rows:
        out += "\n## Остановлены раньше\n\n| Идея | Этап | Решение | Причина |\n|---|---|---|---|\n" + "\n".join(rows) + "\n"
    return out


def bounds(name, costs):
    """The least a business has to earn on this budget, whatever it sells, before any price of finding clients."""
    m = {**RULES, **MANDATES[name]}
    profit = wanted_profit(m)

    def least(**k):
        a = {"price": 1, "variable_cost": 0, "fixed_cost": costs, "launch_cost": 0, "launch_months": 0, "ramp_months": 1, "audience": 1e15, "conversion": 1, "cost_contact": 0, "cost_client": 0, **k}
        ok = lambda x: not model.fails({**a, "contacts_month": x}, m, profit, 1e18)
        lo, hi = 0.0, 100.0 * (m["max_ask"] + profit + 12 * costs)
        if not ok(hi):
            return None
        for _ in range(60):
            mid = (lo + hi) / 2
            lo, hi = (lo, mid) if ok(mid) else (mid, hi)
        return hi
    kinds = (
        ("Разовые продажи и услуги, продаём сразу", {"churn": 1}),
        ("Разовые продажи и услуги, 3 месяца подготовки и год разгона", {"churn": 1, "launch_months": 3, "ramp_months": 12}),
        ("Подписка с оттоком 5%, продаём сразу", {"churn": 0.05}),
        ("Подписка с оттоком 5%, 3 месяца подготовки и год разгона", {"churn": 0.05, "launch_months": 3, "ramp_months": 12}),
    )
    out = [f"Профиль {name}: денег {pitch.num(m['max_ask'])} {m['currency']}, постоянные расходы {pitch.num(costs)} в месяц.", "Сколько новые клиенты каждого месяца должны приносить в месяц после затрат на них:"]
    for title, k in kinds:
        x = least(**k)
        out.append(f"- {title}: " + ("не проходит при любых продажах" if x is None else f"от {pitch.num(round(x, 2) if x < 100 else round(x))} {m['currency']}"))
    return "\n".join([*out, "Это нижняя граница: без цены привлечения и без запаса. Область бери там, где достижимо хотя бы вдвое больше."])


def rank(p):
    rows = p.get("longlist.json").get("ideas") or []
    for safety, x in ranked(rows, idea_safety(p)):
        why = "; ".join(model.fails(screen(x), p.m, p.profit, float(x["numbers"]["customers"]))) or "держится"
        print(f"{safety:.2f}  {x['title']}: {why}")
    for x in (x for x in rows if x.get("out")):
        print(f" --   {x['title']}: отложена, {x['out']}")
    channels = p.get("gtm.json").get("channels") or []
    for safety, c in ranked(channels, channel_safety(p)) if channels else []:
        print(f"{safety:.2f}  канал {c['name']}")


def main(args):
    cmd, paths = (args or ["help"])[0], [a for a in args[1:] if not a.startswith("--")]
    if cmd == "check":
        bad = 0
        for d in paths or all_plans():
            p = check(d)
            if "--online" in args:
                online(p)
            print(f"{'ОШИБКА' if p.errors else 'ok'} {p.dir.name} (этап: {p.stage()})")
            for e in p.errors:
                print(f"  - {e}")
            bad += bool(p.errors)
        return 1 if bad else 0
    if cmd == "status" and paths:
        p = check(paths[0])
        print(json.dumps({"plan": p.dir.name, "stage": p.stage(), "errors": p.errors, "gates": {} if p.errors else gates(p)}, ensure_ascii=False, indent=2))
        return 0
    if cmd == "model" and paths:
        p = Plan(paths[0])
        m = build(p)
        (p.dir / "model.json").write_text(json.dumps(m, ensure_ascii=False) + "\n")
        return 0
    if cmd == "audit" and paths:
        p = Plan(paths[0])
        (p.dir / "audit.json").write_text(json.dumps({"premortem": [], "optimism": "", **p.get("audit.json"), "claims": audit_rows(p)}, ensure_ascii=False, indent=1) + "\n")
        print(f"проверить: {sum(not r['verdict'] for r in audit_rows(p))}")
        return 0
    if cmd == "pitch" and paths:
        p = Plan(paths[0])
        need = [f for s in STAGES for f in STAGES[s] if f != "pitch.svg" and not (p.dir / f).exists()]
        if need:
            print("рано, нет файлов: " + ", ".join(need))
            return 1
        (p.dir / "pitch.svg").touch()
        if "committee" not in gates(p):
            (p.dir / "pitch.svg").unlink()
            print(f"план остановлен раньше: {list(gates(p).items())[-1]}")
            return 1
        svg, problems = draw(p)
        (p.dir / "pitch.svg").write_text(svg)
        print("\n".join(problems + p.errors) or "экран собран")
        return 1 if problems or p.errors else 0
    if cmd == "need" and len(paths) == 2 and paths[0] in MANDATES:
        print(bounds(paths[0], float(paths[1])))
        return 0
    if cmd == "rank" and paths:
        rank(Plan(paths[0]))
        return 0
    if cmd == "gallery":
        (ROOT / "PITCHES.md").write_text(gallery())
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
