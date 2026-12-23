#!/usr/bin/env python3
"""카쿰 정산 시트('M월 D일 판매/분배표' 탭)를 읽어 settle-MMDD.html 을 만든다.

계산은 하지 않고 시트가 계산한 값을 옮긴다. 대신 합계가 서로 맞는지 확인하고,
하나라도 어긋나면 그 회차는 쓰지 않는다(기존 페이지 유지).
"""
import argparse
import datetime as dt
import io
import json
import re
import sys
import urllib.request
from pathlib import Path

SHEET_ID = "1p7uq3QXzhQqVw6Z1DxhbwAcQVumiNMvSV5DcxqRFGs4"
ROOT = Path(__file__).resolve().parent.parent
TEMPLATE = Path(__file__).with_name("settle_template.html")
KST = dt.timezone(dt.timedelta(hours=9))
START = dt.date(2026, 12, 20)  # 이전 회차 페이지는 손으로 만든 것이라 건드리지 않는다
WINDOW_DAYS = 21  # 늦게 팔린 물품까지 반영하는 기간. 지나면 페이지를 고정한다
MAX_LEFTOVER = 1000  # 정수 내림 잔액으로 볼 수 있는 최대치(메소)
INTERNAL_NOTE = re.compile(r"해석|확인 필요|캡처")  # 공개 페이지에 싣지 않을 작업 메모
EXP_ORDER = ["실비", "구인", "뿌리기", "기타", "분배 인센"]


class SheetError(Exception):
    """시트 값이 서로 맞지 않아 공개하면 안 되는 상태."""


def text(v):
    return "" if v is None else str(v).strip()


def num(v):
    if isinstance(v, (int, float)):
        return v
    s = text(v).replace(",", "").replace("명", "")
    if not s:
        return 0
    try:
        return float(s[:-1]) / 100 if s.endswith("%") else float(s)
    except ValueError:
        raise SheetError("숫자가 아닌 값: %r" % v)


def meso(v):
    return round(num(v))


def cell(grid, row, col):
    """row, col 은 0부터. 범위 밖은 None."""
    return grid[row][col] if row < len(grid) and col < len(grid[row]) else None


def find_row(grid, col, pred, start=0, what=""):
    for i in range(start, len(grid)):
        if pred(text(cell(grid, i, col))):
            return i
    raise SheetError("시트에서 '%s' 줄을 찾지 못함" % what)


def clean_note(note):
    note = re.sub(r"\s*\([^()]*\)", lambda m: "" if INTERNAL_NOTE.search(m.group()) else m.group(), text(note))
    return " · ".join(p for p in note.split(" · ") if p and not INTERNAL_NOTE.search(p))


def exp_type(name):
    if name.startswith("뿌리기"):
        return "뿌리기"
    if name.startswith("구인 인센"):
        return "구인"
    if name.startswith("분배 인센"):
        return "분배 인센"
    if "구입" in name:
        return "실비"
    return "기타"


def parse_sales(grid):
    head = find_row(grid, 1, lambda s: s == "물품", what="물품")
    end = find_row(grid, 1, lambda s: s == "합계", head, "판매 합계")
    sales = []
    for i in range(head + 1, end):
        item = text(cell(grid, i, 1))
        if not item:
            continue
        unit = meso(cell(grid, i, 5))
        note = clean_note(cell(grid, i, 9))
        if not unit:
            note = " · ".join(filter(None, ["미판매 (판매가 미정)", note]))
        sales.append({
            "item": item, "trt": text(cell(grid, i, 2)).replace("트", ""),
            "method": text(cell(grid, i, 3)), "qty": meso(cell(grid, i, 4)), "unit": unit,
            "gross": meso(cell(grid, i, 6)), "net": meso(cell(grid, i, 7)), "note": note,
        })
    sales.sort(key=lambda s: s["trt"])

    def setting(label):
        return num(cell(grid, find_row(grid, 0, lambda s: s.startswith(label), what=label), 2))

    head = find_row(grid, 1, lambda s: s == "항목", end, "경비 항목")
    stop = find_row(grid, 1, lambda s: s == "경비·인센 합계", head, "경비·인센 합계")
    exps = []
    for i in range(head + 1, stop):
        name = text(cell(grid, i, 1))
        if not name:
            continue
        kind, note = exp_type(name), clean_note(cell(grid, i, 4))
        if kind == "분배 인센":  # 시트 비고에는 입력 당시 수익이 적혀 있어 금액이 바뀌면 틀린 설명이 된다
            note = "수수료 후 수익의 %g%%, 상한 %s" % (
                setting("분배 인센율") * 100, format(meso(setting("분배 인센 상한")), ","))
        exps.append({"type": kind, "name": name, "to": text(cell(grid, i, 2)),
                     "amount": meso(cell(grid, i, 3)), "note": note})
    exps.sort(key=lambda e: EXP_ORDER.index(e["type"]))

    head = find_row(grid, 1, lambda s: s == "구매자", stop, "구매자")
    deducts = []
    for i in range(head + 1, len(grid)):
        if text(cell(grid, i, 1)) and meso(cell(grid, i, 2)):
            deducts.append({"name": text(cell(grid, i, 1)), "amount": meso(cell(grid, i, 2)),
                            "note": clean_note(cell(grid, i, 3))})
    return setting("거래소 수수료율"), sales, exps, deducts


def parse_dist(grid):
    label = find_row(grid, 0, lambda s: s.startswith("총 판매 수익"), what="총 판매 수익")
    top = [cell(grid, label + 1, c) for c in (0, 2, 4, 6, 8, 10)]
    head = find_row(grid, 0, lambda s: s == "순번", label, "순번")
    payer, mgr = [re.sub(r"^[①②]\s*|\s*지급$", "", text(cell(grid, head, c))) for c in (11, 12)]
    rows = []
    for i in range(head + 1, len(grid)):
        name = text(cell(grid, i, 1))
        if text(cell(grid, i, 0)) == "합계" or not name:
            continue
        v = [cell(grid, i, c) for c in range(13)]
        rows.append({
            "name": name, "job": text(v[2]), "r1": round(num(v[3]) * 100), "r2": round(num(v[4]) * 100),
            "share": meso(v[5]), "adjust": meso(v[6]), "deduct": meso(v[7]), "exp": meso(v[9]),
            "total": meso(v[10]), "p1": meso(v[11]), "p2": meso(v[12]),
        })
    return [meso(v) for v in top], payer, mgr, rows


def check(d, deducts):
    problems = []

    def same(what, a, b):
        if a != b:
            problems.append("%s: %s ≠ %s" % (what, format(a, ","), format(b, ",")))

    rows = d["rows"]
    total = lambda key: sum(r[key] for r in rows)
    same("판매 줄 합계와 총 판매 수익", sum(s["net"] for s in d["sales"]), d["total"])
    same("경비 줄 합계와 경비·인센 합계", sum(e["amount"] for e in d["exps"]), d["expTotal"])
    same("총 판매 - 경비와 분배 예산", d["total"] - d["expTotal"], d["budget"])
    same("분배표 인원과 출발 인원", len(rows), d["attN"])
    # 수령자·구매자 닉네임이 명단과 다르면 분배표에서 빠진다
    same("분배표에 붙은 경비와 경비·인센 합계", total("exp"), d["expTotal"])
    same("분배표에 붙은 구매 차감과 차감 목록", total("deduct"), sum(x["amount"] for x in deducts))
    for r in rows:
        same(r["name"] + " 총 수령액", r["share"] + r["adjust"] - r["deduct"] + r["exp"], r["total"])
        same(r["name"] + " ①+② 지급액", r["p1"] + r["p2"], r["total"])
    left = d["budget"] - total("share") - total("adjust")
    if not 0 <= left <= MAX_LEFTOVER:
        problems.append("분배 예산과 분배금 합계 차이가 큼: %s" % format(left, ","))
    if problems:
        raise SheetError(" / ".join(problems))


def make_foot(d, deducts):
    n = lambda v: format(v, ",")
    adjust = sum(r["adjust"] for r in d["rows"])
    out = ["수수료: 거래소·직접 교환 %g%%, 상점 판매 0%%." % d["feeRate"],
           "분배금 합계 %s%s + 정수 내림 잔액 %s = 분배 예산 %s." % (
               n(d["distributed"]), " + 조정 %s" % n(adjust) if adjust else "", n(d["leftover"]), n(d["budget"]))]
    for r in d["rows"]:
        if r["r1"] != 100 or r["r2"] != 100:
            out.append("%s 분배율: 1트 %d%%, 2트 %d%%." % (r["name"], r["r1"], r["r2"]))
    for x in deducts:
        out.append("구매 차감: %s -%s%s." % (x["name"], n(x["amount"]), " (%s)" % x["note"] if x["note"] else ""))
    unsold = sum(1 for s in d["sales"] if not s["unit"])
    if unsold:
        out.append("'미판매'로 표시된 물품 %d건은 합계에 포함되지 않았고, 판매되면 분배금이 늘어납니다." % unsold)
    out.append("이 페이지는 정산 시트에서 자동으로 만들어지며 수정할 수 없습니다.")
    return " ".join(out)


def build(date, sales_grid, dist_grid):
    """(페이지 데이터, 하단 설명). 아직 판매 입력이 없는 회차면 None."""
    for grid in (sales_grid, dist_grid):
        for row in grid:
            for v in row:
                if isinstance(v, str) and re.match(r"#(N/A|REF!|VALUE!|NAME\?|DIV/0!|NUM!|ERROR!)", v):
                    raise SheetError("시트에 수식 오류가 있음: %s" % v)
    fee, sales, exps, deducts = parse_sales(sales_grid)
    (total, exp_total, budget, att, unit1, unit2), payer, mgr, rows = parse_dist(dist_grid)
    if not total and not any(s["net"] for s in sales):
        return None
    distributed = sum(r["share"] for r in rows)
    d = {
        "label": "%d월 %d일 회차" % (date.month, date.day), "manager": mgr, "feeRate": round(fee * 100, 2),
        "updated": "", "total": total, "expTotal": exp_total, "budget": budget, "attN": att,
        "unit1": unit1, "unit2": unit2, "distributed": distributed,
        "leftover": budget - distributed - sum(r["adjust"] for r in rows),
        "sales": sales, "exps": exps, "rows": rows,
    }
    if payer and payer != mgr and any(r["p1"] for r in rows):
        d.update(payer=payer, mgr=mgr)
    check(d, deducts)
    return d, make_foot(d, deducts)


def js(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")


def render(d, foot):
    parts = {"LABEL": d["label"], "DATA": js(d), "FOOT": js(foot)}
    return re.sub(r"\{\{(LABEL|DATA|FOOT)\}\}", lambda m: parts[m.group(1)], TEMPLATE.read_text(encoding="utf-8"))


def write_page(path, d, foot, today):
    """갱신일 말고 달라진 것이 있을 때만 쓴다."""
    if path.exists():
        old = path.read_text(encoding="utf-8")
        m = re.search(r'"updated":"([^"]*)"', old)
        if m and render(dict(d, updated=m.group(1)), foot) == old:
            return False
    path.write_text(render(dict(d, updated="%d/%d" % (today.month, today.day)), foot), encoding="utf-8")
    return True


def weeks(titles, today):
    """판매·분배표 탭이 둘 다 있고 자동 생성 기간 안에 있는 회차 날짜."""
    out = []
    for t in titles:
        m = re.fullmatch(r"(\d+)월 (\d+)일 판매", t)
        if not m or t.replace("판매", "분배표") not in titles:
            continue
        for year in (today.year, today.year - 1):
            try:
                date = dt.date(year, int(m.group(1)), int(m.group(2)))
            except ValueError:
                continue
            if START <= date <= today and (today - date).days <= WINDOW_DAYS:
                out.append(date)
    return sorted(out)


def load_workbook(path):
    import openpyxl
    if path:
        src = path
    else:
        url = "https://docs.google.com/spreadsheets/d/%s/export?format=xlsx" % SHEET_ID
        with urllib.request.urlopen(url, timeout=60) as r:
            src = io.BytesIO(r.read())
    book = openpyxl.load_workbook(src, data_only=True)
    return {ws.title: [list(row) for row in ws.iter_rows(values_only=True)] for ws in book.worksheets}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--xlsx", help="내려받은 시트 파일(없으면 공개 링크에서 받음)")
    ap.add_argument("--out", type=Path, default=ROOT)
    ap.add_argument("--warn-only", action="store_true", help="시트 값이 안 맞아도 실패로 끝내지 않음(입력 중일 때)")
    args = ap.parse_args()
    today = dt.datetime.now(KST).date()
    tabs = load_workbook(args.xlsx)
    failed = False
    for date in weeks(tabs, today):
        name = "settle-%02d%02d.html" % (date.month, date.day)
        prefix = "%d월 %d일 " % (date.month, date.day)
        try:
            built = build(date, tabs[prefix + "판매"], tabs[prefix + "분배표"])
        except SheetError as e:
            failed = True
            print("::%s::%s 갱신 안 함 (기존 페이지 유지): %s" % ("warning" if args.warn_only else "error", name, e))
            continue
        if built is None:
            print("%s: 판매 입력 전이라 건너뜀" % name)
        else:
            print("%s: %s" % (name, "새로 씀" if write_page(args.out / name, *built, today) else "바뀐 내용 없음"))
    return 1 if failed and not args.warn_only else 0


if __name__ == "__main__":
    sys.exit(main())
