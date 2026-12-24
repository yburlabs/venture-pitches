import gzip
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
        for scale, cur in ((0.001, "$"), (1, "€"), (5_000_000, "$")):
            plan.MANDATES["test"] = {"currency": cur, "geography": "X", "max_ask": 1000 * scale, "conditions": ""}
            p = make(data=fixture.files(scale, "test"))
            self.assertEqual((p.errors, {g["decision"] for g in plan.gates(p).values()}), ([], {"go"}), scale)
            breaking.append([k for k, v in p.get("model.json")["breaking"].items() if v is not None])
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

    def test_old_source(self):
        self.broken("вне срока", lambda d: d["claims/ideas.json"][2].update(published="2015-01"))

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

    def test_old_fact_already_on_main_passes(self):
        d = fixture.files()
        d["claims/ideas.json"][2].update(published="2015-01")
        root = fixture.write(tempfile.mkdtemp(), {k: v for k, v in d.items() if k in plan.STAGES["idea"]})
        base = pathlib.Path(tempfile.mkdtemp())
        fixture.write(base / "plans" / root.name, {"claims/ideas.json": d["claims/ideas.json"]})
        self.assertTrue(plan.check(root).errors)
        with unittest.mock.patch.dict("os.environ", BASE_ROOT=str(base)):
            self.assertEqual(plan.check(root).errors, [])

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

    def test_ideas_differ_in_channel_and_income(self):
        def same(key, value, n=30):
            return lambda d: [x.update({key: value}) for x in d["longlist.json"]["ideas"][:n]]
        self.broken("разных каналов", same("channel", "письма"), stages=UPTO["idea"])
        self.broken("можно не больше", same("channel", "письма", 20), stages=UPTO["idea"])
        self.broken("способов заработка", same("income", "подписка"), stages=UPTO["idea"])
        self.broken("одно из", same("income", "магия", 1), stages=UPTO["idea"])
        self.broken("нужно поле channel", lambda d: d["longlist.json"]["ideas"][0].pop("channel"), stages=UPTO["idea"])

    def test_a_merged_list_keeps_the_rules_of_its_day(self):
        d = fixture.files()
        for x in d["longlist.json"]["ideas"]:
            x.pop("channel")
        root = fixture.write(tempfile.mkdtemp(), {k: v for k, v in d.items() if k in plan.STAGES["idea"]})
        base = pathlib.Path(tempfile.mkdtemp())
        fixture.write(base / "plans" / root.name, {"longlist.json": d["longlist.json"]})
        self.assertTrue(plan.check(root).errors)
        with unittest.mock.patch.dict("os.environ", BASE_ROOT=str(base)):
            self.assertEqual(plan.check(root).errors, [])

    def test_need_shows_what_the_budget_allows(self):
        text = plan.bounds("start", 440).splitlines()
        self.assertIn("не проходит", text[-2])  # 3 months of 440 before the first sale are more than 1000
        self.assertIn("от 1", text[2])
        self.assertNotIn("не проходит", plan.bounds("start", 10))

    def test_need_works_for_any_budget(self):
        for ask in (1, 1000, 50_000, 5_000_000, 3_000_000_000):
            with unittest.mock.patch.dict(plan.MANDATES, any={"title": "x", "currency": "$", "max_ask": ask}):
                tight, wide = plan.bounds("any", ask * 0.44), plan.bounds("any", ask * 0.02)
            self.assertEqual(tight.count("не проходит"), 2, tight)  # slow kinds of business open up with the money
            self.assertEqual(wide.count("не проходит"), 0, wide)

    def test_longlist_is_wide(self):
        self.broken("не меньше 30", lambda d: d["longlist.json"]["ideas"].pop(), stages=UPTO["idea"])

    def test_the_strongest_idea_is_taken(self):
        better = fixture.row("Лучше", "жалобы", 1, price=90)
        self.broken("запас прочности больше", lambda d: d["longlist.json"]["ideas"].append(better), stages=UPTO["idea"])
        self.decides("go", "idea", lambda d: d["longlist.json"]["ideas"].append({**better, "out": "нужна лицензия"}))

    def test_too_small_market_kills_and_passes(self):
        def small(d):
            d["claims/ideas.json"][0].update(value=200, quote="There are 200 independent cafes in the region")
            for x in d["longlist.json"]["ideas"]:
                x["numbers"]["customers"] = 200
        self.decides("kill", "idea", small, "клиентов")
        self.assertEqual(list(plan.gates(make(small, stages=UPTO["finance"]))), ["idea"])  # later files do not count

    # market and channel

    def test_estimates_apart_need_a_reason(self):
        wide = lambda d: d["market.json"]["cross_check"].update(factor=50)
        self.broken("расходятся", wide, stages=UPTO["market"])

        def told(d):
            wide(d)
            d["market.json"]["cross_check"]["why_apart"] = "считает и сети"
        self.decides("go", "market", told)

    def test_the_smaller_estimate_decides(self):
        g = self.decides("unproven", "market", lambda d: d["market.json"]["cross_check"].update(factor=0.01, why_apart="другой охват"))
        self.assertTrue(any(x.startswith("market:") for x in g["missing"]), g)

    def test_no_second_estimate_is_unproven(self):
        def none(d):
            d["market.json"].pop("cross_check")
            d["market.json"]["cross_missing"] = "искали в реестрах"
        g = self.decides("unproven", "market", none)
        self.assertIn("market: независимая вторая оценка числа клиентов", g["missing"])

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
                c["steps"][1].update(value=0.002, worst=0.001, best=0.003)
                c["steps"][1]["from"][0]["factor"] = 0.002 / 0.15
        self.decides("kill", "market", weak)
        p = make(weak, stages=UPTO["finance"])  # a correction that stops a plan can be merged
        self.assertEqual((p.errors, list(plan.gates(p))), ([], ["idea", "market"]))

    def test_step_without_source_is_unproven(self):
        def guess(d):
            for c in d["gtm.json"]["channels"]:
                c["steps"][1].update(value=0.05, worst=0.02, best=0.06, untested=True)
                c["steps"][1].pop("from")
        g = self.decides("unproven", "market", guess)
        self.assertIn("go-to-market: Платит", g["missing"])

    def test_the_strongest_channel_is_main(self):
        self.broken("gtm.main", lambda d: d["gtm.json"].update(main="Поиск"), stages=UPTO["market"])

    def test_no_time_for_contacts(self):
        self.broken("не хватает часов", lambda d: d["gtm.json"]["hours_month"].update(value=10), stages=UPTO["market"])

    def test_spread_is_wide_enough(self):
        self.broken("хотя бы в 2 раза", lambda d: d["gtm.json"]["channels"][0]["contacts_month"].update(worst=180), stages=UPTO["market"])
        self.broken("хотя бы в 1.2 раза", lambda d: d["gtm.json"]["channels"][0]["steps"][0].update(worst=0.19), stages=UPTO["market"])
        self.broken("ноль без источника", lambda d: d["gtm.json"]["channels"][0]["cost_client"].update(worst=0), stages=UPTO["market"])
        self.broken("не бывает нулём", lambda d: d["assumptions.json"]["fixed_cost"].update(value=0, worst=1e-9, best=0), stages=UPTO["finance"])

    def test_a_number_comes_out_of_its_facts(self):
        self.broken("из фактов выходит", lambda d: d["assumptions.json"]["churn"].update({"from": [{"claim": "waste", "factor": 1}]}), stages=UPTO["finance"])

        def summed(d):
            d["assumptions.json"]["fixed_cost"] = {"value": 43.8, "worst": 43.8, "best": 43.8, "why": "сумма", "from": [{"claim": "waste", "factor": 0.2}, {"claim": "rival", "factor": 0.2}]}
        self.decides("go", "finance", summed)

    def test_one_site_is_one_price_anchor(self):
        def twice(d):
            d["claims/competitors.json"].append(fixture.claim("rival2", "Та же цена", "plans start at 79 euros per month", "rival.example", 79, publisher="Rival Inc"))
            d["customers.json"]["price_anchors"] = [{"claim": c, "factor": 1, "why": "в месяц"} for c in ("rival", "rival2")]
            d["customers.json"]["price_anchors"][1]["claim"] = "rival2"
        self.decides("unproven", "rivals", twice, "1 из 2")

    def test_screen_text_is_checked_where_it_is_written(self):
        self.assertEqual(make(lambda d: d["competitors.json"]["rows"][0].update(name="1С"), stages=UPTO["rivals"]).errors, [])
        self.broken("не помещается", lambda d: d["competitors.json"]["rows"][0]["scores"].__setitem__(0, "только вручную"), stages=UPTO["rivals"])
        self.broken("не помещается", lambda d: d["risks.json"][0].update(stop_rule="очень длинный признак " * 6), stages=UPTO["finance"])

    def test_wrong_shapes_are_errors_not_crashes(self):
        for name, value in (("claims/ideas.json", {"id": "x"}), ("idea.json", []), ("longlist.json", {"ideas": [1]})):
            self.assertTrue(make(stages=UPTO["idea"], after=lambda r: fixture.write(r, {name: value})).errors, name)
        for change in ({"published": 2026}, {"scale": "1 million"}, {"url": ["x"]}):
            self.assertTrue(make(stages=UPTO["idea"], after=lambda r: fixture.write(r, {"claims/ideas.json": [{**c, **change} for c in fixture.files()["claims/ideas.json"]]})).errors, change)
        self.broken("factor", stages=UPTO["rivals"], after=lambda r: fixture.write(r, {"customers.json": {**fixture.files()["customers.json"], "price_anchors": [{"claim": "waste", "factor": "1", "why": "x"}]}}))

    def test_monthly_audience_limits_contacts(self):
        a = model.collapse({"contacts_month": 200, "audience": 50, "flow": 50, "step:a": 0.5, "step:b": 0.1}, 60)
        self.assertEqual((a["contacts_month"], a["audience"], a["conversion"]), (50, 3000, 0.05))

    # price, money, decision

    def test_price_nobody_pays_is_unproven(self):
        g = self.decides("unproven", "rivals", lambda d: d["customers.json"]["price_anchors"].pop(), "1 из 2")
        self.assertTrue(g["missing"][0].startswith("customers:"))

    def test_assumption_without_basis(self):
        self.broken("untested", lambda d: d["assumptions.json"]["fixed_cost"].pop("untested"))

    def test_bad_economics_kills_and_passes(self):
        self.decides("kill", "finance", lambda d: d["assumptions.json"]["variable_cost"].update(value=48, worst=96, best=40))

    def test_scattered_scenarios_kill(self):
        plan.RULES["max_loss_probability"], old = 0, plan.RULES["max_loss_probability"]
        try:
            self.decides("kill", "finance", lambda d: d["assumptions.json"]["price"].update(worst=1), "сценариев")
        finally:
            plan.RULES["max_loss_probability"] = old

    def test_objection_with_a_fact_is_calculated(self):
        p = make(lambda d: (d["claims/committee.json"][0].update(value=0.6, quote="cafes cancel at 60 percent a month"), d["committee.json"]["objections"][0].update(value=0.6)))
        self.assertEqual((p.errors, plan.gates(p)["committee"]["decision"]), ([], "unproven"))
        self.assertIn("Не доказано", (p.dir / "pitch.svg").read_text())
        self.broken("факт в claims", lambda d: d["committee.json"]["objections"][0].pop("claims"))
        self.broken("не хуже", lambda d: d["committee.json"]["objections"][0].update(value=0.01))

    def test_objection_to_a_monthly_audience(self):
        def monthly(d):
            for c in d["gtm.json"]["channels"]:
                c["audience"] = fixture.num(600, 400, 700, "tills", 0.02, per="month")
            d["committee.json"]["objections"][0] = {"role": "клиент", "text": "меньше запросов", "input": "audience", "value": 500, "claims": ["churn2"]}
        p = make(monthly)
        self.assertEqual((p.errors, plan.gates(p)["committee"]["decision"]), ([], "go"))

    def test_later_numbers_do_not_change_an_earlier_gate(self):
        p = make(lambda d: d["assumptions.json"]["variable_cost"].update(value=48, worst=96, best=40), stages=UPTO["finance"])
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

    # model

    def test_two_calculations_agree(self):
        a = {k: float(v) for k, v in fixture.row("x", "y", 1)["numbers"].items() if k in model.INPUTS}
        money = {k for k, (what, _) in model.INPUTS.items() if what.startswith("деньги")}
        for churn, wait, ramp, audience, scale in ((0.0, 0, 3, 30000, 1), (0.03, 6, 1, 700, 1e-3), (0.5, 24, 2.5, 5000, 1e6), (1.0, 80, 3, 10, 1), (0.1, 2, 90, 4000, 1), (1.0, 0, 0, 1000, 1)):
            b = {k: v * scale if k in money else v for k, v in {**a, "churn": churn, "launch_months": wait, "ramp_months": ramp, "audience": audience, "cost_client": 5}.items()}
            one, two = model.simulate(b, 60)[-1]["total"], model.total_by_cohorts(b, 60)
            self.assertLess(abs(one - two), 1e-9 * model.a_size(b, 60), (churn, wait, ramp))

    def test_share_of_the_market_over_the_whole_plan(self):
        a = {k: float(v) for k, v in fixture.row("x", "y", 1)["numbers"].items() if k in model.INPUTS}
        m = {**plan.RULES, "max_ask": 1000}
        over = lambda a, customers: "нужно больше клиентов, чем можно взять на рынке" in model.fails(a, m, 0, customers)
        self.assertTrue(over({**a, "churn": 1}, 3000))  # about 340 single sales in five years, 10 % is 300
        self.assertFalse(over({**a, "churn": 1}, 4000))
        burst = {**a, "contacts_month": 5000, "audience": 40000, "ramp_months": 1}
        self.assertTrue(over(burst, 5000))  # a peak in the first year counts, not only the last year

    def test_bounds_are_one_case_in_ten(self):
        import random
        lo, hi = model.edges(10, 6, 12)
        r = random.Random(2)
        xs = [r.triangular(lo, hi, 10) for _ in range(40000)]
        self.assertAlmostEqual(sum(x < 6 for x in xs) / 40000, 0.1, delta=0.01)
        self.assertAlmostEqual(sum(x > 12 for x in xs) / 40000, 0.1, delta=0.01)
        self.assertEqual(model.edges(5, 5, 5), (5, 5))

    def test_channel_runs_dry(self):
        a = {k: float(v) for k, v in fixture.row("x", "y", 1)["numbers"].items() if k in model.INPUTS}
        path = model.simulate({**a, "audience": 1000}, 60)
        self.assertAlmostEqual(sum(m["new"] for m in path), 1000 * a["conversion"])
        self.assertEqual(path[-1]["new"], 0)

    def test_margin_of_safety(self):
        a = {k: float(v) for k, v in fixture.row("x", "y", 1)["numbers"].items() if k in model.INPUTS}
        m = {**plan.RULES, "max_ask": 1000}
        s = model.margin_of_safety(a, m, 5000)
        self.assertGreater(s, 1)
        self.assertFalse(model.fails(model.worsen(a, s), m, 5000))
        self.assertTrue(model.fails(model.worsen(a, s + 0.01), m, 5000))
        self.assertLess(model.margin_of_safety({**a, "price": 10}, m, 5000), 1)


if __name__ == "__main__":
    unittest.main()
