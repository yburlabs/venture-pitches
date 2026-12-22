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


def files(scale=1, mandate="start"):
    """`scale` multiplies every amount of money, so one plan tests a budget of a dollar and of billions."""
    k = scale
    return {
        "claims/ideas.json": [
            claim("cafes", "Кофеен в регионе", "There are 60,000 independent cafes in the region", "stats.example", 60000, critical=True, confirmed_by="cafes2"),
            claim("cafes2", "Кофеен, вторая оценка", "about 58 500 independent cafes operate today", "trade.example", 58500),
            claim("waste", "Потери запасов", f"cafes lose {plain(140 * k)} euros of stock every month", "food.example", 140 * k),
        ],
        "idea.json": {
            "mandate": mandate,
            "title": "Учёт запасов для кофеен", "customer": "Владелец одной-трёх кофеен", "problem": "Запасы портятся", "today": "Таблица",
            "solution": "Прогноз закупки", "why_now": "Кассы открыли доступ к данным", "spend_claims": ["waste"], "method": "Jobs to be done",
            "rejected": [{"title": f"Идея {x}", "reason": "нет плательщика"} for x in "АБВГ"],
            "screen": {"price": 49 * k, "variable_cost": 9 * k, "fixed_cost": 40 * k, "customers_claim": "cafes", "why": "цена ниже потерь"},
        },
        "claims/market.json": [
            claim("spend", "Траты на учёт", f"operators spend {plain(36 * k)} million euros a year on stock software", "market.example", 36000000 * k, scale=1000000, critical=True, confirmed_by="spend2"),
            claim("spend2", "Траты, вторая оценка", f"the category reached {plain(33 * k)} million euros", "analyst.example", 33000000 * k, scale=1000000),
        ],
        "claims/competitors.json": [claim("rival", "Цена конкурента", f"plans start at {plain(79 * k)} euros per month", "rival.example", 79 * k)],
        "claims/customers.json": [],
        "claims/gtm.json": [],
        "market.json": {
            "segment": "Независимые кофейни", "customers_claim": "cafes", "reachable_share": {"value": 0.5, "why": "есть облачная касса"},
            "top_down_claim": "spend", "top_down_share": {"value": 0.5, "why": "доля кофеен"}, "drivers": [{"text": "Рост цен на зерно", "claims": ["waste"]}],
        },
        "competitors.json": {
            "criteria": ["Прогноз", "Без ввода", "Цена"], "us": ["да", "да", "{a:price}"], "difference": "Закупка без ввода руками", "why_hard_to_copy": "Данные поставщиков",
            "rows": [
                {"name": "Складская система", "kind": "direct", "scores": ["да", "нет", "{c:rival}"], "claims": ["rival"]},
                {"name": "Модуль кассы", "kind": "direct", "scores": ["нет", "да", "входит"], "claims": ["rival"]},
                {"name": "Таблица", "kind": "substitute", "scores": ["нет", "нет", "ноль"], "claims": ["waste"]},
                {"name": "Ничего не делать", "kind": "nothing", "scores": ["нет", "да", "ноль"], "claims": ["waste"]},
            ],
        },
        "customers.json": {"jobs": ["Не остаться без молока"], "current_spend_claims": ["waste"], "hypotheses": ["Внесут предоплату"], "interview_guide": ["Как заказывали в прошлый раз?"], "demand_test": {"action": "Страница с предоплатой", "success": "20 предоплат", "days": 30}, "live_evidence": []},
        "gtm.json": {
            "buyer": "Владелец", "channel": "Партнёры касс", "steps": ["Подключить кассу"], "mvp": "Прогноз по пяти товарам", "team": ["Продажи"],
            "milestones": [{"month": 3, "goal": "Предоплаты получены", "share": 0.2, "stop": "нет предоплат"}, {"month": 12, "goal": "Партнёр приводит клиентов", "share": 0.4, "stop": "дорогой клиент"}, {"month": 24, "goal": "Выход в плюс", "share": 0.4, "stop": "отток"}],
        },
        "claims/finance.json": [claim("churn", "Отток", "small business software loses 3 percent of clients a month", "saas.example", 0.03, scale=0.01)],
        "assumptions.json": {
            key: {"value": v * m, "worst": w * m, "best": b * m, "why": "оценка", **({"claims": [c]} if c else {"untested": True})}
            for key, v, w, b, c, m in (
                ("price", 49, 42, 55, "rival", k), ("variable_cost", 9, 12, 7, None, k), ("churn", 0.03, 0.04, 0.02, "churn", 1), ("cac", 20, 30, 12, None, k),
                ("fixed_cost", 40, 60, 30, None, k), ("new_clients", 3, 2, 4, None, 1), ("ramp_months", 3, 6, 2, None, 1), ("launch_cost", 300, 450, 200, None, k), ("launch_months", 0, 0, 0, None, 1))
        },
        "risks.json": [{"name": n, "assumption": a, "stressed": s, "stop_rule": r, "response": "сменить канал"} for n, a, s, r in (
            ("Не платят", "new_clients", 40, "Нет предоплат за месяц"), ("Дорогой клиент", "cac", 500, "Дороже предела два месяца"), ("Быстро уходят", "churn", 0.06, "Отток выше предела квартал"),
            ("Касса скопирует", "price", 30, "Прогноз у двух касс"), ("Дорогая команда", "fixed_cost", 25000, "Затраты выше предела"))],
        "audit.json": {"claims": [], "premortem": ["Кассы закрыли доступ"], "optimism": "Темп продаж снижен"},
        "committee.json": {"for": "Потери дороже подписки", "against": "Зависим от касс", "votes": [{"role": r, "vote": v, "reason": "по порогам"} for r, v in (("защитник", "за"), ("критик", "против"), ("финансист", "за"), ("клиент", "за"), ("оператор", "против"))]},
        "pitch.json": {"title": "Учёт запасов для кофеен", "one_liner": "Кофейня знает, что закончится завтра", "problem": "Кофейня теряет {c:waste} денег запасов в месяц, потому что закупает на глаз.", "solution": "Сервис сам составляет заказ по данным кассы.", "why_now": "кассы открыли доступ к данным.", "team": ["продажи кофейням", "интеграции касс"]},
    }


def write(folder, data):
    root = pathlib.Path(folder)
    for name, d in data.items():
        f = root / name
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps(d, ensure_ascii=False))
    return root
