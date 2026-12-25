"""A made-up plan that passes every offline rule. Its sources do not exist: it is only for the tests."""
import datetime
import json
import pathlib

RULES = json.loads((pathlib.Path(__file__).resolve().parent.parent / "config/rules.json").read_text())
MONTH = datetime.date.today().strftime("%Y-%m")


def claim(i, text, quote, site, value=None, **more):
    c = {"id": i, "text": text, "quote": quote, "url": f"https://{site}/report", "publisher": site, "published": MONTH, **more}
    return {**c, "value": value, "grade": more.get("grade", 3)} if value is not None else c


def plain(v):
    return f"{v:.6f}".rstrip("0").rstrip(".")


def num(value, claim=None, factor=1, **more):
    """A number of the plan: from a fact times a factor, or without a source."""
    return {"value": value, "why": "оценка", **({"from": [{"claim": claim, "factor": factor}]} if claim else {"untested": True}), **more}


def none():
    return {"value": 0, "why": "такого расхода нет"}


def row(title, source, pattern, k, **change):
    """The client pays 60 to be set up; six in ten stay and pay 49 a month."""
    numbers = {
        "customers": 60000, "price_once": 60 * k, "cost_once": 10 * k, "price": 49 * k, "variable_cost": 9 * k, "stay": 0.6, "churn": 0.03,
        "fixed_cost": 40 * k, "launch_cost": 100 * k, "launch_monthly": 20 * k, "launch_months": 1, "ramp_months": 3, "hours_team": 120, "hours_once": 1, "hours_client": 0.1,
        "contacts_month": 200, "audience": 30000, "conversion": 0.03, "cost_contact": 0.6 * k, "hours_contact": 0.2,
    }
    return {"title": title, "source": source, "pattern": pattern, "channel": "Business Development", "client": "Кофейня", "pays_now": "Списывает запасы", "numbers": {**numbers, **change}}


def longlist(k):
    sources, patterns = RULES["opportunity_sources"]["value"], RULES["business_patterns"]["value"]
    rows = [row(f"Идея {i}", sources[i // 5], patterns[i], k, price=(10 + i // 5) * k) for i in range(35)]
    rows[0] = row("Учёт запасов", sources[0], "Subscription", k)
    rows[0]["facts"] = {x: {"grade": 3, "claim": "waste"} for x in rows[0]["numbers"] if x not in ("customers", "hours_team", "contacts_month")}
    other = {"audience": 30000, "contacts_month": 200, "conversion": 0.0001, "cost_contact": 3 * k, "hours_contact": 0.2, "apart": "другие люди"}
    rows[0]["more"] = [{"channel": x, **other} for x in ("Trade Shows", "Search Engine Optimization")]
    return rows


def circle():
    """Every channel of the book, the three promising ones in the column A."""
    inner = ("Business Development", "Trade Shows", "Search Engine Optimization")
    return [{"kind": x, "column": "A" if x in inner else "C", "why": "проверили"} for x in RULES["traction_channels"]["value"]]


def files(scale=1, mandate="start"):
    """`scale` multiplies every amount of money, so one plan tests a budget of a dollar and of billions."""
    k = scale
    return {
        "claims/ideas.json": [
            claim("cafes", "Кофеен в регионе", "There are 60,000 independent cafes in the region", "stats.example", 60000, critical=True, confirmed_by="cafes2"),
            claim("cafes2", "Кофеен, вторая оценка", "about 58 500 independent cafes operate today", "trade.example", 58500),
            claim("waste", "Потери запасов", f"cafes lose {plain(140 * k)} euros of stock every month", "food.example", 140 * k),
        ],
        "longlist.json": {"field": "Кофейни", "ideas": longlist(k)},
        "idea.json": {
            "mandate": mandate, "month": MONTH, "chosen": "Учёт запасов",
            "title": "Учёт запасов для кофеен", "customer": "Владелец одной-трёх кофеен", "problem": "Запасы портятся", "today": "Таблица",
            "solution": "Прогноз закупки", "why_now": "Кассы открыли доступ к данным", "spend_claims": ["waste"], "customers_claim": "cafes",
            "why": "самая большая NPV",
        },
        "claims/market.json": [claim("machines", "Кофемашин у независимых кофеен", "independents run 126,000 espresso machines", "machines.example", 126000)],
        "market.json": {
            "segment": "Независимые кофейни", "customers_claim": "cafes", "reachable_share": {"value": 0.5, "why": "есть облачная касса", "untested": True},
            "cross_check": {"kind": "customers", "claim": "machines", "factor": 0.5, "why": "в среднем две машины на кофейню"},
            "drivers": [{"text": "Рост цен на зерно", "claims": ["waste"]}],
        },
        "claims/gtm.json": [
            claim("tills", "Кофеен с кассой партнёра", "our tills work in 30,000 cafes", "till.example", 30000),
            claim("reply", "Отвечают на письмо партнёра", "20 percent of owners reply to a partner offer", "mail.example", 0.2, scale=0.01),
            claim("trial", "Платят после пробы", "15 percent of trials become paying", "trial.example", 0.15, scale=0.01),
        ],
        "gtm.json": {
            "buyer": "Владелец", "use": ["Партнёры касс"], "hours_month": {"value": 120, "why": "30 часов в неделю"}, "mvp": "Прогноз по пяти товарам", "team": ["Продажи"],
            "all_channels": circle(),
            "channels": [
                {
                    "name": name, "kind": kind, "audience": num(30000, "tills", per="total"), "contacts_month": {"value": 200, "why": "сколько успеваем"},
                    "cost_contact": num(cost * k), "cost_client": none(), "hours_contact": num(0.2),
                    "apart": "другие люди", "steps": [{"name": "Отвечает", **num(0.2, "reply")}, {"name": "Платит", **num(0.15, "trial")}],
                } for name, kind, cost in (("Партнёры касс", "Business Development", 0.6), ("Выставки", "Trade Shows", 3), ("Поиск", "Search Engine Optimization", 2))
            ],
            "milestones": [{"month": 3, "goal": "Партнёр подписан", "share": 0.2, "stop": "партнёр отказал"}, {"month": 12, "goal": "Партнёр приводит клиентов", "share": 0.4, "stop": "дорогой клиент"}, {"month": 24, "goal": "Выход в плюс", "share": 0.4, "stop": "отток"}],
        },
        "claims/competitors.json": [claim("rival", "Цена конкурента", f"plans start at {plain(79 * k)} euros per month", "rival.example", 79 * k), claim("setup", "Настройка у конкурента", f"setup costs {plain(90 * k)} euros", "rival.example", 90 * k)],
        "competitors.json": {
            "criteria": ["Прогноз", "Без ввода", "Цена"], "us": ["да", "да", "{a:price}"], "difference": "Закупка без ввода руками", "why_hard_to_copy": "Данные поставщиков",
            "rows": [
                {"name": "Складская система", "kind": "direct", "scores": ["да", "нет", "{c:rival}"], "claims": ["rival"]},
                {"name": "Модуль кассы", "kind": "direct", "scores": ["нет", "да", "входит"], "claims": ["rival"]},
                {"name": "Таблица", "kind": "substitute", "scores": ["нет", "нет", "ноль"], "claims": ["waste"]},
                {"name": "Ничего не делать", "kind": "nothing", "scores": ["нет", "да", "ноль"], "claims": ["waste"]},
            ],
        },
        "claims/customers.json": [],
        "customers.json": {
            "jobs": ["Не остаться без молока"], "triggers": ["Открыли вторую точку"], "reasons_not_to_buy": ["Привыкли к таблице"],
            "price_anchors": [{"name": "Складская система", "claim": "rival", "factor": 1, "per": "month", "why": "цена в месяц"}, {"name": "Складская система", "claim": "setup", "factor": 1, "per": "once", "why": "настройка у конкурента"}],
        },
        "claims/finance.json": [claim("churn", "Отток", "small business software loses 3 percent of clients a month", "saas.example", 0.03, scale=0.01), claim("stay", "Остаются после настройки", "60 percent of clients take the monthly plan", "stay.example", 0.6, scale=0.01)],
        "assumptions.json": {
            "price_once": num(60 * k, "setup", 60 / 90), "cost_once": num(10 * k), "price": num(49 * k, "rival", 49 / 79), "variable_cost": num(9 * k),
            "stay": num(0.6, "stay"), "churn": num(0.03, "churn"), "fixed_cost": num(40 * k), "launch_cost": num(100 * k), "launch_monthly": num(20 * k), "launch_months": num(1), "ramp_months": num(3),
            "hours_once": num(1), "hours_client": num(0.1), "referral": none(), "repeat": none(), "back_months": none(),
        },
        "risks.json": [{"name": n, "input": a, "stressed": s, "stop_rule": r, "response": "сменить канал"} for n, a, s, r in (
            ("Не платят", "conversion", 0.01, "Партнёр не приводит клиентов"), ("Дорогой контакт", "cost_contact", 5, "Дороже предела два месяца"), ("Быстро уходят", "churn", 0.06, "Отток выше предела квартал"),
            ("Касса скопирует", "price", 30, "Прогноз у двух касс"), ("Дорогая команда", "fixed_cost", 25000, "Затраты выше предела"))],
        "audit.json": {"claims": [], "premortem": ["Кассы закрыли доступ"], "optimism": "Темп продаж снижен"},
        "claims/committee.json": [claim("churn2", "Отток, худший случай", "cafes cancel at 5 percent a month", "churn.example", 0.05, scale=0.01)],
        "committee.json": {"for": "Потери дороже подписки", "against": "Зависим от касс", "objections": [
            {"role": "клиент", "text": "кафе уходят чаще", "input": "churn", "value": 0.05, "claims": ["churn2"]},
            *({"role": r, "text": "касса может сделать сама"} for r in ("конкурент", "продавец", "финансист", "юрист"))]},
        "pitch.json": {"title": "Учёт запасов для кофеен", "one_liner": "Кофейня знает, что закончится завтра", "problem": "Кофейня теряет {c:waste} денег запасов в месяц, потому что закупает на глаз.", "solution": "Сервис сам составляет заказ по данным кассы.", "why_now": "кассы открыли доступ к данным.", "team": ["продажи кофейням", "интеграции касс"]},
    }


def write(folder, data):
    root = pathlib.Path(folder)
    for name, d in data.items():
        f = root / name
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps(d, ensure_ascii=False))
    return root
