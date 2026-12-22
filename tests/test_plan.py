import copy
import pathlib
import sys
import tempfile
import unittest

HERE = pathlib.Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent / "tools")]
import fixture
import model
import pitch
import plan


def make(change=lambda d: None, data=None, stages=("idea", "research", "finance", "audit", "committee"), after=lambda root: None):
    d = data or copy.deepcopy(fixture.files())
    change(d)
    ids = [c["id"] for n in d if n.startswith("claims/") for c in d[n]]
    if not d["audit.json"]["claims"]:
        d["audit.json"]["claims"] = [{"id": i, "verdict": "supported", "note": "цитата говорит то же"} for i in ids]
    keep = {f for s in stages for f in plan.STAGES[s]}
    root = fixture.write(tempfile.mkdtemp(), {k: v for k, v in d.items() if k in keep})
    if "finance" in stages:
        fixture.write(root, {"model.json": model.build(d["assumptions.json"], plan.Plan(root).m)})
    if "committee" in stages:
        (root / "pitch.svg").touch()
        p = plan.Plan(root)
        (root / "pitch.svg").write_text(pitch.draw(p, p.m, plan.gates(p), plan.market_sizes(p))[0])
    after(root)
    return plan.check(root)


class PlanTest(unittest.TestCase):
    def broken(self, words, change=lambda d: None, **kw):
        p = make(change, **kw)
        self.assertTrue(any(words in e for e in p.errors), p.errors)

    def test_good_plan_passes(self):
        p = make()
        self.assertEqual(p.errors, [])
        self.assertEqual({g["decision"] for g in plan.gates(p).values()}, {"go"})

    def test_each_stage_alone_passes(self):
        names = list(plan.STAGES)
        for i in range(1, len(names)):
            self.assertEqual(make(stages=names[:i]).errors, [], names[:i])

    def test_one_research_scope_alone_passes(self):
        d = {k: v for k, v in fixture.files().items() if k in ("idea.json", "claims/ideas.json", "market.json", "claims/market.json")}
        p = plan.check(fixture.write(tempfile.mkdtemp(), d))
        self.assertEqual(p.errors, [])
        self.assertNotIn("research", plan.gates(p))

    def test_next_stage_needs_all_research(self):
        self.broken("нет файлов", after=lambda r: (r / "gtm.json").unlink())

    def test_any_budget(self):
        breaking = []
        for scale, cur in ((0.001, "$"), (1, "€"), (5_000_000, "$")):
            plan.MANDATES["test"] = {"currency": cur, "geography": "X", "max_ask": 1000 * scale, "conditions": ""}
            p = make(data=fixture.files(scale, "test"))
            self.assertEqual((p.errors, {g["decision"] for g in plan.gates(p).values()}), ([], {"go"}), scale)
            breaking.append([k for k, v in p.get("model.json")["breaking"].items() if v is not None])
            plan.MANDATES["test"]["max_ask"] = 100 * scale
            p = make(data=fixture.files(scale, "test"), stages=["idea", "research", "finance"])
            self.assertIn("больше денег", plan.gates(p)["finance"]["why"], scale)
        self.assertTrue(breaking[0] == breaking[1] == breaking[2], breaking)

    def test_unknown_budget(self):
        self.broken("mandate", lambda d: d["idea.json"].update(mandate="моё"), stages=["idea"])

    def test_number_not_in_quote(self):
        self.broken("нет в цитате", lambda d: d["claims/ideas.json"][0].update(value=90000))

    def test_critical_claim_needs_another_publisher(self):
        self.broken("другого издателя", lambda d: d["claims/ideas.json"][1].update(url="https://www.stats.example/x"))

    def test_old_source(self):
        self.broken("вне срока", lambda d: d["claims/ideas.json"][2].update(published="2015-01"))

    def test_hand_written_number_on_pitch(self):
        self.broken("вписано руками", lambda d: d["pitch.json"].update(problem="Кофейня теряет 900 €"))

    def test_changed_model(self):
        self.broken("не совпал с пересчётом", after=lambda r: (r / "model.json").write_text("{}"))

    def test_changed_pitch(self):
        self.broken("не совпал со сборкой", after=lambda r: (r / "pitch.svg").write_text("<svg/>"))

    def test_text_too_long(self):
        self.broken("не помещается", lambda d: d["pitch.json"].update(problem="очень длинное описание " * 20))

    def test_market_estimates_apart(self):
        p = make(lambda d: d["market.json"]["top_down_share"].update(value=0.05), stages=["idea", "research"])
        self.assertEqual((p.errors, plan.gates(p)["research"]["decision"]), ([], "kill"))

    def test_unsupported_claim_returns(self):
        def doubt(d):
            d["audit.json"]["claims"] = [{"id": c["id"], "verdict": "unsupported" if c["id"] == "rival" else "supported", "note": "x"} for n in d if n.startswith("claims/") for c in d[n]]
        p = make(doubt, stages=["idea", "research", "finance", "audit"])
        self.assertEqual((p.errors, plan.gates(p)["audit"]["decision"]), ([], "return"))
        self.broken("дальше идти нельзя", doubt)

    def test_agent_cannot_claim_live_customers(self):
        self.broken("разговор с клиентом", lambda d: d["customers.json"].update(live_evidence=["10 интервью"]))

    def test_assumption_without_basis(self):
        self.broken("untested", lambda d: d["assumptions.json"]["cac"].pop("untested"))

    def test_too_small_market_kills_and_passes(self):
        def small(d):
            d["claims/ideas.json"][0].update(value=200, quote="There are 200 independent cafes in the region")
        p = make(small, stages=["idea"])
        self.assertEqual(p.errors, [])
        self.assertEqual(plan.gates(p)["idea"]["decision"], "kill")
        self.broken("дальше идти нельзя", small)

    def test_bad_economics_kills_and_passes(self):
        p = make(lambda d: d["assumptions.json"]["cac"].update(value=2000, worst=2500, best=1500), stages=["idea", "research", "finance"])
        self.assertEqual(p.errors, [])
        self.assertEqual(plan.gates(p)["finance"]["decision"], "kill")

    def test_two_calculations_agree(self):
        a = {k: v["value"] for k, v in fixture.files()["assumptions.json"].items()}
        for churn, wait, scale in ((0.0, 0, 1), (0.03, 6, 1e-3), (0.5, 24, 1e6), (1.0, 80, 1)):
            b = {k: v * scale if k in ("price", "variable_cost", "cac", "fixed_cost", "launch_cost") else v for k, v in {**a, "churn": churn, "launch_months": wait}.items()}
            one, two = model.simulate(b, 60)[-1]["total"], model.total_by_cohorts(b, 60)
            self.assertLess(abs(one - two), 1e-9 * model.a_size(b, 60))

    def test_quote_search(self):
        page = plan.plain(b"<p>There are <b>60,000</b> independent&nbsp;cafes</p><script>x</script>", "text/html", "https://a")
        self.assertIn(plan.squash("60,000 independent cafes"), plan.squash(page))


if __name__ == "__main__":
    unittest.main()
