import copy
import datetime as dt
import json
import re
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import make_settle as ms

DATE = dt.date(2026, 12, 20)
TABS = json.loads((ROOT / "tests" / "sheet_1220.json").read_text(encoding="utf-8"))


class MakeSettle(unittest.TestCase):
    def setUp(self):
        self.sales, self.dist = copy.deepcopy(TABS["판매"]), copy.deepcopy(TABS["분배표"])

    def build(self):
        return ms.build(DATE, self.sales, self.dist)

    def row(self, grid, col, start):
        return next(r for r in grid if len(r) > col and str(r[col]).startswith(start))

    def test_1220_figures(self):
        d, foot = self.build()
        self.assertEqual(
            [d[k] for k in ("total", "expTotal", "budget", "attN", "unit1", "unit2", "distributed", "leftover")],
            [249216172, 12800000, 236416172, 21, 6143121, 5407321, 236416161, 11])
        totals = {r["name"]: r["total"] for r in d["rows"]}
        self.assertEqual((totals["꼴동"], totals["화살아껴쓰기"], totals["표웅식"]), (11550442, 5707321, 22050442))
        self.assertNotIn("payer", d)
        self.assertEqual((d["manager"], d["feeRate"]), ("표웅식", 5))
        self.assertIn("화살아껴쓰기 분배율: 1트 0%, 2트 100%", foot)
        self.assertIn("물품 3건", foot)

    def test_internal_notes_are_dropped(self):
        d, _ = self.build()
        self.assertNotRegex(json.dumps(d, ensure_ascii=False), "확인 필요|해석|캡처|2.185억")
        self.assertIn("1순위 삼봉알 (구인: 뀨쀼토) · 예약금 수령 완", [s["note"] for s in d["sales"]])
        self.assertIn("상점 판매: 케이그 31만 + 블루마린 38만 + 다크 샬리트 35만 = 104만", [s["note"] for s in d["sales"]])

    def test_expense_types(self):
        types = [e["type"] for e in self.build()[0]["exps"]]
        self.assertEqual({t: types.count(t) for t in types}, {"실비": 2, "구인": 5, "뿌리기": 3, "분배 인센": 1})

    def test_unlisted_receiver_is_refused(self):
        self.row(self.dist, 1, "좌우중간")[9] = "0"
        with self.assertRaisesRegex(ms.SheetError, "분배표에 붙은 경비"):
            self.build()

    def test_sum_mismatch_is_refused(self):
        self.row(self.sales, 1, "혼돈의 주문서")[7] = "1"
        with self.assertRaisesRegex(ms.SheetError, "판매 줄 합계"):
            self.build()

    def test_formula_error_is_refused(self):
        self.dist[8][10] = "#N/A"
        with self.assertRaisesRegex(ms.SheetError, "수식 오류"):
            self.build()

    def test_empty_week_is_skipped(self):
        head = next(i for i, r in enumerate(self.sales) if len(r) > 1 and r[1] == "물품")
        end = next(i for i, r in enumerate(self.sales) if len(r) > 1 and r[1] == "합계")
        self.sales[head + 1:end] = []
        self.dist[4][0] = "0"
        self.assertIsNone(self.build())

    def test_page_rewritten_only_when_changed(self):
        d, foot = self.build()
        with tempfile.TemporaryDirectory() as tmp:
            page = Path(tmp) / "settle-1220.html"
            self.assertTrue(ms.write_page(page, d, foot, dt.date(2026, 12, 23)))
            self.assertFalse(ms.write_page(page, d, foot, dt.date(2026, 12, 24)))
            self.assertIn('"updated":"12/23"', page.read_text(encoding="utf-8"))
            d["sales"][0]["note"] = "</script>"
            self.assertTrue(ms.write_page(page, d, foot, dt.date(2026, 12, 24)))
            html = page.read_text(encoding="utf-8")
            self.assertEqual(html.count("</script>"), 1)
            self.assertNotRegex(html, r"\{\{\w+\}\}")

    def test_weeks(self):
        names = ["12월 13일", "12월 20일", "12월 27일", "1월 3일"]
        titles = [n + s for n in names for s in (" 판매", " 분배표")] + ["12월 20일 자쿰 정산", "명단 기준"]
        self.assertEqual(ms.weeks(titles, dt.date(2026, 12, 28)), [DATE, dt.date(2026, 12, 27)])
        self.assertEqual(ms.weeks(titles, dt.date(2027, 1, 12)), [dt.date(2026, 12, 27), dt.date(2027, 1, 3)])


if __name__ == "__main__":
    unittest.main()
