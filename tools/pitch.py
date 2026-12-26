"""Draws the pitch: one 1440 x 780 picture, the same bytes for the same data. Text that does not fit is an error."""
from html import escape

W, H = 1440, 780
INK, MINT, GREEN, GREY = "#0b0d0c", "#b8f5d0", "#2fae6d", "#66706a"
NARROW, WIDE = set("ijlrtI1.,:;!|'()[] гт"), set("mwMWжмшщыюфЖМШЩЫЮФД@%")


def num(v):
    """Three digits at least, whatever the size: 0,004, 49, 1 250, 3,4 млн, 5 млрд."""
    v = float(v)
    for size, word in ((1e12, " трлн"), (1e9, " млрд"), (1e6, " млн")):
        if abs(v) >= size * 0.9995:
            return f"{v / size:.3g}".replace(".", ",") + word
    if abs(v) >= 1000:
        return f"{round(v):,}".replace(",", " ")
    s = f"{v:.2f}" if abs(v) >= 1 or v == 0 else f"{v:.6f}" if abs(v) < 1e-3 else f"{float(f'{v:.2g}'):f}"
    return (s.rstrip("0").rstrip(".") or "0").replace(".", ",")


def money(v):
    """A plan is not exact to the cent."""
    return num(round(v) if abs(v) >= 100 else v)


def index(m):
    """The profitability index of a plan in words."""
    return "Вложений не нужно" if m["index"] is None else f"Индекс доходности {num(float(format(m['index'], '.2g')))}"


def width(text, size):
    return sum(0.36 if c in NARROW else 0.92 if c in WIDE else 0.7 if c.isupper() else 0.585 for c in text) * size


class Canvas:
    def __init__(self):
        self.out, self.bad = [], []

    def rect(self, x, y, w, h, fill, extra=""):
        self.out.append(f'<rect x="{x:.1f}" y="{y:.1f}" width="{max(0, w):.1f}" height="{h:.1f}" fill="{fill}" {extra}/>')

    def line(self, x1, y1, x2, y2, color="#c9d0cb"):
        self.out.append(f'<path d="M{x1:.1f} {y1:.1f}L{x2:.1f} {y2:.1f}" stroke="{color}"/>')

    def text(self, x, y, s, size=14, bold=False, room=None, color=INK, lines=1):
        """Wraps to `lines` lines inside `room`; what is left over is reported."""
        s, rows = str(s), [""]
        k = 1.06 if bold else 1
        for word in s.split(" "):
            t = (rows[-1] + " " + word).strip()
            if room and rows[-1] and width(t, size) * k > room:
                rows.append(word)
            else:
                rows[-1] = t
        if len(rows) > lines or (room and any(width(r, size) * k > room for r in rows)):
            self.bad.append(f"не помещается, сократи: {s}")
        for i, r in enumerate(rows[:lines]):
            self.out.append(f'<text x="{x:.1f}" y="{y + i * size * 1.28:.1f}" font-size="{size}" fill="{color}"{" font-weight=" + chr(34) + "700" + chr(34) if bold else ""}>{escape(r)}</text>')
        return y + min(len(rows), lines) * size * 1.28


def draw(p, mandate, verdict, sizes, channels, a, sure, objections):
    c, m, t = Canvas(), p.get("model.json"), p.get("pitch.json")
    idea, comp, gtm, risks, com = (p.get(f) for f in ("idea.json", "competitors.json", "gtm.json", "risks.json", "committee.json"))
    cur = mandate["currency"]
    X, CW = (28, 500, 972), 440
    head = lambda x, y, s: c.text(x, y, s, 16, True, CW)
    c.rect(0, 0, W, H, "#fff")
    # decision strip
    c.rect(0, 0, W, 88, MINT)
    c.text(28, 38, t["title"], 26, True, 480)
    c.text(28, 66, p.text(t["one_liner"]), 14, False, 500)
    be = m["break_even_month"]
    for x, big, small in ((560, f"{money(m['ask'])} {cur}", "нужно денег"), (755, f"{be} мес." if be else "нет", "до выхода в плюс"), (935, num(m["ltv_cac"]) if m["ltv_cac"] else "даром", "ценность к цене клиента"), (1140, verdict[0], index(m).lower())):
        c.text(x, 38, big, 24, True, 280)
        c.text(x, 66, small, 14, False, 280)
    # row 1: problem, market, client economics
    y = 116
    head(X[0], y, "Проблема и решение")
    yy = c.text(X[0], y + 26, p.text(t["problem"]), 14, False, CW, lines=3)
    yy = c.text(X[0], yy + 6, p.text(t["solution"]), 14, True, CW, lines=2)
    c.text(X[0], yy + 6, "Почему сейчас: " + p.text(t["why_now"]), 14, False, CW, lines=2)
    head(X[1], y, "Кто платит и сколько их")
    need = m["clients_all"] if m["clients_all"] < 10 else round(m["clients_all"])
    bars = [("Весь сегмент", sizes["customers"]), ("Можем достать", sizes["reachable"]), ("У нас за 5 лет" if mandate["horizon_months"] == 60 else "У нас всего", need)]
    top = max(v for _, v in bars)
    for i, (label, v) in enumerate(bars):
        yb = y + 16 + i * 27
        c.text(X[1], yb + 15, label, 14, False, 125)
        c.rect(X[1] + 130, yb + 2, 210 * v / top + 2, 17, GREEN if i == 2 else INK)
        c.text(X[1] + 352, yb + 15, num(v), 14, True, 90)
    cross = f"Другая оценка всех клиентов: {num(sizes['cross'])}" if sizes["cross"] else "Второй оценки рынка нет"
    c.text(X[1], y + 118, cross, 14, False, CW)
    c.text(X[1], y + 136, f"Прибыль в пятый год: {num(m['profit_year'])} {cur}. NPV: {num(m['npv_base'])}" if mandate["horizon_months"] == 60 else f"Прибыль в последний год: {num(m['profit_year'])} {cur}. NPV: {num(m['npv_base'])}", 14, False, CW)
    head(X[2], y, f"Экономика клиента, {cur}")
    top = max(m["ltv"], m["cac"] or 0, 1e-9)
    for i, (label, v, fill) in enumerate((("Ценность", m["ltv"], GREEN), ("Привлечь", m["cac"] or 0, INK))):
        yb = y + 16 + i * 27
        c.text(X[2], yb + 15, label, 14, False, 100)
        c.rect(X[2] + 105, yb + 2, 235 * max(0, v) / top + 2, 17, fill)
        c.text(X[2] + 352, yb + 15, num(v), 14, True, 90)
    pays = [f"{num(a['price_once'])} один раз"] if a["price_once"] else []
    pays += [f"{num(a['price'])} в месяц"] if a["price"] else []
    c.text(X[2], y + 85, "Платит " + " и ".join(pays), 14, False, CW)
    c.text(X[2], y + 103, f"Остаются платить {num(a['stay'] * 100)}% новых, уходит {num(a['churn'] * 100)}% в месяц" if a["stay"] else "Каждый месяц не платит", 14, False, CW)
    yy = c.text(X[2], y + 121, f"Канал: {', '.join(ch['name'] for ch in channels)}", 14, True, CW, lines=2)
    c.text(X[2], yy, f"{num(m['contacts_month'])} контактов в месяц дают {num(m['new_clients'])} клиентов", 14, False, CW)
    # row 2: money, competitors, breaking points
    y = 302
    path = m["path"]
    allv = [v for q in path.values() for v in q] + [0]
    k, unit = next(((n, w) for n, w in ((1e9, "млрд "), (1e6, "млн "), (1e3, "тыс. ")) if max(map(abs, allv)) >= n * 10), (1, ""))
    head(X[0], y, f"Деньги с начала, {unit}{cur}, {mandate['horizon_months']} мес.")
    hi, lo = max(allv), min(allv)
    px = lambda i: X[0] + 60 + i * 290 / (len(path["p50"]) - 1)
    py = lambda v: y + 22 + (hi - v) / ((hi - lo) or 1) * 148
    pts = lambda q: "L".join(f"{px(i):.1f} {py(v):.1f}" for i, v in enumerate(path[q]))
    c.out.append(f'<path d="M{pts("p90")}L{"L".join(f"{px(i):.1f} {py(v):.1f}" for i, v in reversed(list(enumerate(path["p10"]))))}Z" fill="{MINT}"/>')
    c.line(px(0), py(0), px(len(path["p50"]) - 1), py(0), INK)
    c.out.append(f'<path d="M{pts("p50")}" fill="none" stroke="{INK}" stroke-width="3"/>')
    ends = sorted(((py(path[q][-1]), q) for q in path))
    last = -99
    for ye, q in ends:
        ye = max(ye + 5, last + 17)
        last = ye
        c.text(X[0] + 356, ye, {"p10": "плохо ", "p50": "", "p90": "хорошо "}[q] + num(float(f"{path[q][-1] / k:.3g}")), 13, q == "p50", 95)
    c.text(X[0], py(0) + 5, "0", 13)
    c.text(X[0], y + 190, f"Вероятность убытка: {num(m['loss_probability'] * 100)}%", 14, False, CW)
    head(X[1], y, "Чем решают сейчас")
    cols = [X[1] + 170 + i * 92 for i in range(3)]
    for x, s in zip(cols, comp["criteria"]):
        c.text(x, y + 26, s, 13, False, 88, GREY)
    for i, (name, row) in enumerate([("Мы", comp["us"])] + [(r["name"], r["scores"]) for r in comp["rows"][:5]]):
        yr = y + 52 + i * 25
        c.line(X[1], yr - 17, X[1] + CW, yr - 17)
        c.text(X[1], yr, name, 14, True, 165)
        for x, s in zip(cols, row):
            c.text(x, yr, p.text(str(s)), 14, i == 0, 88)
    head(X[2], y, "Когда план ломается")
    names = {"hour_cost": "Час нанятого", "price_once": "Цена один раз", "price": "Цена в месяц", "variable_cost": "Затраты в месяц", "cost_once": "Затраты один раз", "stay": "Остаются платить", "churn": "Уход в месяц", "conversion": "Покупают из канала", "fixed_cost": "Постоянные затраты", "contacts_month": "Контактов в месяц", "cost_contact": "Цена контакта", "audience": "Людей в канале", "launch_cost": "Затраты на запуск", "launch_months": "Месяцев до продаж", "ramp_months": "Месяцев разгона", "hours_once": "Часов на нового", "hours_client": "Часов в месяц", "hours_contact": "Часов на контакт", "referral": "Приводит клиентов", "repeat": "Повторных заказов", "back_months": "Срок возврата"}
    one = lambda x: {**x, **(x["channels"][0] if len(x["channels"]) == 1 else {})}
    plan_value, safe = one(a), one(sure)
    show = lambda k, v: f"{num(v * 100)}%" if k in ("churn", "conversion", "stay", "referral", "repeat") else num(float(f"{v:.3g}"))
    rows = sorted(((k, m["switching"][k]) for k in names if m["switching"].get(k) is not None), key=lambda r: abs(r[1] - 1))[:5]
    for x, s in ((195, "в плане"), (275, "с поправкой"), (368, "предел")):
        c.text(X[2] + x, y + 26, s, 13, False, 90, GREY)
    for i, (k, v) in enumerate(rows):
        yr = y + 52 + i * 25
        c.line(X[2], yr - 17, X[2] + CW, yr - 17)
        c.text(X[2], yr, names[k], 14, True, 190)
        if k in plan_value:
            for x, s in ((195, plan_value[k]), (275, safe[k]), (368, safe[k] * v)):
                c.text(X[2] + x, yr, show(k, s), 14, False, 78)
        else:  # several channels: every one of them changes at once
            c.text(X[2] + 195, yr, "все каналы", 14)
            c.text(X[2] + 368, yr, f"{(v - 1) * 100:+.0f}%".replace("-", "−"), 14, False, 78)
    # row 3: risks, stages, evidence
    y = 520
    head(X[0], y, "Риски и когда остановиться")
    for i, r in enumerate(risks):
        yr = y + 27 + i * 42
        c.line(X[0], yr - 16, X[0] + CW, yr - 16)
        c.text(X[0], yr, r["name"], 14, True, 165, lines=2)
        c.text(X[0] + 172, yr, p.text(r["stop_rule"]), 14, False, 268, lines=2)
    head(X[1], y, "На что пойдут деньги")
    for i, x in enumerate(gtm["milestones"][:4]):
        yr = y + 27 + i * 42
        c.line(X[1], yr - 16, X[1] + CW, yr - 16)
        c.text(X[1], yr, f"{x['month']} мес., {money(x['share'] * m['ask'])} {cur}", 14, True, 165)
        c.text(X[1] + 172, yr, p.text(x["goal"]), 14, False, 268, lines=2)
    c.text(X[1], y + 204, "Кого нужно найти: " + p.text(", ".join(t["team"])), 14, False, CW, lines=2)
    head(X[2], y, "Чем это подтверждено")
    facts = len(p.claims)
    used = [x for x in p.get("assumptions.json").values() if x["value"]]
    used += [x for ch in channels for x in (*(ch[k] for k in ("audience", "cost_contact", "cost_client", "hours_contact")), *ch["steps"]) if x["value"]]
    guess = sum(1 for k in used if k.get("untested"))
    based = len(used) - guess
    total, x = facts + based + guess, X[2]
    for n, fill, extra in ((facts, INK, ""), (based, GREEN, ""), (guess, "#fff", f'stroke="{INK}" stroke-dasharray="4 3"')):
        c.rect(x, y + 14, CW * n / total, 22, fill, extra)
        x += CW * n / total
    yy = c.text(X[2], y + 58, f"Фактов с источником: {facts}. Чисел с источником: {based}, без него: {guess}. Возражений с фактом: {objections}", 14, False, CW, lines=2)
    least = m["switching"]["conversion"]
    yy = c.text(X[2], yy + 4, f"Держится, если клиентов хотя бы {num(round(least * 100))}% плана" if least else "Расчёт не держится", 14, True, CW)
    yes, no = com["for"], com["against"]
    yy = c.text(X[2], yy + 8, "За: " + p.text(t.get("best_for") or yes), 14, False, CW, lines=2)
    c.text(X[2], yy + 4, "Против: " + p.text(t.get("best_against") or no), 14, False, CW, lines=2)
    body = "\n".join(c.out)
    return f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" width="{W}" height="{H}" font-family="-apple-system,Helvetica,Arial,sans-serif">\n{body}\n</svg>\n', c.bad
