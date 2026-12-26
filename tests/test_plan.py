import gzip
import json
import copy
import pathlib
import sys
import tempfile
import unittest
import urllib.error
import unittest.mock

HERE = pathlib.Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent / "tools")]
import fixture
import model
import pitch
import plan


ALL = tuple(plan.STAGES)
UPTO = {s: ALL[: i + 1] for i, s in enumerate(ALL)}


def make(change=lambda d: None, data=None, stages=ALL, after=lambda root: None, unsupported=()):
    d = data or copy.deepcopy(fixture.files())
    change(d)
    keep = {f for s in stages for f in plan.STAGES[s]}
    root = fixture.write(tempfile.mkdtemp(), {k: v for k, v in d.items() if k in keep})
    if "finance" in stages:
        fixture.write(root, {"model.json": plan.build(plan.Plan(root))})
    if "audit" in stages:
        rows = [{**r, "verdict": "unsupported" if r["id"] in unsupported else "supported", "note": "проверил"} for r in plan.audit_rows(plan.Plan(root))]
        fixture.write(root, {"audit.json": {**d["audit.json"], "claims": rows}})
    if "committee" in stages and "committee" in plan.gates(touched(root)):
        (root / "pitch.svg").write_text(plan.draw(plan.Plan(root))[0])
    after(root)
    return plan.check(root)


def touched(root):
    (root / "pitch.svg").touch()
    return plan.Plan(root)

# The budget of the tests is their own: the owner may change config/mandates/start.json at any time.
plan.MANDATES["start"] = {**plan.MANDATES["start"], "max_ask": 1000, "min_profit_year": 12000}


class PlanTest(unittest.TestCase):
    def broken(self, words, change=lambda d: None, **kw):
        p = make(change, **kw)
        self.assertTrue(any(words in e for e in p.errors), p.errors)

    def decides(self, decision, stage, change=lambda d: None, words="", **kw):
        p = make(change, stages=UPTO[stage], **kw)
        self.assertEqual(p.errors, [])
        g = plan.gates(p)[stage]
        self.assertEqual(g["decision"], decision, g)
        self.assertIn(words, g["why"])
        return g

    def test_good_plan_passes(self):
        p = make()
        self.assertEqual(p.errors, [])
        self.assertEqual({g["decision"] for g in plan.gates(p).values()}, {"go"}, plan.gates(p))

    def test_each_stage_alone_passes(self):
        for s in ALL:
            self.assertEqual(make(stages=UPTO[s]).errors, [], s)

    def test_one_scope_of_a_pair_alone_passes(self):
        for base, files in ((UPTO["idea"], ("market.json", "claims/market.json")), (UPTO["idea"], ("gtm.json", "claims/gtm.json")), (UPTO["market"], ("customers.json", "claims/customers.json", "claims/competitors.json"))):
            keep = {f for s in base for f in plan.STAGES[s]} | set(files)
            p = plan.check(fixture.write(tempfile.mkdtemp(), {k: v for k, v in fixture.files().items() if k in keep}))
            self.assertEqual(p.errors, [])
            self.assertEqual(list(plan.gates(p)), list(base))

    def test_half_of_the_market_can_already_kill(self):
        d = {k: v for k, v in fixture.files().items() if k in plan.STAGES["idea"] + ["market.json", "claims/market.json"]}
        d["market.json"]["reachable_share"]["value"] = 0.001
        p = plan.check(fixture.write(tempfile.mkdtemp(), d))
        self.assertEqual((p.errors, plan.gates(p)["market"]["decision"]), ([], "kill"))

    def test_next_stage_needs_both_scopes(self):
        self.broken("нет файлов", after=lambda r: (r / "gtm.json").unlink(), stages=UPTO["rivals"])

    def test_any_budget(self):
        breaking = []
        for scale, cur in ((0.001, "$"), (1, "€"), (777_700, "$"), (5_000_000, "$"), (77_770_000, "€")):
            plan.MANDATES["test"] = {"currency": cur, "geography": "X", "max_ask": 1000 * scale, "conditions": ""}
            p = make(data=fixture.files(scale, "test"))
            self.assertEqual((p.errors, {g["decision"] for g in plan.gates(p).values()}), ([], {"go"}), scale)
            breaking.append([k for k, v in p.get("model.json")["switching"].items() if v is not None])
            plan.MANDATES["test"]["max_ask"] = 90 * scale
            p = make(data=fixture.files(scale, "test"), stages=UPTO["idea"])
            self.assertIn("больше денег", plan.gates(p)["idea"]["why"], scale)
        self.assertTrue(breaking[0] == breaking[1] == breaking[2], breaking)

    def test_unknown_budget(self):
        self.broken("mandate", lambda d: d["idea.json"].update(mandate="моё"), stages=UPTO["idea"])

    # facts

    def test_number_not_in_quote(self):
        self.broken("нет в цитате", lambda d: d["claims/ideas.json"][0].update(value=90000))

    def test_critical_claim_needs_another_publisher(self):
        self.broken("другого издателя", lambda d: d["claims/ideas.json"][1].update(url="https://www.stats.example/x"))

    def test_a_fact_with_a_number_needs_a_grade(self):
        self.broken("grade", lambda d: d["claims/ideas.json"][0].pop("grade"), stages=UPTO["idea"])
        self.broken("в будущем", lambda d: d["claims/ideas.json"][2].update(published="2190-01"))
        self.broken("idea.month", lambda d: d["idea.json"].update(month="2190-01"), stages=UPTO["idea"])

    def test_the_grade_is_the_worst_of_source_and_age(self):
        p = make(lambda d: d["idea.json"].update(month="2026-10"), stages=UPTO["idea"])
        for published, own, want in (("2026-10", 1, 1), ("2025-11", 1, 1), ("2025-10", 1, 2), ("2025-10", 4, 4), ("2022-01", 1, 5), ("2015-01", 1, 6), ("2026-12", 2, 2)):
            self.assertEqual(plan.quality(p, {"published": published, "grade": own}), want, published)
        self.assertEqual(plan.grade(p, {"untested": True}), 6)
        self.assertEqual(plan.grade(p, {"grade": 5, "from": [{"claim": "waste"}]}), 5)  # a guess on the way from the fact
        self.assertIsNone(plan.grade(p, {"value": 200}))

    def test_unsupported_fact_or_number_returns(self):
        self.decides("return", "audit", words="rival", unsupported=["rival"])
        self.decides("return", "audit", words="число churn", unsupported=["число churn"])

    def test_a_change_after_the_audit_is_audited_again(self):
        def swap(root):
            d = fixture.files()
            d["claims/competitors.json"][0].update(url="https://other.example/x")
            fixture.write(root, {"claims/competitors.json": d["claims/competitors.json"]})
        p = make(stages=UPTO["audit"], after=swap)
        self.assertEqual((p.errors, plan.gates(p)["audit"]["decision"]), ([], "redo"))
        self.assertEqual([r["id"] for r in plan.audit_rows(p) if not r["verdict"]], ["rival"])

    def test_sites(self):
        for a, b, same in (("https://www.stat.gov.rs/x", "https://www.apr.gov.rs", False), ("https://bbc.co.uk", "https://tesco.co.uk", False), ("https://blog.a.com", "https://www.a.com", True), ("https://a.rs", "https://www.a.rs", True)):
            self.assertEqual(plan.host(a) == plan.host(b), same, a)

    def test_archive_must_be_a_copy_of_the_url(self):
        def look(url):
            p = make(lambda d: d["claims/ideas.json"][0].update(archive_url=url), stages=UPTO["idea"])
            page = unittest.mock.MagicMock()
            page.__enter__.return_value.read.return_value = " ".join(c["quote"] for c in fixture.files()["claims/ideas.json"]).encode()
            page.__enter__.return_value.headers = {"Content-Type": "text/html"}
            with unittest.mock.patch("urllib.request.urlopen", return_value=page):
                plan.online(p)
            return p.errors
        self.assertTrue(look("https://pastebin.example/raw/x"))
        self.assertEqual(look("https://web.archive.org/web/20260101000000id_/https://stats.example/report"), [])

    def test_quote_search(self):
        page = plan.plain(b"<p>There are <b>60,000</b> independent&nbsp;cafes</p><script>x</script>", "text/html", "https://a")
        self.assertIn(plan.squash("60,000 independent cafes"), plan.squash(page))

    def test_online_uses_the_archive_and_skips_what_main_proved(self):
        asked = []

        def fake(req, timeout):
            asked.append(req.full_url)
            if "web.archive.org" not in req.full_url:
                raise OSError("reset")
            body = " ".join(c["quote"] for n, f in fixture.files().items() if n.startswith("claims/") for c in f).encode()
            page = unittest.mock.MagicMock()
            page.__enter__.return_value.read.return_value = body
            page.__enter__.return_value.headers = {"Content-Type": "text/html"}
            return page
        p = make(stages=UPTO["idea"])
        with unittest.mock.patch("urllib.request.urlopen", fake):
            plan.online(p)
            self.assertEqual(p.errors, [])
            self.assertEqual(len(asked), 6)
            base = pathlib.Path(tempfile.mkdtemp())
            fixture.write(base / "plans" / p.dir.name, {"claims/ideas.json": fixture.files()["claims/ideas.json"][:2]})
            asked.clear()
            with unittest.mock.patch.dict("os.environ", BASE_ROOT=str(base)):
                plan.online(p)
            self.assertEqual(len(asked), 2)

    def test_online_asks_again_and_unpacks(self):
        quotes = " ".join(c["quote"] for c in fixture.files()["claims/ideas.json"]).encode()

        def run(answer):
            """answer(n, url): the bytes or the error of the n-th question to this address."""
            asked = {}

            def fake(req, timeout):
                n = asked[req.full_url] = asked.get(req.full_url, 0) + 1
                x = answer(n, req.full_url)
                if isinstance(x, Exception):
                    raise x
                page = unittest.mock.MagicMock()
                page.__enter__.return_value.read.return_value = x
                page.__enter__.return_value.headers = {"Content-Type": "text/html"}
                return page
            p = make(stages=UPTO["idea"])
            with unittest.mock.patch("urllib.request.urlopen", fake), unittest.mock.patch.object(plan, "PAUSES", (0, 0, 0)):
                plan.online(p)
            return p.errors, max(asked.values())
        down, gone = urllib.error.URLError("no name"), lambda u: urllib.error.HTTPError(u, 404, "NOT FOUND", {}, None)
        self.assertEqual(run(lambda n, u: quotes if n == 3 else down), ([], 3))  # the third try answers
        self.assertEqual(run(lambda n, u: gzip.compress(quotes) if "archive" in u else down), ([], 1))
        errors, most = run(lambda n, u: gone(u) if "archive" in u else b"other text")
        self.assertEqual((len(errors), most), (3, 1))  # a clear "no" is not asked again
        errors, most = run(lambda n, u: down)
        self.assertEqual((len(errors), most), (3, 3))

    # ideas

    def test_ideas_come_from_every_source_with_different_patterns(self):
        rows = lambda d: d["longlist.json"]["ideas"]
        self.broken("нужно не меньше 5 идей", lambda d: rows(d).pop(), stages=UPTO["idea"])
        self.broken("разных моделей", lambda d: rows(d)[1].update(pattern="Subscription"), stages=UPTO["idea"])
        for key in ("source", "pattern", "channel"):
            self.broken(f"{key} из списка", lambda d: rows(d)[1].update({key: "магия"}), stages=UPTO["idea"])

    def test_how_a_client_pays(self):
        n = lambda d: d["longlist.json"]["ideas"][0]["numbers"]
        self.broken("клиент не платит", lambda d: n(d).update(price=0, stay=0, price_once=0), stages=UPTO["idea"])
        self.broken("для платы в месяц", lambda d: n(d).update(stay=0), stages=UPTO["idea"])
        self.broken("модель не знает", lambda d: n(d).update(magic=1), stages=UPTO["idea"])
        self.broken("hours_contact", lambda d: n(d).pop("hours_contact"), stages=UPTO["idea"])

        def once(d):
            for x in d["longlist.json"]["ideas"]:
                for k in ("price", "variable_cost", "stay", "churn"):
                    x["numbers"].pop(k)
                x["numbers"]["price_once"] = 400
            d["longlist.json"]["ideas"][0]["numbers"]["price_once"] = 500
        self.decides("go", "idea", once)

    def test_need_shows_what_the_budget_allows(self):
        text = plan.bounds("start", 440).splitlines()
        self.assertIn("не проходит", text[-2])  # 3 months of 440 before the first sale are more than 1000
        self.assertIn("от 1", text[2])  # 12 000 a year and 440 a month: 1 440 a month
        self.assertNotIn("не проходит", plan.bounds("start", 10))

    def test_need_works_for_any_budget(self):
        for ask in (1, 1000, 50_000, 5_000_000, 3_000_000_000):
            with unittest.mock.patch.dict(plan.MANDATES, any={"title": "x", "currency": "$", "max_ask": ask}):
                tight, wide = plan.bounds("any", ask * 0.44), plan.bounds("any", ask * 0.02)
            self.assertEqual(tight.count("не проходит"), 2, tight)  # slow kinds of business open up with the money
            self.assertEqual(wide.count("не проходит"), 0, wide)

    def test_the_strongest_idea_is_taken(self):
        def add(**more):
            def change(d):
                d["longlist.json"]["ideas"].append({**fixture.row("Лучше", "демография", "Auction", 1, price=90), **more})
            return change
        self.broken("«Лучше» сильнее", add(), stages=UPTO["idea"])
        self.decides("go", "idea", add(out="нужна лицензия"))

        def unreal(d):  # a larger NPV that does not hold does not win
            add()(d)
            d["longlist.json"]["ideas"][-1]["numbers"]["hours_client"] = 50
        self.decides("go", "idea", unreal)

    def test_too_small_market_kills_and_passes(self):
        def small(d):
            d["claims/ideas.json"][0].update(value=50, quote="There are 50 independent cafes in the region")
            for x in d["longlist.json"]["ideas"]:
                x["numbers"]["customers"] = 50
        self.decides("kill", "idea", small, "клиентов")
        self.assertEqual(list(plan.gates(make(small, stages=UPTO["finance"]))), ["idea"])  # later files do not count

    def test_the_chosen_idea_has_three_channels_and_the_best_of_them_count(self):
        idea = lambda d: d["longlist.json"]["ideas"][0]
        self.broken("3 разных канала", lambda d: idea(d).pop("more"), stages=UPTO["idea"])
        self.broken("3 разных канала", lambda d: idea(d)["more"][0].update(channel="Business Development"), stages=UPTO["idea"])
        self.broken("apart", lambda d: idea(d)["more"][0].pop("apart"), stages=UPTO["idea"])
        self.broken("канала в more нужны числа", lambda d: idea(d)["more"][0].pop("audience"), stages=UPTO["idea"])

        def slow(d, help=False):  # no channel alone sells enough
            for x in d["longlist.json"]["ideas"]:
                x["numbers"].update(contacts_month=50)
            if help:
                idea(d)["more"][1].update(contacts_month=200, conversion=0.03, cost_contact=0.6)
        self.decides("kill", "idea", slow)
        self.decides("go", "idea", lambda d: slow(d, True))
        p = make(lambda d: slow(d, True), stages=UPTO["idea"])
        self.assertEqual(len(plan.numbers(p)["channels"]), 2)  # the third one only costs money

    def test_more_clients_than_hours_are_turned_away(self):
        n = lambda d: d["longlist.json"]["ideas"][0]["numbers"]
        busy = make(lambda d: n(d).update(contacts_month=2000), stages=UPTO["idea"])
        self.assertEqual((busy.errors, plan.gates(busy)["idea"]["decision"]), ([], "go"))
        path = model.simulate(plan.numbers(busy), 60)
        self.assertLessEqual(max(x["hours"] for x in path), 120 + 1e-9)
        self.assertTrue(path[-1]["busy"])
        self.assertFalse(any(x["busy"] for x in model.simulate(plan.numbers(make(stages=UPTO["idea"])), 60)))

    def test_own_hours_limit_the_sales(self):
        a = quick(audience=1e9, churn=0.1, hours_client=2, hours_once=5)
        a["channels"][0]["hours_contact"] = 0.5
        a.pop("hours_month")
        free, tight = model.simulate(a, 60), model.simulate({**a, "hours_month": 100}, 60)
        self.assertGreater(max(x["hours"] for x in free), 100)
        self.assertEqual(model.simulate({**a, "hours_month": 1e12}, 60), free)  # enough hours change nothing
        self.assertAlmostEqual(tight[-1]["hours"], 100)
        self.assertLess(tight[-1]["clients"], free[-1]["clients"])
        last = 0
        for h in (0, 20, 100, 300):  # more hours never serve fewer clients
            now = sum(x["clients"] for x in model.simulate({**a, "hours_month": h}, 60))
            self.assertGreaterEqual(now, last)
            last = now
        self.assertEqual(sum(x["new"] for x in model.simulate({**a, "hours_month": 0}, 60)), 0)

    def test_people_are_hired_for_the_hours_over_the_own_ones(self):
        a = quick(audience=1e9, churn=0.1, hours_client=2, hours_once=5, hours_month=100)
        a["channels"][0]["hours_contact"] = 0.5
        free = model.simulate({k: v for k, v in a.items() if k != "hours_month"}, 60)
        hire = model.simulate({**a, "hour_cost": 11}, 60)
        self.assertEqual([x["clients"] for x in hire], [x["clients"] for x in free])  # nobody is turned away
        for x, y in zip(hire, free):  # and only the hours over the own ones are paid
            self.assertAlmostEqual(y["flow"] - x["flow"], 11 * max(0, y["hours"] - 100))
        self.assertEqual(model.simulate({**a, "hour_cost": 11, "hours_month": 1e12}, 60), free)
        self.assertGreater(model.ltv(a, 60, 0.5), model.ltv({**a, "hour_cost": 11}, 60, 0.5))  # each next client is served by a paid one
        self.assertAlmostEqual(model.cac(a["channels"][0], 11) - model.cac(a["channels"][0]), 0.5 * 11 / a["channels"][0]["conversion"])

    def test_two_calculations_agree_when_people_are_hired(self):
        for referral, repeat, hours, once, client, contact in ((0, 0, 40, 5, 2, 0.1), (0.4, 0, 60, 0, 3, 0.5), (0.5, 0.6, 30, 8, 0, 0), (0.9, 0.9, 10, 20, 1, 1), (0, 0, 0, 1, 1, 1)):
            b = quick(referral=referral, repeat=repeat, back_months=7, hours_month=hours, hours_once=once, hours_client=client, audience=7000, launch_months=3, ramp_months=9)
            b["channels"][0]["hours_contact"], b["hour_cost"] = contact, 13
            self.assertLess(abs(model.simulate(b, 60)[-1]["total"] - model.total_by_cohorts(b, 60)), 1e-9 * model.a_size(b, 60), (referral, repeat, hours))

    def test_a_budget_that_hires_asks_what_an_hour_costs(self):
        with unittest.mock.patch.dict(plan.MANDATES, start={**plan.MANDATES["start"], "hire": "hour_cost_support"}):
            n = lambda d: d["longlist.json"]["ideas"]
            put = lambda d, v=11: [x["numbers"].update(hour_cost=v) for x in n(d)] + [n(d)[0]["facts"].update(hour_cost={"grade": 3, "claim": "waste"})]
            self.broken("hour_cost", lambda d: None, stages=UPTO["idea"])
            self.decides("go", "idea", put)
            self.decides("kill", "idea", lambda d: put(d, 500))
        self.broken("hour_cost", lambda d: d["longlist.json"]["ideas"][0]["numbers"].update(hour_cost=11), stages=UPTO["idea"])

    def test_the_first_channel_gets_the_hours_first(self):
        a = quick(audience=1e9, hours_month=30)
        one = {**a["channels"][0], "hours_contact": 0.3, "conversion": 0.03}
        weak = {**one, "conversion": 0.001}
        clients = lambda *c: sum(x["new"] for x in model.simulate({**a, "channels": list(c)}, 60))
        self.assertGreater(clients(one, weak), clients(weak, one))

    def test_a_tournament_of_areas(self):
        rows = [{**fixture.row(f"Область {i}", "демография", "x", 1, price=10 + i), "why": "прикидка"} for i in range(10)]
        lines, good = plan.areas("start", rows)
        self.assertTrue(good)
        self.assertIn("Область 9", lines[0])
        self.assertFalse(plan.areas("start", rows[:9])[1])
        self.assertFalse(plan.areas("start", [{**rows[0], "source": "магия"}, *rows[1:]])[1])
        self.assertFalse(plan.areas("start", [{**rows[0], "numbers": {}}, *rows[1:]])[1])

    def test_an_area_on_guesses_is_not_proven(self):
        rows = [{**fixture.row(f"Область {i}", "демография", "x", 1, conversion=0.015), "why": "прикидка"} for i in range(10)]
        facts = {k: {"grade": 1, "url": "https://stats.example"} for k in rows[0]["numbers"] if k not in ("customers", "hours_team", "contacts_month")}
        rows[4]["facts"] = facts
        lines, good = plan.areas("start", rows)
        self.assertTrue(good)
        self.assertIn("держится", lines[0])
        self.assertIn("Область 4", lines[0])
        self.assertIn("не доказано", lines[1])
        self.assertIn("conversion (канал 1) 6", lines[1])
        first = lines[1].split("порядке: ")[1]
        self.assertTrue(first.startswith(("price", "conversion", "audience", "stay", "churn")), first)  # the income weighs most
        once = [{**x, "numbers": {**x["numbers"], "price_once": 400, "price": 0, "stay": 0, "churn": 0}} for x in rows]
        self.assertIn("держится", plan.areas("start", once)[0][0])  # no monthly pay is not a guess about it
        for bad in ({"conversion": {"grade": 3}}, {"conversion": {"grade": 7, "url": "x"}}, {"contacts_month": {"grade": 1, "url": "x"}}):
            self.assertFalse(plan.areas("start", [{**rows[0], "facts": bad}, *rows[1:]])[1])

    def test_a_guess_does_not_pass_the_first_stage(self):
        idea = lambda d: d["longlist.json"]["ideas"][0]
        self.broken("нужны facts", lambda d: idea(d).pop("facts"), stages=UPTO["idea"])
        self.broken("нет факта", lambda d: idea(d)["facts"]["price"].update(claim="nothing"), stages=UPTO["idea"])

        def near(d, **more):
            for x in d["longlist.json"]["ideas"]:
                x["numbers"]["conversion"] = 0.015
            for k in more:
                idea(d)["facts"].pop(k)
        self.decides("go", "idea", near)
        g = self.decides("unproven", "idea", lambda d: near(d, conversion=1), "источников")
        self.assertEqual([x.split(":")[0] for x in g["missing"]], ["ideas"] * len(g["missing"]))

    def test_the_reverse_statement_goes_through_measured_channels(self):
        with unittest.mock.patch.object(plan, "all_plans", lambda: [make(stages=UPTO["market"]).dir]):
            text = plan.through("start", 40)
        self.assertIn("Партнёры касс", text)
        with unittest.mock.patch.object(plan, "all_plans", lambda: []):
            self.assertIn("ещё нет", plan.through("start", 40))

    def test_unfinished_plans_can_go_on(self):
        half, done, stopped = make(stages=UPTO["market"]), make(), make(lambda d: d["assumptions.json"]["variable_cost"].update(value=48.9), stages=UPTO["finance"])
        with unittest.mock.patch.object(plan, "all_plans", lambda: [half.dir, done.dir, stopped.dir]):
            self.assertEqual([x[1:] for x in plan.unfinished()], [("market", "go")])

    # market and channel

    def test_the_smaller_estimate_decides(self):
        g = self.decides("unproven", "market", lambda d: d["market.json"]["cross_check"].update(factor=0.004))
        self.assertTrue(any(x.startswith("market:") for x in g["missing"]), g)

    def test_no_second_estimate_is_the_worst_evidence(self):
        def none(d):
            d["market.json"].pop("cross_check")
            d["market.json"]["cross_missing"] = "искали в реестрах"
            d["market.json"]["reachable_share"] = {"value": 0.5, "why": "касса", "from": [{"claim": "waste", "factor": 0.5 / 140}]}
        p = make(none, stages=UPTO["market"])
        self.assertEqual(p.errors, [])
        self.assertAlmostEqual(plan.market_sizes(p)["low"], 58500 * 0.5 * 0.6)  # the smaller of the two confirmed counts

    def test_second_estimate_by_spend(self):
        def spend(d):
            d["claims/market.json"] = [fixture.claim("spend", "Траты", "operators spend 36 million euros a year on stock software", "market.example", 36000000, scale=1000000)]
            d["market.json"]["cross_check"] = {"kind": "spend", "claim": "spend", "factor": 1, "why": "весь сегмент"}
        self.decides("go", "market", spend)

    def test_the_confirmation_is_not_a_second_estimate(self):
        self.broken("другой факт", lambda d: d["market.json"]["cross_check"].update(claim="cafes2"), stages=UPTO["market"])

    def test_weak_channel_kills(self):
        def weak(d):
            for c in d["gtm.json"]["channels"]:
                c["steps"][1].update(value=0.002)
                c["steps"][1]["from"][0]["factor"] = 0.002 / 0.15
        self.decides("kill", "market", weak)
        p = make(weak, stages=UPTO["finance"])  # a correction that stops a plan can be merged
        self.assertEqual((p.errors, list(plan.gates(p))), ([], ["idea", "market"]))

    def test_a_weak_source_is_unproven_and_named(self):
        def dear(d, **change):
            for c in d["gtm.json"]["channels"]:
                c["cost_contact"]["value"] *= 3
                c["contacts_month"]["value"] = 80
                c["steps"][1] = {"name": "Платит", **change}
        guess = {"value": 0.15, "why": "?", "untested": True}
        known = fixture.num(0.15, "trial")
        self.decides("go", "market", lambda d: dear(d, **known))
        g = self.decides("unproven", "market", lambda d: dear(d, **guess), "источников")
        self.assertIn("go-to-market: Партнёры касс: Платит (источник 6 из 6)", g["missing"])

    def test_the_strongest_channel_is_first(self):
        self.broken("канал «Партнёры касс» сильнее", lambda d: d["gtm.json"].update(use=["Поиск"]), stages=UPTO["market"])
        self.broken("gtm.use", lambda d: d["gtm.json"].update(use=["Реклама"]), stages=UPTO["market"])

    def test_several_channels_together(self):
        one, two = make(stages=UPTO["finance"]), make(lambda d: d["gtm.json"].update(use=["Партнёры касс", "Поиск"]), stages=UPTO["finance"])
        self.assertEqual((one.errors, two.errors), ([], []))
        self.assertAlmostEqual(two.get("model.json")["new_clients"], 2 * one.get("model.json")["new_clients"])

        def bad(d):
            d["gtm.json"]["use"].append("Поиск")
            d["gtm.json"]["channels"][2]["cost_contact"]["value"] = 100
        self.broken("уменьшает NPV", bad, stages=UPTO["market"])

    def test_every_channel_of_the_book_is_thought_about(self):
        self.broken("нужны все каналы", lambda d: d["gtm.json"]["all_channels"].pop(), stages=UPTO["market"])
        self.broken("ровно 3", lambda d: d["gtm.json"]["all_channels"][0].update(column="A"), stages=UPTO["market"])
        self.broken("считает каждый", lambda d: d["gtm.json"]["channels"].pop(), stages=UPTO["market"])

    def test_no_time_for_the_work(self):
        self.decides("kill", "market", lambda d: d["gtm.json"]["hours_month"].update(value=10), "часов")
        self.decides("kill", "finance", lambda d: d["assumptions.json"]["hours_client"].update(value=5), "часов")

    def test_a_zero_is_audited(self):
        self.decides("return", "audit", words="ноль Партнёры касс: cost_client", unsupported=["ноль Партнёры касс: cost_client"])
        self.decides("return", "audit", words="план Партнёры касс: contacts_month", unsupported=["план Партнёры касс: contacts_month"])

    def test_a_number_comes_out_of_its_facts(self):
        self.broken("из фактов выходит", lambda d: d["assumptions.json"]["churn"].update({"from": [{"claim": "waste", "factor": 1}]}), stages=UPTO["finance"])

        def summed(d):
            d["assumptions.json"]["fixed_cost"] = {"value": 43.8, "why": "сумма", "from": [{"claim": "waste", "factor": 0.2}, {"claim": "rival", "factor": 0.2}]}
        self.decides("go", "finance", summed)

    def test_screen_text_is_checked_where_it_is_written(self):
        self.assertEqual(make(lambda d: d["competitors.json"]["rows"][0].update(name="1С"), stages=UPTO["rivals"]).errors, [])
        self.broken("не помещается", lambda d: d["competitors.json"]["rows"][0]["scores"].__setitem__(0, "только вручную"), stages=UPTO["rivals"])
        self.broken("не помещается", lambda d: d["risks.json"][0].update(stop_rule="очень длинный признак " * 6), stages=UPTO["finance"])

    def test_wrong_shapes_are_errors_not_crashes(self):
        for name, value in (("claims/ideas.json", {"id": "x"}), ("idea.json", []), ("longlist.json", {"ideas": [1]})):
            self.assertTrue(make(stages=UPTO["idea"], after=lambda r: fixture.write(r, {name: value})).errors, name)
        for change in ({"published": 2026}, {"scale": "1 million"}, {"url": ["x"]}):
            self.assertTrue(make(stages=UPTO["idea"], after=lambda r: fixture.write(r, {"claims/ideas.json": [{**c, **change} for c in fixture.files()["claims/ideas.json"]]})).errors, change)
        self.broken("factor", stages=UPTO["rivals"], after=lambda r: fixture.write(r, {"customers.json": {**fixture.files()["customers.json"], "price_anchors": [{"name": "x", "claim": "waste", "factor": "1", "per": "month", "why": "x"}]}}))

    def test_monthly_audience_limits_contacts(self):
        flat = {**dict.fromkeys(model.OWN, 0), "0:contacts_month": 200, "0:audience": 50, "0:monthly": True, "0:cost_contact": 0, "0:cost_client": 0, "0:hours_contact": 0, "0:step:a": 0.5, "0:step:b": 0.1}
        ch = model.collapse(flat, 60)["channels"][0]
        self.assertEqual((ch["contacts_month"], ch["audience"], ch["conversion"]), (50, 3000, 0.05))

    # price, money, decision

    def test_a_price_above_the_alternative_needs_a_proven_difference(self):
        low = lambda d: (d["claims/competitors.json"][0].update(value=30, quote="plans start at 30 euros per month"), d["assumptions.json"]["price"]["from"][0].update(factor=49 / 30))
        g = self.decides("unproven", "rivals", low, "выше, чем доказано")
        self.assertTrue(g["missing"][0].startswith("customers:"))

        def better(d):
            low(d)
            d["customers.json"]["differentiation"] = [{"per": "month", "value": 42, "why": "меньше списаний", "from": [{"claim": "waste", "factor": 0.3}]}]
        self.decides("go", "rivals", better)

    def test_assumption_without_basis(self):
        self.broken("untested", lambda d: d["assumptions.json"]["fixed_cost"].pop("untested"))

    def test_bad_economics_kills_and_passes(self):
        self.decides("kill", "finance", lambda d: d["assumptions.json"]["variable_cost"].update(value=48.9))

    def test_money_for_eight_cases_of_ten(self):
        self.decides("kill", "finance", lambda d: d["assumptions.json"]["launch_cost"].update(value=650, worst=2500), "80%")

    def test_objection_with_a_fact_is_calculated(self):
        p = make(lambda d: (d["claims/committee.json"][0].update(value=0.6, quote="cafes cancel at 60 percent a month"), d["committee.json"]["objections"][0].update(value=0.6)))
        self.assertEqual((p.errors, plan.gates(p)["committee"]["decision"]), ([], "unproven"))
        self.assertIn("Не доказано", (p.dir / "pitch.svg").read_text())
        self.broken("факт в claims", lambda d: d["committee.json"]["objections"][0].pop("claims"))
        self.broken("не хуже", lambda d: d["committee.json"]["objections"][0].update(value=0.01))

    def test_objection_to_a_monthly_audience(self):
        def monthly(d):
            for c in d["gtm.json"]["channels"]:
                c["audience"] = fixture.num(600, "tills", 0.02, per="month")
            d["committee.json"]["objections"][0] = {"role": "клиент", "text": "меньше запросов", "input": "audience", "value": 500, "claims": ["churn2"]}
        p = make(monthly)
        self.assertEqual((p.errors, plan.gates(p)["committee"]["decision"]), ([], "go"))

    def test_later_numbers_do_not_change_an_earlier_gate(self):
        p = make(lambda d: d["assumptions.json"]["variable_cost"].update(value=48.9), stages=UPTO["finance"])
        self.assertEqual([g["decision"] for g in plan.gates(p).values()], ["go", "go", "go", "kill"])

    # screen

    def test_hand_written_number_on_pitch(self):
        self.broken("вписано руками", lambda d: d["pitch.json"].update(problem="Кофейня теряет 900 €"))

    def test_changed_model(self):
        self.broken("не совпал с пересчётом", after=lambda r: (r / "model.json").write_text("{}"), stages=UPTO["finance"])

    def test_changed_pitch(self):
        self.broken("не совпал со сборкой", after=lambda r: (r / "pitch.svg").write_text("<svg/>"))

    def test_text_too_long(self):
        self.broken("не помещается", lambda d: d["pitch.json"].update(problem="очень длинное описание " * 20))

    # loopholes an independent review found

    def test_every_number_is_audited(self):
        p = make(stages=UPTO["finance"])
        rows = plan.audited(p)
        for k in plan.spec(p):
            self.assertTrue(k.endswith(":monthly") or any(plan.label(p, k) in r for r in rows), k)
        self.assertIn("план hours_month", rows)
        self.assertIn("число reachable_share", rows)
        self.assertIn("оценка fixed_cost", rows)
        two = make(lambda d: d["gtm.json"].update(use=["Партнёры касс", "Поиск"]), stages=UPTO["finance"])
        self.assertIn("отдельно Поиск", plan.audited(two))

    def test_a_worse_source_never_helps(self):
        a = quick()
        good, bad = model.corrected(a, {}, plan.RULES), model.corrected(a, {"0:step:x": 6}, plan.RULES)
        self.assertLess(model.npv(bad, 60, 0.5), model.npv(good, 60, 0.5))
        clients = lambda x: sum(m["new"] for m in model.simulate(model.planned(x), 60))
        self.assertAlmostEqual(clients(bad), clients(good))  # the market is asked for all of them
        for g in range(1, 7):  # a worse price source never helps either, whatever the funnel is
            one, two = (model.corrected(a, {"price": x, "0:step:x": g}, plan.RULES) for x in (max(1, g - 1), g))
            self.assertLessEqual(model.npv(two, 60, 0.5), model.npv(one, 60, 0.5) + 1e-6)
        self.assertEqual(bad["variable_cost"], good["variable_cost"])

    def test_one_channel_is_counted_once(self):
        def copy(d):
            d["gtm.json"]["channels"][1] = {**d["gtm.json"]["channels"][0], "name": "Партнёры ещё"}
        self.broken("один раз", copy, stages=UPTO["market"])

        def silent(d):
            d["gtm.json"]["use"].append("Поиск")
            d["gtm.json"]["channels"][2].pop("apart")
        self.broken("apart", silent, stages=UPTO["market"])

    def test_a_weak_price_source_proves_less(self):
        self.decides("unproven", "rivals", lambda d: [c.update(grade=6) for c in d["claims/competitors.json"] if c["id"] in ("rival", "setup")] and d["customers.json"]["price_anchors"].pop())

    def test_a_setup_fee_against_a_monthly_rival(self):
        self.decides("go", "rivals", lambda d: d["customers.json"]["price_anchors"].pop())
        self.broken("один факт", lambda d: d["customers.json"]["price_anchors"].append({**d["customers.json"]["price_anchors"][0], "per": "once"}), stages=UPTO["rivals"])

    def test_payments_of_different_kinds_are_compared_over_the_same_time(self):
        p = make(stages=UPTO["rivals"])
        self.assertGreater(plan.paid(p, 0, 390), plan.paid(p, 5000, 0))  # a subscription is dearer than a licence
        self.assertLess(plan.paid(p, 1500, 0), plan.paid(p, 0, 100))  # a payment instead of a contractor

    def test_tariffs_of_one_rival_are_not_added(self):
        def tariffs(d):
            d["claims/competitors.json"].append({**d["claims/competitors.json"][0], "id": "rival2"})
            d["customers.json"]["price_anchors"].append({**d["customers.json"]["price_anchors"][0], "claim": "rival2"})
        self.broken("другого тарифа", tariffs, stages=UPTO["rivals"])
        self.broken("уже посчитан", lambda d: d["customers.json"].update(differentiation=[{"per": "month", "value": 79, "why": "x", "from": [{"claim": "rival", "factor": 1}]}]), stages=UPTO["rivals"])

    def test_thin_margin_lives_on_volume(self):
        a = quick(price_once=90, cost_once=67, price=0, variable_cost=0, stay=0)
        b = model.corrected(a, {"0:step:x": 6}, plan.RULES)
        self.assertAlmostEqual(model.ltv(b, 60, 0.5), 23)

    def test_a_confirmation_has_its_own_number(self):
        def silent(d):
            x = next(c for c in d["claims/ideas.json"] if c.get("confirmed_by"))
            next(c for c in d["claims/ideas.json"] if c["id"] == x["confirmed_by"]).pop("value")
        self.broken("своё число", silent, stages=UPTO["idea"])

        def small(d):
            x = next(c for c in d["claims/ideas.json"] if c.get("confirmed_by"))
            next(c for c in d["claims/ideas.json"] if c["id"] == x["confirmed_by"]).update(value=500, quote="about 500 independent cafes operate")
        self.decides("unproven", "market", small)

    def test_a_longer_launch_is_paid(self):
        a = quick(launch_months=6, launch_monthly=120)
        need = lambda g: model.money_needed(b := model.corrected(a, {"launch_months": g}, plan.RULES), model.simulate(b, 60))
        self.assertGreaterEqual(need(6), need(1) + 240)

    def test_committee_checks_the_money_with_the_same_confidence(self):
        p = make()
        self.assertAlmostEqual(plan.money(p), p.get("model.json")["ask"], places=2)
        more = {"input": "launch_cost", "value": 930}
        self.assertEqual(model.fails(plan.objected(p, more, plan.numbers(p)), p.m, plan.market_sizes(p)["low"]), [])
        self.assertGreater(plan.money(p, more), p.m["max_ask"])

    def test_money_short_only_after_correction_is_unproven(self):
        g = self.decides("unproven", "finance", lambda d: d["assumptions.json"]["launch_cost"].update(value=640), "80%")
        self.assertTrue(any("launch_cost" in x for x in g["missing"]), g)

    def test_an_old_plan_keeps_its_decision_in_the_list(self):
        old = make(lambda d: d["idea.json"].update(title="Старая"), stages=UPTO["idea"], after=lambda r: (r / "longlist.json").write_text("{}")).dir
        row = "| Старая | idea | Не сходится | мало денег |"
        with unittest.mock.patch.object(plan, "all_plans", lambda: [old]):
            once = plan.gallery(row)
            self.assertIn("| Старая | idea | Не сходится по прежним правилам | мало денег |", once)
            self.assertEqual(plan.gallery(once), once)
            self.assertIn("проверить заново", plan.gallery())

    def test_an_old_plan_does_not_stop_a_new_one(self):
        import subprocess
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            git = lambda *a: subprocess.run(["git", "-C", tmp, "-c", "user.name=t", "-c", "user.email=t@example.com", *a], check=True, capture_output=True)
            old, new = root / "plans/old", root / "plans/new"
            old.mkdir(parents=True)
            (old / "idea.json").write_text("{}")
            git("init", "-q", "-b", "main")
            git("add", ".")
            git("commit", "-qm", "x")
            git("checkout", "-qb", "work")
            new.mkdir()
            (new / "idea.json").write_text("{}")
            self.assertEqual((plan.settled(old), plan.settled(new)), (True, False))
            git("add", ".")
            git("commit", "-qm", "y")
            self.assertFalse(plan.settled(new))
            (old / "idea.json").write_text('{"title": "x"}')
            self.assertFalse(plan.settled(old))

    # model

    def test_every_rule_names_its_source(self):
        for k, x in json.loads((HERE.parent / "config/rules.json").read_text()).items():
            self.assertTrue(x["what"] and x["source"], k)
            self.assertTrue(x.get("url", "").startswith("https://") or x["source"].startswith(("техническая настройка", "форма экрана", "наше применение", "выбор владельца")), k)

    def test_every_benchmark_names_its_source_and_its_limits(self):
        for k, x in json.loads((HERE.parent / "config/benchmarks.json").read_text()).items():
            self.assertTrue(all(x.get(f) for f in ("value", "what", "who", "use", "weak", "published")) and x["url"].startswith("https://"), k)
            self.assertIn(x["input"], model.INPUTS, k)

    def test_the_model_repeats_real_firms(self):
        """Clients, price and costs a firm has published go in; the money it has published must come out."""
        for x in json.loads((HERE / "real_firms.json").read_text()):
            got = real(x)
            if "quarters" in x:  # how fast sales grow, as shares of the year
                for now, then in zip(got, x["quarters"]):
                    self.assertAlmostEqual(now / sum(got), then / sum(x["quarters"]), delta=0.06, msg=x["name"])
                continue
            self.assertAlmostEqual(got / x["revenue"], 1, delta=0.15, msg=x["name"])

    def test_two_calculations_agree(self):
        money = {k for k, (what, _) in model.INPUTS.items() if what.startswith("деньги")}
        for churn, stay, wait, ramp, audience, scale in ((0.0, 1, 0, 3, 30000, 1), (0.03, 0.4, 6, 1, 700, 1e-3), (0.5, 1, 24, 2.5, 5000, 1e6), (1.0, 0, 80, 3, 10, 1), (0.1, 0.9, 2, 90, 4000, 1), (0, 0, 0, 0, 1000, 1)):
            b = quick(churn=churn, stay=stay, launch_months=wait, ramp_months=ramp, audience=audience, cost_client=5)
            b["channels"].append({**b["channels"][0], "audience": 300, "conversion": 0.2, "cost_contact": 4})
            up = lambda d: {k: v * scale if k in money else v for k, v in d.items()}
            b = {**up({k: v for k, v in b.items() if k != "channels"}), "channels": [up(c) for c in b["channels"]]}
            one, two = model.simulate(b, 60)[-1]["total"], model.total_by_cohorts(b, 60)
            self.assertLess(abs(one - two), 1e-9 * model.a_size(b, 60), (churn, wait, ramp))

    def test_two_calculations_agree_on_those_who_come_back(self):
        for referral, repeat, back, wait in ((0.3, 0, 12, 2), (0, 0.6, 5, 0), (0.7, 0.8, 12, 3), (0.99, 0.99, 1, 0), (0.2, 0.1, 90, 1)):
            b = quick(referral=referral, repeat=repeat, back_months=back, launch_months=wait, audience=900)
            self.assertLess(abs(model.simulate(b, 60)[-1]["total"] - model.total_by_cohorts(b, 60)), 1e-9 * model.a_size(b, 60), (referral, repeat, back))

    def test_two_calculations_agree_when_the_hours_run_out(self):
        for referral, repeat, hours, once, client, contact in ((0, 0, 40, 5, 2, 0.1), (0.4, 0, 60, 0, 3, 0.5), (0.5, 0.6, 30, 8, 0, 0), (0.9, 0.9, 10, 20, 1, 1), (0, 0, 0, 1, 1, 1)):
            b = quick(referral=referral, repeat=repeat, back_months=7, hours_month=hours, hours_once=once, hours_client=client, audience=1e6)
            b["channels"][0]["hours_contact"] = contact
            b["channels"].append({**b["channels"][0], "audience": 900, "conversion": 0.1, "cost_client": 3})
            path = model.simulate(b, 60)
            self.assertTrue(any(x["busy"] for x in path))
            self.assertLess(abs(path[-1]["total"] - model.total_by_cohorts(b, 60)), 1e-9 * model.a_size(b, 60), (referral, repeat, hours))

    def test_referrals_and_repeat_orders(self):
        all_new = lambda a, months: sum(m["new"] for m in model.simulate(a, months))
        a = quick(audience=1000, churn=0)
        self.assertAlmostEqual(all_new({**a, "referral": 0.5, "back_months": 1}, 200), 2 * all_new(a, 200), places=3)  # 1 + 1/2 + 1/4 + ...
        once = quick(price=0, variable_cost=0, stay=0, price_once=100, cost_once=0)
        self.assertAlmostEqual(model.ltv({**once, "repeat": 0.5, "back_months": 1}, 60, 0), 200)
        self.assertEqual(all_new({**once, "repeat": 0.5, "back_months": 1}, 60), all_new(once, 60))  # an old client is not a new one
        self.assertEqual(model.ltv({**a, "referral": 0.5, "back_months": 1}, 60, 0.5), model.ltv(a, 60, 0.5))

    def test_a_weak_source_of_referrals_corrects_only_them(self):
        a = quick(referral=0.5, repeat=0.2, back_months=10)
        b = model.corrected(a, {"referral": 6, "back_months": 5}, plan.RULES)
        self.assertEqual((b["referral"], b["repeat"], b["back_months"]), (0.3, 0.2, 12.5))
        self.assertEqual((b["price"], b["channels"][0]["conversion"]), (a["price"], a["channels"][0]["conversion"]))
        self.assertEqual(model.planned(b)["referral"], 0.5)  # the market is asked for all of them

    def test_referrals_need_a_time_and_do_not_grow_forever(self):
        n = lambda d: d["longlist.json"]["ideas"][0]["numbers"]
        self.broken("меньше 1", lambda d: n(d).update(referral=1, back_months=12), stages=UPTO["idea"])
        self.broken("back_months", lambda d: n(d).update(referral=0.2), stages=UPTO["idea"])
        self.broken("price_once", lambda d: n(d).update(repeat=0.2, back_months=12, price_once=0), stages=UPTO["idea"])
        self.decides("go", "idea", lambda d: n(d).update(referral=0.2, back_months=12))

    def test_npv_is_the_library_one(self):
        try:
            import numpy_financial
        except ImportError:
            self.skipTest("нет numpy-financial")
        for wait in (0, 4):
            a = quick(launch_months=wait)
            flows = [-a["launch_cost"], *(m["flow"] for m in model.simulate(a, 60))]
            self.assertAlmostEqual(model.npv(a, 60, 0.5), numpy_financial.npv(1.5 ** (1 / 12) - 1, flows), places=6)

    def test_setup_fee_and_then_a_subscription(self):
        a = quick(price_once=850, cost_once=0, price=84, variable_cost=0, stay=0.5, churn=0)
        self.assertAlmostEqual(model.ltv(a, 60, 0), 850 + 0.5 * 84 * 60)
        self.assertAlmostEqual(model.ltv({**a, "churn": 1}, 60, 0.5), 850 + 0.5 * 84)
        self.assertAlmostEqual(model.ltv({**a, "stay": 0}, 60, 0.5), 850)

    def test_monthly_costs_start_with_sales(self):
        a = quick(launch_months=4, launch_cost=100, launch_monthly=25, fixed_cost=1000, contacts_month=0)
        self.assertEqual([round(m["flow"]) for m in model.simulate(a, 6)], [-25, -25, -25, -25, -1000, -1000])

    def test_optimism_is_corrected_as_the_guidance_says(self):
        a = quick()
        b = model.corrected(a, {"fixed_cost": 6, "launch_months": 5, "price": 2, "churn": 4, "0:step:x": 3, "0:cost_contact": 1}, plan.RULES)
        self.assertAlmostEqual(b["fixed_cost"], a["fixed_cost"] * 1.4)
        self.assertEqual(b["launch_months"], 2)  # 1.25 months: the second one is paid too
        self.assertAlmostEqual(b["price"], a["price"] * 0.95)  # the income is corrected once, by its worst source
        self.assertAlmostEqual(b["price"] * b["channels"][0]["conversion"], a["price"] * a["channels"][0]["conversion"] * 0.85)
        self.assertEqual(b["churn"], a["churn"])
        self.assertEqual(b["channels"][0]["cost_contact"], a["channels"][0]["cost_contact"])

    def test_no_more_clients_than_there_are(self):
        m = {**plan.RULES, "max_ask": 1000}
        over = lambda customers: "нужно больше клиентов, чем есть на рынке" in model.fails(quick(), m, customers)
        self.assertTrue(over(340))  # about 348 clients in five years
        self.assertFalse(over(350))

    def test_bounds_are_the_named_percentiles(self):
        import random
        lo, hi = model.edges(10, 6, 12, 0.15)
        r = random.Random(2)
        xs = [r.triangular(lo, hi, 10) for _ in range(40000)]
        self.assertAlmostEqual(sum(x < 6 for x in xs) / 40000, 0.15, delta=0.01)
        self.assertAlmostEqual(sum(x > 12 for x in xs) / 40000, 0.15, delta=0.01)
        self.assertEqual(model.edges(5, 5, 5, 0.15), (5, 5))

    def test_channel_runs_dry(self):
        path = model.simulate(quick(audience=1000), 60)
        self.assertAlmostEqual(sum(m["new"] for m in path), 1000 * 0.03)
        self.assertEqual(path[-1]["new"], 0)

    def test_switching_value(self):
        a = quick()
        for key in ("price", "conversion", "fixed_cost", "launch_cost"):
            k = model.switching(a, key, lambda x: model.npv(x, 60, 0.5) >= 0)
            self.assertAlmostEqual(model.npv(model.scaled(a, key, k), 60, 0.5), 0, delta=1)
        self.assertIsNone(model.switching(quick(price=1, price_once=0), "price", lambda x: model.npv(x, 60, 0.5) >= 0))


def real(x):
    """What the model says such a firm takes in: over the year, or by quarters."""
    if "start" in x:  # those who pay already, and the net loss of them a month
        a = {"price": x["price"], "stay": 1, "churn": 1 - (x["end"] / x["start"]) ** (1 / x["months"])}
        ch = {"audience": x["start"], "contacts_month": x["start"], "conversion": 1}
    else:
        n = x.get("sold", 1000)
        a, ch = {"price_once": x.get("price_once", 1), "ramp_months": x["ramp"]}, {"audience": 1e9, "contacts_month": n / x["months"], "conversion": 1}
    a = {**dict.fromkeys(model.OWN, 0), **a, "channels": [{**dict.fromkeys(model.CHANNEL, 0), **ch}]}
    flows = [m["flow"] for m in model.simulate(a, x["months"])]
    return [sum(flows[i:i + 3]) for i in range(0, 12, 3)] if "quarters" in x else sum(flows)


def quick(hours_month=120, **change):
    """The quick numbers of the example idea as the inputs of the model."""
    return plan.screen(fixture.row("x", "y", "z", 1, hours_team=hours_month, **change))


if __name__ == "__main__":
    unittest.main()
