"""Checks a plan, decides its gates by calculation and draws its pitch.

  python3 tools/plan.py check [plans/<slug> ...] [--online]   every rule; --online also finds each quote at its source
  python3 tools/plan.py status plans/<slug>                   the stage and the gate decisions, as JSON
  python3 tools/plan.py open                                  the plans that may go on: stopped half way, or let through by newer rules
  python3 tools/plan.py need <profile> <costs a month>       what any business has to earn to pass on this budget
  python3 tools/plan.py areas <profile> <file.json>           areas to search in, one line of numbers each, the strongest first
  python3 tools/plan.py rank plans/<slug>                     the ideas of longlist.json and the channels, the strongest first
  python3 tools/plan.py model plans/<slug>                    writes model.json
  python3 tools/plan.py audit plans/<slug>                    writes the empty rows of audit.json, keeps the ones still valid
  python3 tools/plan.py pitch plans/<slug>                    writes pitch.svg
  python3 tools/plan.py gallery                               writes PITCHES.md (CI does it on main, never a plan)
"go": the numbers hold. "kill": they do not. "unproven": they do not hold once corrected for the grade of their sources.
All three are good results and pass the check. Only a broken rule fails it.
"""
import concurrent.futures
import copy
import datetime
import hashlib
import html
import itertools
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
RULES = {k: x["value"] for k, x in json.loads((HOME / "config/rules.json").read_text()).items()}  # each names its source there
# One file per budget. A plan names its own, so a new budget never changes an old decision.
BENCHMARKS = json.loads((HOME / "config/benchmarks.json").read_text())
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
ROLES = set(RULES["committee_roles"])
VERDICTS = {"go": "Сходится", "kill": "Не сходится", "unproven": "Не доказано", "return": "Возврат фактов", "redo": "Проверить заново"}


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
        self.claims, self.file, self.seen = {}, {}, {}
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
    today = datetime.date.today()
    if not re.fullmatch(r"20\d\d-(0[1-9]|1[0-2])", str(p.get("idea.json").get("month"))) or p.get("idea.json")["month"] > today.strftime("%Y-%m"):
        p.err("idea.month: месяц, когда план начат, в виде ГГГГ-ММ: от него считают возраст источников")
    for cid, c in p.claims.items():
        w = f"факт {cid}"
        if not p.need(w, c, "id", "text", "quote", "url", "publisher", "published"):
            continue
        if not c["url"].startswith("https://") and not c["url"].startswith("http://"):
            p.err(f"{w}: url не ссылка")
        lo, hi = RULES["quote_length"]
        if not lo <= len(c["quote"]) <= hi:
            p.err(f"{w}: цитата должна быть от {lo} до {hi} знаков")
        if "value" in c:
            found = [float(x.replace(",", ".")) for x in re.findall(r"\d+(?:[.,]\d+)?", c["quote"] + " | " + digits(c["quote"]))]  # 1.250 is read both ways
            scale = float(c.get("scale", 1))
            if not isinstance(c["value"], (int, float)) or not any(abs(x * scale - c["value"]) < 1e-6 * max(1, abs(c["value"])) for x in found):
                p.err(f"{w}: числа {c['value']} нет в цитате (scale={scale:g})")
            if c.get("grade") not in range(1, 7):
                p.err(f"{w}: у факта с числом нужна оценка источника grade от 1 до 6, таблица в METHOD.md")
        try:
            y, m = map(int, c["published"].split("-")[:2])
            if (y, m) > (today.year, today.month) or not 1 <= m <= 12:
                p.err(f"{w}: дата {c['published']} в будущем")
        except ValueError:
            p.err(f"{w}: published в виде ГГГГ-ММ")
        if c.get("critical"):
            other = p.claims.get(c.get("confirmed_by"))
            if other is None or other is c or host(other.get("url", "")) == host(c["url"]) or other.get("publisher") == c["publisher"]:
                p.err(f"{w}: важный факт должен подтверждать факт другого издателя (confirmed_by)")
            elif "value" in c and not isinstance(other.get("value"), (int, float)):
                p.err(f"{w}: у подтверждения {c['confirmed_by']} нужно своё число value про то же самое")


def chosen(p):
    """The row of longlist.json that became the idea."""
    name = p.get("idea.json").get("chosen")
    return next((x for x in p.get("longlist.json").get("ideas") or [] if x.get("title") == name), {})


# What a row of the longlist must say; any other number of the model is zero when it is left out.
QUICK = ("customers", "hours_team", "fixed_cost", "launch_cost", "launch_monthly", "launch_months", "ramp_months", "audience", "contacts_month", "conversion", "cost_contact", "hours_contact", "hours_once", "hours_client")


def hired(p):
    """The numbers that a plan needs besides the usual ones when its budget lets hire: what an hour of a person costs."""
    return tuple(model.HIRE) if p.m.get("hire") else ()


def inputs(p):
    return {*model.OWN, *hired(p), *model.CHANNEL}


def screen(row, use=(0,)):
    """The quick numbers of an idea as the inputs of the model: `use` names its channels, 0 is the main one and 1, 2 are those in `more`."""
    n, all_channels = row["numbers"], [row["numbers"], *(row.get("more") or [])]
    return {**{k: float(n.get(k, 0)) for k in model.own(n)}, "hours_month": float(n["hours_team"]), "channels": [{k: float(all_channels[i].get(k, 0)) for k in model.CHANNEL} for i in use]}


DECIDED = {"contacts_month"}  # a decision of the plan, not a fact, so nothing has to prove it


def ways(row):
    """The idea with every set of its channels in every order, one of them or several side by side: [(channels, inputs)].

    The order matters when own hours run out: the first channel gets them first.
    """
    some = range(1 + len(row.get("more") or []))
    return [(c, screen(row, c)) for k in range(1, len(some) + 1) for c in itertools.permutations(some, k)]


def fact_grades(row, use, grade):
    """The grade of every number of a quick row by its flat name; a number without a fact is an opinion, 6, and a zero has nothing to prove."""
    of = lambda facts, k, n: None if not n.get(k) else grade(facts[k]) if k in facts else 6
    out = {k: of(row.get("facts") or {}, k, row["numbers"]) for k in model.own(row["numbers"])}
    for i, c in enumerate(use):
        x = row if c == 0 else row["more"][c - 1]
        facts, n = x.get("facts") or {}, x["numbers"] if c == 0 else x
        out.update({f"{i}:{'step:' if k == 'conversion' else ''}{k}": of(facts, k, n) for k in model.CHANNEL if k not in DECIDED})
    return out


def best(p, row, grade=None):
    """(channels, inputs) that make the idea strongest; with `grade` it is compared after the correction for the sources."""
    n = row["numbers"]
    fair = lambda c, a: model.corrected(a, fact_grades(row, c, grade), p.m) if grade else a
    return max(ways(row), key=lambda t: strength(p, fair(*t), float(n["customers"])))


def strength(p, a, customers=None):
    """What two rivals for the same money are compared by: first those whose numbers hold, then the larger NPV."""
    return not model.fails(a, p.m, customers), model.npv(a, p.m["horizon_months"], p.m["discount_rate_year"])


def ranked(rows, by):
    """[(strength, row)], the strongest first; a row with `out` is left aside with its reason."""
    return sorted(((by(x), x) for x in rows if not x.get("out")), key=lambda t: t[0], reverse=True)


def idea_strength(p):
    return lambda x: strength(p, best(p, x)[1], float(x["numbers"]["customers"]))


def check_variety(p, rows):
    """Every source of opportunities is searched, and one situation is confronted with different business models."""
    m = p.m
    for x in rows:
        for key, known in (("source", "opportunity_sources"), ("pattern", "business_patterns"), ("channel", "traction_channels")):
            if x.get(key) not in m[known]:
                p.err(f"longlist {x.get('title')}: {key} из списка {known} в config/rules.json")
    for s in m["opportunity_sources"]:
        patterns = [x.get("pattern") for x in rows if x.get("source") == s]
        if len(patterns) < m["ideas_per_source"]:
            p.err(f"longlist: из источника «{s}» нужно не меньше {m['ideas_per_source']} идей, есть {len(patterns)}")
        elif len(set(patterns)) < m["ideas_per_source"]:
            p.err(f"longlist: у идей из источника «{s}» нужно не меньше {m['ideas_per_source']} разных моделей (pattern)")


def check_idea(p):
    d, rows = p.get("idea.json"), p.get("longlist.json").get("ideas") or []
    p.need("idea", d, "mandate", "month", "title", "chosen", "customer", "problem", "today", "solution", "why_now", "spend_claims", "customers_claim", "why")
    p.known("idea", d.get("spend_claims"))
    if len({x.get("title") for x in rows}) != len(rows):
        p.err("longlist: названия идей повторяются")
    check_variety(p, rows)
    for x in rows:
        w = f"longlist {x.get('title')}"
        p.need(w, x, "title", "client", "pays_now", "numbers")
        n = x.get("numbers") or {}
        unknown = set(n) - {*QUICK, *inputs(p)}
        bad = [k for k in {*QUICK, *hired(p), *n} if not isinstance(n.get(k), (int, float)) or n[k] < 0]
        if unknown or bad:
            p.err(f"{w}: нужны числа от нуля: {', '.join(sorted(bad))}" if bad else f"{w}: модель не знает {', '.join(sorted(unknown))}")
        else:
            check_income(p, w, {k: n.get(k, 0) for k in model.INPUTS})
        for c in x.get("more") or []:
            if c.get("channel") not in p.m["traction_channels"] or not c.get("apart"):
                p.err(f"{w}: у канала в more нужны channel из traction_channels и apart: почему там другие люди")
            if set(c) - {"channel", "apart", *model.CHANNEL} or any(not isinstance(c.get(k), (int, float)) or c[k] < 0 for k in model.CHANNEL if k != "cost_client" or k in c) or c["conversion"] > 1:
                p.err(f"{w}: у канала в more нужны числа от нуля: {', '.join(model.CHANNEL)}")
    if p.errors:
        return
    row = chosen(p)
    if not row:
        p.err("idea.chosen: такой идеи нет в longlist")
        return
    if row.get("out"):
        p.err("idea.chosen: выбрана идея, отложенная по причине out")
        return
    kinds = {row["channel"], *(c["channel"] for c in row.get("more") or [])}
    if len(kinds) != p.m["inner_circle"] or len(row.get("more") or []) != p.m["inner_circle"] - 1:
        p.err(f"idea.chosen: у выбранной идеи посчитай {p.m['inner_circle']} разных канала: главный в numbers, остальные в more")
        return
    if "facts" not in row:
        p.err("idea.chosen: у выбранной идеи нужны facts: оценка источника и факт для её чисел, без факта число считается мнением")
    for c in (row, *row["more"]):
        check_facts(p, f"longlist {row['title']}", c.get("facts") or {}, "claim")
    if p.errors:
        return
    if p.value("idea.customers_claim", d["customers_claim"]) != row["numbers"]["customers"]:
        p.err("idea: customers в longlist должно равняться числу факта customers_claim")
    if not p.claims.get(d["customers_claim"], {}).get("critical"):
        p.err("idea.customers_claim: число клиентов — важный факт, нужен critical и второе подтверждение")
    top, first = ranked(rows, idea_strength(p))[0]
    if idea_strength(p)(row) < top:
        p.err(f"idea.chosen: идея «{first['title']}» сильнее (NPV {pitch.num(top[1])}). Возьми её или напиши в out, почему она не годится")


def check_facts(p, where, facts, proof):
    """What stands behind the quick numbers: the grade of each and its `proof`, a claim of the plan or a page."""
    for k, x in facts.items():
        if k not in model.INPUTS or k in DECIDED:
            p.err(f"{where}: facts.{k}: такого числа нет или это решение плана")
        elif not isinstance(x, dict) or x.get("grade") not in range(1, 7) or not x.get(proof):
            p.err(f"{where}: facts.{k}: нужны grade от 1 до 6 и {proof}")
        elif proof == "claim" and "grade" not in p.claims.get(x["claim"], {}):
            p.err(f"{where}: facts.{k}: нет факта с числом {x['claim']}")


def check_income(p, where, n):
    """A client pays once, every month, or both; whoever pays every month leaves at some pace."""
    if not n["price_once"] and not n["price"]:
        p.err(f"{where}: клиент не платит: нужна price_once (один раз), price (в месяц) или обе")
    if bool(n["price"]) != bool(n["stay"]) or n["stay"] > 1 or n["churn"] > 1:
        p.err(f"{where}: для платы в месяц нужны price, stay (доля новых, кто платит каждый месяц) и churn, доли не больше 1")
    if max(n["referral"], n["repeat"]) >= 1:
        p.err(f"{where}: referral и repeat меньше 1, иначе клиенты растут сами без конца")
    if (n["referral"] or n["repeat"]) and not n["back_months"]:
        p.err(f"{where}: к referral и repeat нужен срок back_months")
    if n["repeat"] and not n["price_once"]:
        p.err(f"{where}: repeat это повторная разовая оплата, без price_once его нет")
    if n.get("conversion", 0) > 1:
        p.err(f"{where}: conversion не больше 1")


def quality(p, c):
    """The grade of a fact, 1 to 6: the worse of its kind of source and its age when the plan was started."""
    (y, m), (y0, m0) = (map(int, x.split("-")[:2]) for x in (c["published"], p.get("idea.json")["month"]))
    years = max(0, (y0 - y) * 12 + m0 - m) // 12
    return max(c["grade"], min(6, years + 1))


def grade(p, x):
    """The worst grade on the way to a number; 6 without a source; None for a decision of the plan or a quick estimate."""
    if x.get("untested"):
        return 6
    return max([x.get("grade", 1), *(quality(p, p.claims[t["claim"]]) for t in x["from"])]) if x.get("from") else None


def path_grade(p, x):
    """The grade of a number that is one fact times a factor."""
    return max(x.get("grade", 1), quality(p, p.claims[x["claim"]]))


def check_source(p, where, x):
    """A sourced number is a sum of facts, each times a factor, so the way from the quote to the number is seen."""
    parts = x.get("from")
    if bool(parts) == bool(x.get("untested")):
        p.err(f"{where}: нужен либо from с фактами, либо честная пометка untested: true")
    if x.get("grade", 1) not in range(1, 7):
        p.err(f"{where}: grade от 1 до 6")
    if not parts:
        return
    total = 0.0
    for t in parts:
        c = p.claims.get(t.get("claim"), {})
        if not isinstance(c.get("value"), (int, float)) or not isinstance(t.get("factor"), (int, float)):
            p.err(f"{where}: в from нужен claim с числом value и factor: {t.get('claim')}")
            return
        total += c["value"] * t["factor"]
    if abs(total - x["value"]) > RULES["rounding"] * abs(x["value"]):
        p.err(f"{where}: из фактов выходит {pitch.num(total)}, а в плане {pitch.num(x['value'])}")


def check_number(p, where, x, worse, decision=False):
    """One number of the plan and where it comes from. Its spread follows from the grade; the plan may only widen it."""
    if any(not isinstance(x.get(f, 0), (int, float)) or x.get(f, 0) < 0 for f in ("value", "worst", "best")) or "value" not in x or not x.get("why"):
        p.err(f"{where}: нужны value от нуля и why")
        return
    if (x.get("worst", x["value"]) - x["value"]) * worse < 0 or (x.get("best", x["value"]) - x["value"]) * worse > 0:
        p.err(f"{where}: worst должен быть хуже value, best лучше")
    if x["value"] and not decision:
        check_source(p, where, x)


def used_channels(p):
    """The channels the plan sells through, the main one first."""
    g = p.get("gtm.json")
    by_name = {c.get("name"): c for c in g.get("channels") or []}
    return [by_name[n] for n in g.get("use") or [] if n in by_name]


def channel_spec(p, ch, i=0):
    """The numbers of one channel by their flat names: the steps of the funnel stay apart."""
    one = lambda x: {**x, "grade": grade(p, x)}
    out = {f"{i}:{k}": one(ch[k]) for k in model.CHANNEL if k != "conversion"}
    out[f"{i}:monthly"] = {"value": ch["audience"].get("per") == "month"}
    return {**out, **{f"{i}:step:{s['name']}": one(s) for s in ch["steps"]}}


def spec(p):
    """Every number of the plan. What no scope has worked out yet comes from the longlist with the facts named there."""
    row, by = chosen(p), lambda x: path_grade(p, x)
    use, a = best(p, row, by) if not used_channels(p) else ((), screen(row))
    grades = fact_grades(row, use, by)
    out = {k: {"value": a[k], "grade": grades[k]} for k in model.own(a)}
    if p.get("assumptions.json"):
        out = {k: {**x, "grade": grade(p, x)} for k, x in p.get("assumptions.json").items()}
    out["hours_month"] = own_hours(p)
    for i, ch in enumerate(used_channels(p)):
        out.update(channel_spec(p, ch, i))
    if not used_channels(p):
        for i, quick in enumerate(a["channels"]):
            names = {k: f"{i}:{'step:' if k == 'conversion' else ''}{k}" for k in quick}
            out.update({names[k]: {"value": v, "grade": grades.get(names[k])} for k, v in quick.items()})
    return out


def label(p, name):
    """The name of a number for people: churn, or «channel: step»."""
    if ":" not in name:
        return name
    i, last = name.split(":", 1)
    used = used_channels(p)
    return (used[int(i)]["name"] + ": " if used else "") + last.removeprefix("step:")


def numbers(p, proven=(), raw=False):
    """The inputs of the model, corrected for optimism by the grades; the names in `proven` count as if of grade 1."""
    s = spec(p)
    a = model.collapse({k: float(x["value"]) for k, x in s.items()}, p.m["horizon_months"])
    return a if raw else model.corrected(a, {k: 1 if k in proven else x.get("grade") for k, x in s.items()}, p.m)


def own_hours(p):
    """Hours of own work a month: people who are paid are money, not hours."""
    return p.get("gtm.json").get("hours_month") or {"value": float(chosen(p)["numbers"]["hours_team"])}


def market_sizes(p):
    """How many clients the plan may count on: `high` as the scope says, `low` corrected by the grade of the evidence."""
    m, i = p.get("market.json"), p.get("idea.json")
    if not m:
        n = p.value("idea", i.get("customers_claim"))
        return {"customers": n, "reachable": n, "high": n, "low": n, "cross": None}
    n, reach, x = p.value("market", m["customers_claim"]), m["reachable_share"], m.get("cross_check")
    cross = p.value("market.cross_check", x["claim"]) * x["factor"] if x else None
    if x and x["kind"] == "spend":  # so many clients at our price would spend as much as the segment spends now
        a = numbers(p, raw=True)
        cross /= a["price_once"] + 12 * a["stay"] * a["price"]
    grades = [quality(p, p.claims[m["customers_claim"]]), grade(p, reach), path_grade(p, x) if x else 6]
    second = p.claims.get(p.claims[m["customers_claim"]].get("confirmed_by"), {}).get("value", n)
    low = min(n, second, cross if x else n) * reach["value"] * (1 - p.m["grade_correction"][max(grades) - 1])
    return {"customers": n, "reachable": n * reach["value"], "high": n * reach["value"], "low": low, "cross": cross}


def missing(p, s):
    """The numbers whose weak source the decision hangs on, with the scope that has to find a better one."""
    fails = lambda proven, customers: model.fails(numbers(p, proven), p.m, customers)
    weak = {k: x["grade"] for k, x in spec(p).items() if x.get("grade") and x["grade"] > 1}
    scope = lambda k: ("go-to-market" if used_channels(p) else "ideas") if ":" in k else ("finance" if p.get("assumptions.json") else "ideas")  # whoever wrote the number last
    who = lambda k: f"{scope(k)}: {label(p, k)} (источник {weak[k]} из 6)"
    out = ["market: число клиентов, доля доступных и вторая оценка"] if fails(weak, s["low"]) else []
    costs = [k for k in weak if k in model.APART or k != "churn" and model.direction(k) > 0]
    gains = [k for k in weak if k not in costs]
    worst = [k for k in gains if weak[k] == max(weak[g] for g in gains)]  # the benefit is corrected by its worst source
    alone = [k for k in costs if not fails([k], s["high"])] + (worst if gains and not fails(gains, s["high"]) else [])
    if fails([], s["high"]):
        out += [who(k) for k in alone or [*worst, *costs]]
    return out


def prove(p):
    """The decision by the numbers as they stand in the plan now."""
    s = market_sizes(p)
    bad = model.fails(numbers(p, raw=True), p.m, s["high"])
    if bad:
        return {"decision": "kill", "why": "; ".join(bad)}
    bad = model.fails(numbers(p), p.m, s["low"])
    if bad:
        return {"decision": "unproven", "why": "с поправкой на качество источников не держится: " + "; ".join(bad), "missing": missing(p, s)}
    return {"decision": "go", "why": f"числа держатся, NPV {pitch.num(strength(p, numbers(p))[1])} {p.m['currency']}"}


def paid(p, once, month):
    """What a client pays over the horizon of the plan, in the money of today: one payment and monthly ones side by side."""
    return model.ltv({**dict.fromkeys(model.OWN, 0), "price_once": once, "price": month, "stay": 1}, p.m["price_months"], p.m["discount_rate_year"])


def proven(p, x, value, grade):
    value *= 1 - p.m["grade_correction"][grade - 1]
    return paid(p, *((value, 0) if x["per"] == "once" else (0, value)))


def alternatives(p):
    """{alternative: what it costs one client}, less the correction for the grade of the source."""
    out = {}
    for x in p.get("customers.json").get("price_anchors") or []:
        out[x["name"]] = out.get(x["name"], 0) + proven(p, x, p.claims[x["claim"]]["value"] * x["factor"], path_grade(p, x))
    return out


def price_proof(p):
    """Economic value: we cost no more than the best alternative plus the proven value of the difference."""
    a = numbers(p, raw=True)
    ours, (name, now) = paid(p, a["price_once"], a["price"]), max(alternatives(p).items(), key=lambda t: t[1])
    extra = sum(proven(p, x, x["value"], grade(p, x)) for x in p.get("customers.json").get("differentiation") or [])
    words = f"за {p.m['price_months']} мес. в сегодняшних деньгах мы стоим {pitch.num(ours)}, замена «{name}» с поправкой на источник {pitch.num(now)}" + (f", отличие {pitch.num(extra)}" if extra else "")
    if ours > (now + extra) * (1 + 1e-9):
        return {"decision": "unproven", "why": "цена выше, чем доказано: " + words, "missing": ["customers: сколько клиенты уже платят за то же дело и сколько стоит отличие"]}
    return {"decision": "go", "why": words}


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
        elif not x and not m.get("cross_missing"):
            p.err("market: нужен cross_check или cross_missing: где искали вторую оценку и чего нет")
    g = p.get("gtm.json")
    if "gtm.json" in p.data and p.need("gtm", g, "buyer", "all_channels", "channels", "use", "hours_month", "mvp", "team", "milestones"):
        check_circle(p, g)
        check_number(p, "gtm.hours_month", g["hours_month"], -1, decision=True)
        for c in g["channels"]:
            check_channel(p, c)
        used = used_channels(p)
        if len(used) != len(set(g["use"])) or len(used) != len(g["use"]) or not used or any(c.get("out") for c in used):
            p.err("gtm.use: назови каналы из channels, не отложенные по причине out, главный первым")
        for c in used[1:]:
            p.need(f"gtm канал {c['name']}", c, "apart")
        if not p.errors:
            best, first = ranked(g["channels"], channel_strength(p))[0]
            if channel_strength(p)(used[0]) < best:
                p.err(f"gtm.use: канал «{first['name']}» сильнее (NPV {pitch.num(best[1])}). Поставь его первым или напиши в out, почему он не годится")
            worth = lambda some: strength(p, with_channels(p, some))[1]
            for c in used[1:]:
                if worth(used) < worth([x for x in used if x is not c]):
                    p.err(f"gtm.use: канал «{c['name']}» уменьшает NPV плана, убери его")
        if abs(sum(x.get("share", 0) for x in g["milestones"]) - 1) > 1e-6:
            p.err("gtm: доли денег по вехам в сумме не дают 1")
        for x in g["milestones"]:
            p.need("gtm.milestones", x, "month", "goal", "share", "stop")
            p.shown("gtm.milestones.goal", x.get("goal"), 268, 2)
        p.shown("gtm.use", f"Канал: {', '.join(g['use'])}", 440, 2, bold=True, names=True)


def check_circle(p, g):
    """Bullseye: every channel is thought about, and the most promising ones are worked out in numbers."""
    rows = {x.get("kind"): x for x in g["all_channels"]}
    if set(rows) != set(p.m["traction_channels"]) or len(g["all_channels"]) != len(rows):
        p.err("gtm.all_channels: нужны все каналы из traction_channels в config/rules.json, каждый один раз")
    for x in g["all_channels"]:
        if x.get("column") not in ("A", "B", "C") or not x.get("why"):
            p.err(f"gtm.all_channels {x.get('kind')}: нужны column (A, B или C) и why")
    inner = {k for k, x in rows.items() if x.get("column") == "A"}
    if len(inner) != p.m["inner_circle"] or sorted(str(c.get("kind")) for c in g["channels"]) != sorted(inner):
        p.err(f"gtm: в колонке A ровно {p.m['inner_circle']} канала, и channels считает каждый из них один раз (kind)")


def with_channels(p, channels):
    """The idea with these channels, their numbers corrected by the grades, at the price and costs of the longlist."""
    s = {k: {"value": v} for k, v in screen(chosen(p)).items() if k != "channels"}
    s["hours_month"] = own_hours(p)
    for i, ch in enumerate(channels):
        s.update(channel_spec(p, ch, i))
    a = model.collapse({k: float(x["value"]) for k, x in s.items()}, p.m["horizon_months"])
    return model.corrected(a, {k: x.get("grade") for k, x in s.items()}, p.m)


def channel_strength(p):
    return lambda ch: strength(p, with_channels(p, [ch]))


def check_channel(p, c):
    w = f"gtm канал {c.get('name')}"
    own = [k for k in model.CHANNEL if k != "conversion"]
    if not p.need(w, c, "name", "kind", *own, "steps"):
        return
    for k in own:
        check_number(p, f"{w}.{k}", c[k], model.INPUTS[k][1], decision=k == "contacts_month")
    if c["audience"].get("per") not in ("total", "month"):
        p.err(f"{w}.audience: per должно быть total (всего) или month (столько появляется в месяц)")
    if len({s.get("name") for s in c["steps"]}) != len(c["steps"]):
        p.err(f"{w}: названия шагов повторяются")
    for s in c["steps"]:
        check_number(p, f"{w}, шаг {s.get('name')}", s, -1)
        if max(s.get("best", 0), s.get("value", 0)) > 1:
            p.err(f"{w}, шаг {s.get('name')}: доля не больше 1")


def check_rivals(p):
    c = p.get("competitors.json")
    if "competitors.json" in p.data and p.need("competitors", c, "criteria", "us", "rows", "difference", "why_hard_to_copy"):
        if len(c["criteria"]) != RULES["screen_criteria"] or len(c["us"]) != RULES["screen_criteria"]:
            p.err("competitors: ровно три критерия")
        kinds = {r.get("kind") for r in c["rows"]}
        if len(c["rows"]) < RULES["screen_rivals"] or not {"direct", "substitute", "nothing"} <= kinds:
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
            if p.need("customers.price_anchors", x, "name", "claim", "factor", "per", "why"):
                if x["per"] not in ("once", "month"):
                    p.err("customers.price_anchors.per: once (один раз) или month (в месяц)")
                if not isinstance(x["factor"], (int, float)) or x["factor"] <= 0:
                    p.err("customers.price_anchors.factor: число больше нуля")
                p.value("customers.price_anchors", x["claim"])
        if len({x.get("claim") for x in k["price_anchors"]}) != len(k["price_anchors"]):
            p.err("customers.price_anchors: один факт считается один раз")
        if len({(x.get("name"), x.get("per")) for x in k["price_anchors"]}) != len(k["price_anchors"]):
            p.err("customers.price_anchors: у замены (name) одна плата once и одна month; у другого тарифа своё name")
        if {x.get("claim") for x in k["price_anchors"]} & {y.get("claim") for x in k.get("differentiation") or [] for y in x.get("from") or []}:
            p.err("customers.differentiation: этот факт уже посчитан в цене замены")
        for x in k.get("differentiation") or []:
            if p.need("customers.differentiation", x, "value", "from", "per", "why"):
                check_number(p, "customers.differentiation", x, -1)
                if x["per"] not in ("once", "month"):
                    p.err("customers.differentiation.per: once (один раз) или month (в месяц)")


def check_finance(p):
    a = p.get("assumptions.json")
    own = [*model.OWN, *hired(p)]
    if set(a) != set(own):
        p.err(f"assumptions: нужны ровно {', '.join(own)}. Числа канала программа берёт из gtm.json")
        return
    for k in own:
        check_number(p, f"assumptions.{k}", a[k], model.INPUTS[k][1])
    if not p.errors:
        check_income(p, "assumptions", {k: a[k]["value"] for k in own})
    if p.errors:
        return
    if p.get("model.json") != build(p):
        p.err("model.json не совпал с пересчётом: запусти tools/plan.py model")
    r = p.get("risks.json")
    if len(r) != RULES["screen_risks"]:
        p.err("risks: ровно пять рисков")
    for x in r:
        if p.need("risks", x, "name", "input", "stressed", "stop_rule", "response") and x["input"] not in inputs(p):
            p.err(f"risks: нет числа {x['input']}")
        p.shown("risks.name", x.get("name"), 165, 2, bold=True, names=True)
        p.shown("risks.stop_rule", x.get("stop_rule"), 268, 2)


def build(p):
    return model.build(spec(p), p.m, market_sizes(p)["low"])


def audited(p):
    """{id: what is audited}: every fact, and every step from a fact to a number of the plan."""
    out = {cid: c for cid, c in p.claims.items() if p.file[cid] != "claims/committee.json"}
    for k, x in spec(p).items():
        if not k.endswith(":monthly"):  # what is said to be zero may have been forgotten, so it has a row too
            word = "план" if k.endswith(":contacts_month") or k in model.RESOURCES else "ноль" if x["value"] == 0 else "оценка" if x.get("untested") else "число"
            out[f"{word} {label(p, k)}"] = x
    m = p.get("market.json")
    if p.get("gtm.json"):
        out.update({f"отдельно {c['name']}": {"apart": c["apart"], "audience": c["audience"]} for c in used_channels(p)[1:]})
    if m.get("reachable_share"):
        out["число reachable_share"] = m["reachable_share"]
    if m.get("cross_check"):
        out["число cross_check"] = m["cross_check"]
    out.update({f"цена {x['claim']}": x for x in p.get("customers.json").get("price_anchors") or []})
    out.update({f"отличие {i}": x for i, x in enumerate(p.get("customers.json").get("differentiation") or [], 1)})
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
                if v["input"] not in inputs(p) or not isinstance(v.get("value"), (int, float)) or not v.get("claims"):
                    p.err("committee: возражение с числом требует input из модели, value и факт в claims")
                elif v.get("channel") and (v["input"] not in model.CHANNEL or v["channel"] not in p.get("gtm.json")["use"]):
                    p.err(f"committee: channel только для числа канала, один из: {', '.join(p.get('gtm.json')['use'])}")
                elif objected(p, v, numbers(p, raw=True)) == numbers(p, raw=True):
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


def objected(p, v, a):
    """The inputs with one number of an objection in them, never a better one than already stands there."""
    k, x = v["input"], float(v["value"])
    worse = max if model.INPUTS[k][1] > 0 else min
    if k not in model.CHANNEL:
        return {**a, k: worse(a[k], x)}
    out = []
    for ch, now in zip(used_channels(p), a["channels"]):
        if v.get("channel") in (None, ch["name"]):
            now = {**now, k: worse(now[k], x)}
            if k == "audience" and ch["audience"].get("per") == "month":
                now = {**now, "contacts_month": min(a["channels"][len(out)]["contacts_month"], x), k: min(a["channels"][len(out)][k], x * p.m["horizon_months"])}
        out.append(now)
    return {**a, "channels": out}


def money(p, objection=None, raw=False):
    """The money for as many scenarios as the rules want, with an objection in the numbers or without corrections."""
    key = json.dumps([objection, raw], sort_keys=True)
    if key not in p.seen:
        p.seen[key] = model.ask(spec(p), p.m, (lambda a: objected(p, objection, a)) if objection else lambda a: a, raw)
    return p.seen[key]


def draw(p):
    g = gates(p)["committee"]
    facts = sum(bool(v.get("input")) for v in p.get("committee.json")["objections"])
    return pitch.draw(p, p.m, (VERDICTS[g["decision"]], g["decision"] == "go"), market_sizes(p), used_channels(p), numbers(p, raw=True), numbers(p), facts)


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
            if f["ask"] > m["max_ask"]:
                bad = money(p, raw=True) > m["max_ask"]
                d = {"decision": "kill" if bad else "unproven", "why": f"с уверенностью {m['funding_confidence']:.0%} нужно {pitch.num(f['ask'])} {m['currency']}, это больше бюджета"}
                if not bad:
                    weak = sorted(((x["grade"], k) for k, x in spec(p).items() if x["value"] and (x.get("grade") or 1) > 1), reverse=True)
                    d["missing"] = [f"{'go-to-market' if ':' in k else 'finance'}: {label(p, k)} (источник {g} из 6)" for g, k in weak]
        out["finance"] = d
    if ready("audit"):
        out["audit"] = audit_gate(p)
    if ready("committee"):
        hit = [v for v in p.get("committee.json")["objections"] if v.get("input") and (model.fails(objected(p, v, numbers(p)), m, market_sizes(p)["low"]) or money(p, v) > m["max_ask"])]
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


def settled(d):
    """Is this plan in main already and the same here? The rules may have changed since; whoever works on another plan cannot fix it."""
    git = lambda *a: subprocess.run(["git", "-C", str(d), *a], capture_output=True, text=True)
    for main in ("origin/main", "main"):
        base = git("merge-base", main, "HEAD")
        if base.returncode == 0:
            base = base.stdout.strip()
            return git("cat-file", "-e", f"{base}:./").returncode == 0 and git("diff", "--quiet", base, "--", ".").returncode == 0 and not git("status", "--porcelain", "--", ".").stdout
    return False


OLD = " по прежним правилам"


def gallery(before=""):
    """The list of pitches. A plan the rules have moved away from keeps the decision and the reason it has in `before`."""
    good, bad, rows = [], [], []
    was = {x.split(" | ")[0].removeprefix("| "): x for x in before.splitlines() if x.startswith("| ")}
    for d in all_plans():
        p = check(d)
        if p.errors:
            idea = p.data.get("idea.json")
            title = idea.get("title", d.name) if isinstance(idea, dict) else d.name
            cells = was[title].strip("| ").split(" | ") if title in was else []
            if len(cells) == 4 and cells[2].removesuffix(OLD) in VERDICTS.values():
                rows.append(f"| {title} | {cells[1]} | {cells[2].removesuffix(OLD)}{OLD} | {cells[3]} |")
            else:
                rows.append(f"| {title} | | Проверен{OLD} | методика с тех пор изменилась, идею можно проверить заново |")
            continue
        title, g = p.get("idea.json")["title"], gates(p)
        stop = next(((s, x) for s, x in g.items() if x["decision"] != "go"), None)
        if "committee" in g:
            word, i = VERDICTS[g["committee"]["decision"]], p.get("model.json")["index"]
            worth = float("inf") if i is None else i
            (bad if stop else good).append((-worth, f"## {title}\n\n{word}. NPV {pitch.num(p.get('model.json')['npv_base'])} {p.m['currency']}, {pitch.index(p.get('model.json')).lower()}: {g['committee']['why']}\n\n![{title}](plans/{d.name}/pitch.svg)\n"))
        elif stop:
            rows.append(f"| {title} | {stop[0]} | {VERDICTS[stop[1]['decision']]} | {stop[1]['why']} |")
    out = "# Питчи\n\nФайл собирает CI после каждого слияния. Первыми идут те, где вложенные деньги дают больше (индекс доходности: NPV к вложениям).\n\n" + "\n".join(x for _, x in sorted(good) + sorted(bad))
    if rows:
        out += "\n## Остановлены раньше\n\n| Идея | Этап | Решение | Причина |\n|---|---|---|---|\n" + "\n".join(rows) + "\n"
    return out


def unfinished():
    """[(slug, stage, decision)]: plans that nothing stops and that have not reached the committee, by the rules as they are now."""
    out = []
    for d in all_plans():
        p = check(d)
        if not p.errors and (g := gates(p)):
            stage, last = list(g.items())[-1]
            if last["decision"] in ("return", "redo") or last["decision"] == "go" and stage != "committee":
                out.append((d.name, stage, last["decision"]))
    return out


def bounds(name, costs):
    """The reverse income statement of a budget: from the profit it requires to the income that must be there."""
    m = {**RULES, **MANDATES[name]}
    profit = m.get("min_profit_year", 0)

    def least(**k):
        a = {**dict.fromkeys(model.OWN, 0), "fixed_cost": costs, "ramp_months": 1, **k}
        channel = {**dict.fromkeys(model.CHANNEL, 0), "audience": 1e15, "conversion": 1}
        ok = lambda x: not model.fails({**a, "channels": [{**channel, "contacts_month": x}]}, m)
        lo, hi = 0.0, 100.0 * (m["max_ask"] + profit + 12 * costs)
        if not ok(hi):
            return None
        for _ in range(60):
            mid = (lo + hi) / 2
            lo, hi = (lo, mid) if ok(mid) else (mid, hi)
        return hi
    once, monthly, slow = {"price_once": 1}, {"price": 1, "stay": 1, "churn": 0.05}, {"launch_months": 3, "launch_monthly": costs, "ramp_months": 12}
    kinds = (
        ("Клиент платит один раз, продаём сразу", once),
        ("Клиент платит один раз, 3 месяца подготовки с теми же расходами и год разгона", {**once, **slow}),
        ("Клиент платит каждый месяц, 5% уходит, продаём сразу", monthly),
        ("Клиент платит каждый месяц, 5% уходит, 3 месяца подготовки с теми же расходами и год разгона", {**monthly, **slow}),
    )
    out = [f"Профиль {name}: денег {pitch.num(m['max_ask'])} {m['currency']}, нужная прибыль {pitch.num(profit)} в год, постоянные расходы {pitch.num(costs)} в месяц.", "Сколько новые клиенты каждого месяца должны приносить в месяц после затрат на них:"]
    for title, k in kinds:
        x = least(**k)
        out.append(f"- {title}: " + ("не проходит при любых продажах" if x is None else f"от {pitch.num(round(x, 2) if x < 100 else round(x))} {m['currency']}"))
    return "\n".join([*out, "Это нижняя граница, цена привлечения клиента сюда не входит."])


def rank(p):
    rows = p.get("longlist.json").get("ideas") or []
    if p.errors:
        return print("\n".join(p.errors + ["Сначала создай idea.json с полями mandate и month: по профилю считается ранг"]))
    lost = {k for x in rows for k in (*QUICK, *hired(p)) if k not in (x.get("numbers") or {})}
    if lost:
        return print("В numbers у идей не хватает чисел (в старых списках их не было, допиши): " + ", ".join(sorted(lost)))
    line = lambda s: f"{'держится' if s[0] else '   нет  '}  NPV {pitch.num(s[1]):>9}"
    for s, x in ranked(rows, idea_strength(p)):
        why = "; ".join(model.fails(best(p, x)[1], p.m, float(x["numbers"]["customers"])))
        print(f"{line(s)}  {x['title']}" + (f": {why}" if why else ""))
    for x in (x for x in rows if x.get("out")):
        print(f"отложена  {x['title']}: {x['out']}")
    for s, c in ranked(p.get("gtm.json").get("channels") or [], channel_strength(p)):
        print(f"{line(s)}  канал {c['name']}")


def areas(name, rows):
    """A tournament of areas before any of them is worked out: one line of numbers each, by the same model."""
    p = Plan.__new__(Plan)
    p.m, p.errors = {**RULES, **MANDATES[name]}, []
    for x in rows:
        lost = [k for k in (*QUICK, *hired(p)) if k not in x.get("numbers", {})]
        if not x.get("title") or not x.get("why") or x.get("source") not in p.m["opportunity_sources"] or lost:
            p.err(f"{x.get('title')}: нужны title, source, why (откуда числа) и numbers: {', '.join(lost) or 'все есть'}")
        else:
            check_income(p, x["title"], {k: x["numbers"].get(k, 0) for k in model.INPUTS})
            for c in (x, *(x.get("more") or [])):
                check_facts(p, x["title"], c.get("facts") or {}, "url")
    if len(rows) < p.m["areas_per_round"]:
        p.err(f"нужно не меньше {p.m['areas_per_round']} областей, есть {len(rows)}")
    if p.errors:
        return p.errors, False
    by = lambda x: x["grade"]
    out = []
    for x in rows:
        n = x["numbers"]
        customers = float(n["customers"])
        use, a = best(p, x, by)
        g = fact_grades(x, use, by)
        hoped = best(p, x)
        hard, soft = model.fails(hoped[1], p.m, customers), model.fails(model.corrected(a, g, p.m), p.m, customers)
        npv = strength(p, model.corrected(a, g, p.m))[1]
        if soft and not hard:  # what is worth proving is seen in the channels the guess hopes for
            (use, a), g = hoped, fact_grades(x, hoped[0], by)
            soft = model.fails(model.corrected(a, g, p.m), p.m, customers)
        name = lambda k: k.split(":")[-1] + (f" (канал {use[int(k[0])] + 1})" if ":" in k else "")
        worth = lambda grades: strength(p, model.corrected(a, grades, p.m))[1]
        income = [k for k in g if g[k] and model.gain(k)]  # corrected once, by the worst of them, so they are weighed together
        weight = lambda k: worth({**g, **dict.fromkeys(income if k in income else [k], 1)})
        weak = sorted((k for k, v in g.items() if v and v > 1), key=lambda k: (-weight(k), -g[k]))
        state = 2 if not soft else 1 if not hard else 0
        why = "; ".join(hard) if hard else "с поправкой на источники: " + "; ".join(soft) + ". Источник искать в таком порядке: " + ", ".join(f"{name(k)} {g[k]}" for k in weak) if soft else ""
        out.append(((state, npv), x["title"], why))
    word = ("   нет     ", "не доказано", " держится  ")
    return [f"{word[s[0]]}  NPV с поправкой {pitch.num(s[1]):>9}  {t}" + (f": {why}" if why else "") for s, t, why in sorted(out, reverse=True)], True


def through(name, costs):
    """The same reverse statement through every channel the plans have measured: what one client must bring, by the corrected funnel."""
    m, rows = {**RULES, **MANDATES[name]}, []
    base = {**dict.fromkeys(model.OWN, 0), "fixed_cost": costs, "ramp_months": 1}
    if m.get("hire"):
        base["hour_cost"] = BENCHMARKS[m["hire"]]["value"]
    for d in all_plans():
        q = Plan(d)
        for ch in q.get("gtm.json").get("channels") or []:
            s = {**{k: {"value": v} for k, v in base.items()}, "hours_month": own_hours(q), **channel_spec(q, ch)}
            a, g = model.collapse({k: float(x["value"]) for k, x in s.items()}, m["horizon_months"]), {k: x.get("grade") for k, x in s.items()}
            if m.get("hire"):  # the pace of that plan was the pace of one person: here the whole channel is worked through
                a["channels"][0]["contacts_month"] = a["channels"][0]["audience"] / m["horizon_months"]

            def ok(k):
                return not model.fails(model.corrected({**a, **k}, g, m), m)

            def least(form):
                lo, hi = 0.0, 100.0 * (m["max_ask"] + m.get("min_profit_year", 0) + 12 * costs)
                if not ok(form(hi)):
                    return None
                for _ in range(30):
                    mid = (lo + hi) / 2
                    lo, hi = (lo, mid) if ok(form(mid)) else (mid, hi)
                return hi
            rows.append((least(lambda v: {"price": v, "stay": 1, "churn": 0.05}), least(lambda v: {"price_once": v}), a["channels"][0]["conversion"], ch["name"], q.dir.name))
    say = lambda v: "не проходит" if v is None else f"от {pitch.num(round(v))} {m['currency']}"
    out = [f"- {n} ({plan}), одна продажа на {pitch.num(round(1 / c)) if c else '∞'} контактов: в месяц {say(month)}, один раз {say(once)}"
           for month, once, c, n, plan in sorted(rows, key=lambda r: (r[0] is None, r[0] or 0))]
    return "\n".join(["Через каналы, которые посчитаны в прошлых планах, один клиент должен приносить после затрат на него (5% уходит в месяц, с поправкой на источники, работа на клиента не считается):", *(out or ["- таких планов ещё нет"])])


def main(args):
    cmd, paths = (args or ["help"])[0], [a for a in args[1:] if not a.startswith("--")]
    if cmd == "check":
        bad = 0
        for d in paths or all_plans():
            p = check(d)
            if "--online" in args:
                online(p)
            if p.errors and not paths and settled(p.dir):
                print(f"прежний {p.dir.name}: принят по прежним правилам, здесь не менялся")
                continue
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
        print(through(paths[0], float(paths[1])))
        return 0
    if cmd == "areas" and len(paths) == 2 and paths[0] in MANDATES:
        lines, good = areas(paths[0], json.loads(pathlib.Path(paths[1]).read_text()))
        print("\n".join(lines))
        return 0 if good else 1
    if cmd == "rank" and paths:
        rank(Plan(paths[0]))
        return 0
    if cmd == "open":
        print("\n".join(f"{slug}: {stage}: {decision}" for slug, stage, decision in unfinished()) or "незаконченных планов нет")
        return 0
    if cmd == "gallery":
        out = ROOT / "PITCHES.md"
        out.write_text(gallery(out.read_text() if out.exists() else ""))
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
