"""A made-up plan that passes every offline rule. Its sources do not exist: it is only for the tests."""
import datetime
import json
import pathlib

MONTH = datetime.date.today().strftime("%Y-%m")


def claim(i, text, quote, site, value=None, **more):
    c = {"id": i, "text": text, "quote": quote, "url": f"https://{site}/report", "publisher": site, "published": MONTH, **more}
    return {**c, "value": value} if value is not None else c


def plain(v):
    return f"{v:.6f}".rstrip("0").rstrip(".")


def num(value, worst, best, claim=None, factor=1, **more):
    """A number with its spread: from a fact times a factor, or without a source."""
    return {"value": value, "worst": worst, "best": best, "why": "оценка", **({"from": [{"claim": claim, "factor": factor}]} if claim else {"untested": True}), **more}


def row(title, angle, k, **change):
    numbers = {
        "customers": 60000, "price": 49 * k, "variable_cost": 9 * k, "churn": 0.03, "fixed_cost": 40 * k, "launch_cost": 100 * k, "launch_months": 1, "ramp_months": 3,
        "contacts_month": 200, "audience": 30000, "conversion": 0.03, "cost_contact": 0.6 * k, "cost_client": 0,
    }
    return {"title": title, "angle": angle, "channel": "партнёры касс", "income": "подписка", "client": "Кофейня", "pays_now": "Списывает запасы", "numbers": {**numbers, **change}}


def files(scale=1, mandate="start"):
    """`scale` multiplies every amount of money, so one plan tests a budget of a dollar and of billions."""
    k = scale
    return {
        "claims/ideas.json": [
            claim("cafes", "Кофеен в регионе", "There are 60,000 independent cafes in the region", "stats.example", 60000, critical=True, confirmed_by="cafes2"),
            claim("cafes2", "Кофеен, вторая оценка", "about 58 500 independent cafes operate today", "trade.example", 58500),
            claim("waste", "Потери запасов", f"cafes lose {plain(140 * k)} euros of stock every month", "food.example", 140 * k),
        ],
        "longlist.json": {"field": "Кофейни", "ideas": [row("Учёт запасов", "работа клиента", k)] + [
            row(f"Идея {i}", ("перемена", "дорогая замена", "перенос", "жалобы")[i % 4], k, price=(10 + i) * k) | {"channel": ("поиск", "письма", "партнёры касс", "площадка")[i % 4], "income": ("подписка", "услуга", "разовая продажа")[i % 3]} for i in range(1, 30)]},
        "idea.json": {
            "mandate": mandate, "chosen": "Учёт запасов",
            "title": "Учёт запасов для кофеен", "customer": "Владелец одной-трёх кофеен", "problem": "Запасы портятся", "today": "Таблица",
            "solution": "Прогноз закупки", "why_now": "Кассы открыли доступ к данным", "spend_claims": ["waste"], "customers_claim": "cafes",
            "method": "Jobs to be done", "why": "самый большой запас прочности",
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
            "buyer": "Владелец", "main": "Партнёры касс", "hours_month": {"value": 60, "why": "15 часов в неделю"}, "mvp": "Прогноз по пяти товарам", "team": ["Продажи"],
            "channels": [
                {
                    "name": name, "hours_contact": 0.2, "audience": num(30000, 20000, 40000, "tills", per="total"), "contacts_month": num(200, 100, 250),
                    "cost_contact": num(cost * k, 2 * cost * k, cost * k / 2), "cost_client": num(0, 5 * k, 0),
                    "steps": [{"name": "Отвечает", **num(0.2, 0.15, 0.25, "reply")}, {"name": "Платит", **num(0.15, 0.1, 0.2, "trial")}],
                } for name, cost in (("Партнёры касс", 0.6), ("Выставки", 3), ("Поиск", 2))
            ],
            "milestones": [{"month": 3, "goal": "Партнёр подписан", "share": 0.2, "stop": "партнёр отказал"}, {"month": 12, "goal": "Партнёр приводит клиентов", "share": 0.4, "stop": "дорогой клиент"}, {"month": 24, "goal": "Выход в плюс", "share": 0.4, "stop": "отток"}],
        },
        "claims/competitors.json": [claim("rival", "Цена конкурента", f"plans start at {plain(79 * k)} euros per month", "rival.example", 79 * k)],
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
            "price_anchors": [{"claim": "waste", "factor": 1, "why": "потери в месяц"}, {"claim": "rival", "factor": 1, "why": "цена в месяц"}],
        },
        "claims/finance.json": [claim("churn", "Отток", "small business software loses 3 percent of clients a month", "saas.example", 0.03, scale=0.01)],
        "assumptions.json": {
            "price": num(49 * k, 40 * k, 55 * k, "rival", 49 / 79), "variable_cost": num(9 * k, 18 * k, 7 * k), "churn": num(0.03, 0.04, 0.02, "churn"), "fixed_cost": num(40 * k, 80 * k, 30 * k),
            "launch_cost": num(100 * k, 200 * k, 80 * k), "launch_months": num(1, 2, 1), "ramp_months": num(3, 6, 2),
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
