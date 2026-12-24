"""Checks a plan, decides its gates and draws its pitch.

  python3 tools/plan.py check [plans/<slug> ...] [--online]   every rule; --online also finds each quote at its source
  python3 tools/plan.py status plans/<slug>                   the stage and the gate decisions, as JSON
  python3 tools/plan.py model plans/<slug>                    writes model.json
  python3 tools/plan.py pitch plans/<slug>                    writes pitch.svg
  python3 tools/plan.py gallery                               writes PITCHES.md (CI does it on main, never a plan)
A gate that says "kill" is a good result and passes the check. Only a broken rule fails it.
"""
import datetime
import html
import json
import os
import pathlib
import re
import subprocess
import sys
import tempfile
import urllib.parse
import urllib.request

import model
import pitch

HOME = pathlib.Path(__file__).resolve().parent.parent
# CI runs the rules of the main branch on the plans of a pull request: PLANS_ROOT names the pull request's folder.
ROOT = pathlib.Path(os.environ.get("PLANS_ROOT") or HOME)
RULES = json.loads((HOME / "config/rules.json").read_text())
# One file per budget. A plan names its own, so a new budget never changes an old decision.
MANDATES = {f.stem: json.loads(f.read_text()) for f in (HOME / "config/mandates").glob("*.json")}
STAGES = {
    "idea": ["idea.json", "claims/ideas.json"],
    "research": ["market.json", "claims/market.json", "competitors.json", "claims/competitors.json", "customers.json", "claims/customers.json", "gtm.json", "claims/gtm.json"],
    "finance": ["assumptions.json", "risks.json", "model.json", "claims/finance.json"],
    "audit": ["audit.json"],
    "committee": ["committee.json", "pitch.json", "pitch.svg"],
}
ROLES = {"защитник", "критик", "финансист", "клиент", "оператор"}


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
        # Enough to live on, when the mandate says so, and to return the whole budget in time.
        self.profit = max(self.m.get("min_profit_year", 0), self.m["max_ask"] * 12 / self.m["max_payback_months"])
        self.claims = {}
        for name in sorted(n for n in self.data if n.startswith("claims/")):
            for c in self.data[name]:
                if c.get("id") in self.claims:
                    self.err(f"факт {c.get('id')} описан дважды")
                self.claims[c.get("id")] = c

    def err(self, text):
        self.errors.append(text)

    def get(self, name):
        return self.data.get(name, {})

    def has(self, stage):
        return all((self.dir / f).exists() for f in STAGES[stage])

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
            v = {"c": lambda: self.claims[key]["value"], "a": lambda: self.get("assumptions.json")[key]["value"], "m": lambda: self.get("model.json")[key]}[kind]()
            return pitch.num(v)
        try:
            return re.sub(r"\{([cam]):([\w-]+)\}", sub, raw)
        except (KeyError, TypeError):
            self.err(f"неизвестная ссылка на число: {raw}")
            return raw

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
    return ".".join(urllib.parse.urlparse(url).netloc.lower().removeprefix("www.").split(".")[-2:])


def check_claims(p):
    today = datetime.date.today()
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
            if age < 0 or (age > p.m["max_claim_age_months"] and not c.get("why_old")):
                p.err(f"{w}: дата {c['published']} вне срока; для старого источника нужно why_old")
        except ValueError:
            p.err(f"{w}: published в виде ГГГГ-ММ")
        if c.get("critical"):
            other = p.claims.get(c.get("confirmed_by"))
            if other is None or other is c or host(other.get("url", "")) == host(c["url"]) or other.get("publisher") == c["publisher"]:
                p.err(f"{w}: важный факт должен подтверждать факт другого издателя (confirmed_by)")


def check_idea(p):
    d = p.get("idea.json")
    p.need("idea", d, "mandate", "title", "customer", "problem", "today", "solution", "why_now", "spend_claims", "method", "rejected", "screen")
    p.known("idea", d.get("spend_claims"))
    if len(d.get("rejected") or []) < 4:
        p.err("idea: нужно не меньше четырёх отклонённых идей с причинами")
    for r in d.get("rejected") or []:
        p.need("idea.rejected", r, "title", "reason")
    s = d.get("screen") or {}
    if p.need("idea.screen", s, "price", "fixed_cost", "customers_claim", "why") and "variable_cost" not in s:
        p.err("idea.screen: нет variable_cost")


def payments(p):
    """Payments of one client a year: 12 for a subscription, 1 for a purchase made once."""
    return p.get("idea.json")["screen"].get("payments_year", 12)


def clients_needed(p):
    s = p.get("idea.json")["screen"]
    margin = s["price"] - s["variable_cost"]
    return None if margin <= 0 else (p.profit + s["fixed_cost"] * 12) / margin / payments(p)


def market_sizes(p):
    m, a = p.get("market.json"), p.get("assumptions.json")
    price = float(a["price"]["value"]) if a.get("price") else float(p.get("idea.json")["screen"]["price"])
    n, top = p.value("market", m.get("customers_claim")), p.value("market", m.get("top_down_claim"))
    if n is None or top is None:
        return None
    reach, cut = float(m["reachable_share"]["value"]), float(m["top_down_share"]["value"])
    return {"customers": n, "reachable": n * reach, "bottom_up": n * reach * price * payments(p), "top_down": top * cut}


def check_research(p):
    """Four scopes work side by side, so each file is checked as soon as it is there."""
    m = p.get("market.json")
    if "market.json" in p.data and p.need("market", m, "segment", "customers_claim", "reachable_share", "top_down_claim", "top_down_share", "drivers"):
        for k in ("reachable_share", "top_down_share"):
            if p.need(f"market.{k}", m[k], "value", "why") and not 0 < m[k]["value"] <= 1:
                p.err(f"market.{k}: доля от 0 до 1")
        for k in ("customers_claim", "top_down_claim"):
            if not p.claims.get(m[k], {}).get("critical"):
                p.err(f"market.{k}: размер рынка — важный факт, нужен critical и второе подтверждение")
        for d in m["drivers"]:
            p.need("market.drivers", d, "text", "claims")
            p.known("market.drivers", d.get("claims"))
        market_sizes(p)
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
    k = p.get("customers.json")
    if "customers.json" in p.data and p.need("customers", k, "jobs", "current_spend_claims", "hypotheses", "interview_guide", "demand_test"):
        p.known("customers", k["current_spend_claims"])
        p.need("customers.demand_test", k["demand_test"], "action", "success", "days")
        if "live_evidence" not in k:
            p.err("customers: нужно поле live_evidence, пустое, если живых клиентов не спрашивали")
        for e in k.get("live_evidence") or []:
            p.err("customers.live_evidence: агент не может заявить разговор с клиентом; его вносит человек отдельным изменением проверок")
    g = p.get("gtm.json")
    if "gtm.json" in p.data and p.need("gtm", g, "buyer", "channel", "steps", "mvp", "team", "milestones"):
        if abs(sum(x.get("share", 0) for x in g["milestones"]) - 1) > 1e-6:
            p.err("gtm: доли денег по вехам в сумме не дают 1")
        for x in g["milestones"]:
            p.need("gtm.milestones", x, "month", "goal", "share", "stop")


def check_finance(p):
    a = p.get("assumptions.json")
    if set(a) != set(model.KEYS):
        p.err(f"assumptions: нужны ровно {', '.join(model.KEYS)}")
        return
    for k, (_, worse) in model.KEYS.items():
        x = a[k]
        if any(not isinstance(x.get(f), (int, float)) or x[f] < 0 for f in ("value", "worst", "best")) or not x.get("why"):
            p.err(f"assumptions.{k}: нужны value, worst, best от нуля и why")
            return
        if (x["worst"] - x["value"]) * worse < 0 or (x["best"] - x["value"]) * worse > 0:
            p.err(f"assumptions.{k}: worst должен быть хуже value, best лучше")
        if not x.get("claims") and not x.get("untested"):
            p.err(f"assumptions.{k}: нужен факт в claims или честная пометка untested: true")
        p.known(f"assumptions.{k}", x.get("claims"))
    if a["churn"]["worst"] > 1 or a["churn"]["best"] <= 0:
        p.err("assumptions: отток больше 0 и не больше 1 (1: разовая покупка)")
        return
    fresh = model.build(a, p.m)
    if p.get("model.json") != fresh:
        p.err("model.json не совпал с пересчётом: запусти tools/plan.py model")
    r = p.get("risks.json")
    if len(r) != 5:
        p.err("risks: ровно пять рисков")
    for x in r:
        if p.need("risks", x, "name", "assumption", "stressed", "stop_rule", "response") and x["assumption"] not in model.KEYS:
            p.err(f"risks: нет допущения {x['assumption']}")


def check_audit(p):
    rows = p.get("audit.json").get("claims") or []
    seen = {r.get("id"): r for r in rows}
    for cid, c in p.claims.items():
        r = seen.get(cid)
        if r is None:
            p.err(f"аудит: не проверен факт {cid}")
        elif r.get("verdict") not in ("supported", "partly", "unsupported") or not r.get("note"):
            p.err(f"аудит {cid}: нужен verdict и note")
    p.need("audit", p.get("audit.json"), "premortem", "optimism")


def check_committee(p):
    c = p.get("committee.json")
    if p.need("committee", c, "for", "against", "votes"):
        if {v.get("role") for v in c["votes"]} != ROLES or len(c["votes"]) != 5:
            p.err(f"committee: по одному голосу от ролей {', '.join(sorted(ROLES))}")
        for v in c["votes"]:
            if v.get("vote") not in ("за", "против") or not v.get("reason"):
                p.err("committee: vote «за» или «против» и reason")
    t = p.get("pitch.json")
    p.need("pitch", t, "title", "one_liner", "problem", "solution", "why_now", "team")
    p.no_digits("pitch", t)
    for name, keys in (("competitors.json", ("criteria", "us", "rows")), ("risks.json", None), ("gtm.json", ("milestones",))):
        d = p.get(name)
        for x in ([d[k] for k in keys] if keys else [d]):
            shown = [{k: v for k, v in r.items() if k in ("name", "scores", "goal", "stop_rule")} if isinstance(r, dict) else r for r in x]
            p.no_digits(name, shown)
    if p.errors:
        return
    svg, problems = pitch.draw(p, p.m, gates(p), market_sizes(p))
    for x in problems:
        p.err(f"экран: {x}")
    if (p.dir / "pitch.svg").read_text() != svg:
        p.err("pitch.svg не совпал со сборкой: запусти tools/plan.py pitch")


def gates(p, until="committee"):
    """Go or kill for each finished stage up to `until`, by the mandate alone."""
    out = {}
    ready = lambda s: list(STAGES).index(s) <= list(STAGES).index(until) and p.has(s)
    m = p.m
    if ready("idea"):
        s = p.get("idea.json")["screen"]
        n, need = p.value("idea.screen", s["customers_claim"]), clients_needed(p)
        kill = need is None or n is None or need > n * m["max_market_share"]
        why = "маржа не положительна" if need is None else f"для прибыли нужно {pitch.num(need)} клиентов, предел {pitch.num((n or 0) * m['max_market_share'])}"
        out["idea"] = {"decision": "kill" if kill else "go", "why": why}
    if ready("research"):
        s, need = market_sizes(p), clients_needed(p)
        ratio = max(s["bottom_up"], s["top_down"]) / max(1e-9, min(s["bottom_up"], s["top_down"])) if s else float("inf")
        apart = ratio > m["max_market_estimates_ratio"]
        kill = apart or need > s["reachable"] * m["max_market_share"]
        why = f"оценки рынка расходятся в {ratio:.1f} раза" if apart else f"нужно {pitch.num(need)} клиентов, предел {pitch.num(s['reachable'] * m['max_market_share'])}"
        out["research"] = {"decision": "kill" if kill else "go", "why": why}
    if ready("finance"):
        f = p.get("model.json")
        bad = []
        if f["npv_p50"] < 0:
            bad.append("стоимость в середине сценариев ниже нуля")
        if f["margin"] <= 0 or (f["ltv_cac"] is not None and f["ltv_cac"] < m["min_ltv_cac"]):
            bad.append(f"доход с клиента меньше {m['min_ltv_cac']} цен привлечения")
        if f["break_even_month"] is None or f["break_even_month"] > m["max_break_even_months"]:
            bad.append("поздний выход в плюс")
        if f["ask"] > m["max_ask"]:
            bad.append("нужно больше денег, чем есть")
        s = market_sizes(p)
        if s and f["clients_end"] > s["reachable"]:
            bad.append("в модели больше клиентов, чем доступно")
        out["finance"] = {"decision": "kill" if bad else "go", "why": "; ".join(bad) or "все пороги пройдены"}
    if ready("audit"):
        verdicts = {r.get("id"): r.get("verdict") for r in p.get("audit.json").get("claims") or []}
        back = [i for i, c in p.claims.items() if verdicts.get(i) == "unsupported" or (c.get("critical") and verdicts.get(i) != "supported")]
        out["audit"] = {"decision": "return" if back else "go", "why": "вернуть факты: " + ", ".join(back) if back else "факты приняты"}
    if ready("committee"):
        yes = sum(v["vote"] == "за" for v in p.get("committee.json")["votes"])
        ok = yes >= m["min_votes_for"]
        out["committee"] = {"decision": "go" if ok else "kill", "why": f"голосов за: {yes} из 5"}
    return out


CHECKS = {"idea": check_idea, "research": check_research, "finance": check_finance, "audit": check_audit, "committee": check_committee}


def check(path):
    p = Plan(path)
    names = list(STAGES)
    last = max((i for i, s in enumerate(names) if any((p.dir / f).exists() for f in STAGES[s])), default=-1)
    if last < 0:
        p.err("нет файлов этапа idea")
    check_claims(p)
    for i, s in enumerate(names[: last + 1]):
        missing = [f for f in STAGES[s] if not (p.dir / f).exists()]
        if missing and not (s == "research" and i == last):
            p.err(f"этап {s}: нет файлов {', '.join(missing)}")
            continue
        try:
            CHECKS[s](p)
        except (KeyError, TypeError, ValueError, AttributeError, ZeroDivisionError, AssertionError) as e:
            p.err(f"этап {s}: неверная форма данных: {type(e).__name__} {e}")
        if not p.errors and i < last and gates(p, s)[s]["decision"] != "go":
            p.err(f"этап {s} не пройден, дальше идти нельзя: {gates(p, s)[s]['why']}")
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


def online(p):
    """A quote must stand at its address, or in the archived copy named by archive_url."""
    for cid, c in p.claims.items():
        seen = []
        for url in filter(None, (c.get("url"), c.get("archive_url"))):
            if not url.startswith(("https://", "http://")):
                continue
            try:
                req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (compatible; quote-check)"})
                with urllib.request.urlopen(req, timeout=40) as r:
                    text = plain(r.read(20_000_000), r.headers.get("Content-Type", ""), url)
                if squash(c["quote"]) in squash(text):
                    break
                seen.append("цитаты нет на странице")
            except Exception as e:
                seen.append(f"{type(e).__name__}: {e}")
        else:
            p.err(f"источник факта {cid}: {'; '.join(seen)}. Дай точную цитату или archive_url")


def all_plans():
    return sorted(d for d in (ROOT / "plans").iterdir() if d.is_dir())


def gallery():
    rows, shown = [], []
    for d in all_plans():
        p = check(d)
        if p.errors:
            continue
        title = p.get("idea.json")["title"]
        g = gates(p)
        dead = next(((s, x) for s, x in g.items() if x["decision"] == "kill"), None)
        if p.has("committee"):
            shown.append(f"## {title}\n\n{'Проверить спрос' if dead is None else 'Отказ'}: {g['committee']['why']}\n\n![{title}](plans/{d.name}/pitch.svg)\n")
        elif dead:
            rows.append(f"| {title} | {dead[0]} | {dead[1]['why']} |")
    out = "# Питчи\n\nФайл собирает CI после каждого слияния.\n\n" + "\n".join(shown)
    if rows:
        out += "\n## Остановлены раньше\n\n| Идея | Этап | Причина |\n|---|---|---|\n" + "\n".join(rows) + "\n"
    return out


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
        m = model.build(p.get("assumptions.json"), p.m)
        (p.dir / "model.json").write_text(json.dumps(m, ensure_ascii=False) + "\n")
        return 0
    if cmd == "pitch" and paths:
        p = Plan(paths[0])
        (p.dir / "pitch.svg").touch()
        svg, problems = pitch.draw(p, p.m, gates(p), market_sizes(p))
        (p.dir / "pitch.svg").write_text(svg)
        print("\n".join(problems + p.errors) or "экран собран")
        return 1 if problems or p.errors else 0
    if cmd == "gallery":
        (ROOT / "PITCHES.md").write_text(gallery())
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
