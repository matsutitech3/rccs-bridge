"""EDINET collector: what listed companies themselves say in their annual securities reports (有価証券報告書).

Signals per filing (company's own words, so the strongest public evidence):
  * 経営方針、経営環境及び対処すべき課題等 -> kind `edinet_issues` (grade B: the company's stated challenges)
  * 研究開発活動                           -> kind `edinet_rd`     (grade C: stated R&D direction) + R&D expense in JPY
Needs EDINET_API_KEY (free: https://api.edinet-fsa.go.jp/api/auth/index.aspx?mode=1) and a loaded company registry.
API v2: GET /api/v2/documents.json?date=YYYY-MM-DD&type=2 ; GET /api/v2/documents/{docID}?type=5 (zip of UTF-16 TSV).
Parsing is unit-tested on synthetic archives; the live API path has NOT been exercised from the build sandbox.
"""
import csv
import io
import re
import time
import zipfile
from datetime import date, timedelta

import httpx

from .. import netpolicy

from .. import config, db, store

BASE = "https://api.edinet-fsa.go.jp/api/v2"
RD_ELEMENT = "ResearchAndDevelopmentActivitiesTextBlock"
ISSUES_ELEMENTS = ("BusinessPolicyBusinessEnvironmentIssuesToAddressEtcTextBlock", "IssuesToBeAddressedTextBlock")
RD_EXPENSE_ELEMENT = "ResearchAndDevelopmentExpensesResearchAndDevelopmentActivities"
ANNUAL_REPORT = "120"


def _strip_html(s: str) -> str:
    s = re.sub(r"<[^>]+>", " ", s)
    s = s.replace("&nbsp;", " ").replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">")
    return re.sub(r"\s+", " ", s).strip()


def _rows(zip_bytes: bytes):
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as z:
        for name in z.namelist():
            if not name.lower().endswith(".csv"):
                continue
            raw = z.read(name)
            for enc in ("utf-16", "utf-8-sig", "cp932"):
                try:
                    text = raw.decode(enc)
                    break
                except UnicodeDecodeError:
                    continue
            else:
                continue
            rd = csv.reader(io.StringIO(text), delimiter="\t")
            header = next(rd, [])
            try:
                i_el = next(i for i, h in enumerate(header) if "要素ID" in h or h.lower().startswith("element"))
                i_val = next(i for i, h in enumerate(header) if h.strip('"') in ("値", "value") or h.lower().startswith("value"))
            except StopIteration:
                continue
            i_year = next((i for i, h in enumerate(header) if "相対年度" in h), None)
            for row in rd:
                if len(row) > max(i_el, i_val):
                    yield row[i_el], row[i_val], (row[i_year] if i_year is not None and i_year < len(row) else "")


def _rows_ctx(zip_bytes: bytes):
    """Yield (element id, context id, value) from every CSV in an XBRL-CSV zip (contexts such as CurrentYearDuration, Prior1YearInstant)."""
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as z:
        for name in z.namelist():
            if not name.lower().endswith(".csv"):
                continue
            raw = z.read(name)
            text = None
            for enc in ("utf-16", "utf-8-sig", "cp932"):
                try:
                    text = raw.decode(enc)
                    break
                except UnicodeDecodeError:
                    continue
            if text is None:
                continue
            rd = csv.reader(io.StringIO(text), delimiter="\t")
            header = next(rd, [])
            try:
                i_el = next(i for i, h in enumerate(header) if "要素ID" in h or h.lower().startswith("element"))
                i_ctx = next(i for i, h in enumerate(header) if "コンテキストID" in h or h.lower().startswith("context"))
                i_val = next(i for i, h in enumerate(header) if h.strip('"') in ("値", "value") or h.lower().startswith("value"))
            except StopIteration:
                continue
            for row in rd:
                if len(row) > max(i_el, i_ctx, i_val):
                    yield row[i_el], row[i_ctx], row[i_val]


# fact key -> element local names, best first. Summary-of-business-results elements carry five fiscal years in one filing.
FIN_ELEMENTS = {
    "revenue": ["NetSalesSummaryOfBusinessResults", "RevenueIFRSSummaryOfBusinessResults", "OperatingRevenue1SummaryOfBusinessResults",
                "RevenuesUSGAAPSummaryOfBusinessResults", "NetSales", "Revenue"],
    "operating_income": ["OperatingIncome", "OperatingProfitLossIFRS", "OperatingIncomeLoss"],
    "ordinary_income": ["OrdinaryIncomeLossSummaryOfBusinessResults", "OrdinaryIncome"],
    "net_income": ["ProfitLossAttributableToOwnersOfParentSummaryOfBusinessResults", "ProfitLossAttributableToOwnersOfParentIFRSSummaryOfBusinessResults",
                   "NetIncomeLossSummaryOfBusinessResults", "ProfitLossAttributableToOwnersOfParent"],
    "total_assets": ["TotalAssetsSummaryOfBusinessResults", "TotalAssetsIFRSSummaryOfBusinessResults", "TotalAssets"],
    "net_assets": ["NetAssetsSummaryOfBusinessResults", "EquityIFRSSummaryOfBusinessResults", "NetAssets"],
    "employees": ["NumberOfEmployees"],
    "rd_expense": ["ResearchAndDevelopmentExpensesResearchAndDevelopmentActivities", "ResearchAndDevelopmentExpensesSummaryOfBusinessResults"],
}
_CTX = re.compile(r"^(?:CurrentYear|Prior(\d)Year)(?:Duration|Instant)$")


def extract_financials(zip_bytes: bytes, fy_end_year: int) -> dict[str, dict[str, float]]:
    """{fact key: {fiscal year (str): value in yen, or headcount}} from one annual securities report (consolidated figures only)."""
    best: dict[tuple, tuple[int, float]] = {}
    lookup = {n: (k, i) for k, names in FIN_ELEMENTS.items() for i, n in enumerate(names)}
    for el, ctx, val in _rows_ctx(zip_bytes):
        m = _CTX.match(ctx)
        hit = lookup.get(el.split(":")[-1])
        if not m or not hit:
            continue
        digits = val.replace(",", "").replace("△", "-").strip()
        try:
            num = float(digits)
        except ValueError:
            continue
        key, prio = hit
        year = str(fy_end_year - int(m.group(1) or 0))
        if (key, year) not in best or prio < best[(key, year)][0]:
            best[(key, year)] = (prio, num)
    out: dict[str, dict[str, float]] = {}
    for (key, year), (_, num) in best.items():
        out.setdefault(key, {})[year] = num
    return out


def store_financials(company_id: str, fin: dict, doc_id: str) -> int:
    url = f"https://disclosure2.edinet-fsa.go.jp/WZEK0040.aspx?{doc_id},,"
    n = 0
    with db.db() as con:
        for key, series in fin.items():
            for year, num in series.items():
                con.execute("INSERT OR REPLACE INTO company_facts(company_id,key,period,value_num,value_text,unit,source,url,fetched_at) VALUES(?,?,?,?,?,?,?,?,?)",
                            (company_id, key, year, num, "", "persons" if key == "employees" else "JPY", "edinet", url, db.now()))
                n += 1
    return n


def extract_sections(zip_bytes: bytes) -> dict:
    out: dict = {"rd": None, "issues": None, "rd_expense_yen": None}
    for el, val, year in _rows(zip_bytes):
        if el.endswith(RD_ELEMENT) and not out["rd"]:
            out["rd"] = _strip_html(val) or None
        elif any(el.endswith(x) for x in ISSUES_ELEMENTS) and not out["issues"]:
            out["issues"] = _strip_html(val) or None
        elif el.endswith(RD_EXPENSE_ELEMENT) and (out["rd_expense_yen"] is None or "当期" in year):
            digits = re.sub(r"[^\d.\-]", "", val)
            try:
                out["rd_expense_yen"] = float(digits) if digits else None
            except ValueError:
                pass
    return out


def extract_rd_text(zip_bytes: bytes) -> str | None:  # kept for compatibility
    return extract_sections(zip_bytes)["rd"]


def tracked_by_sec5() -> dict[str, dict]:
    with db.db() as con:
        return {(r["sec_code"] + "0")[:5]: r for r in db.rows(con, "SELECT id, name_ja, industry33, sec_code FROM companies WHERE tracked=1 AND sec_code IS NOT NULL")}


def ingest(start: date, end: date, delay: float = 1.0) -> dict:
    if not config.EDINET_API_KEY:
        raise RuntimeError("EDINET_API_KEY is not set")
    t0, comps = db.now(), tracked_by_sec5()
    if not comps:
        raise RuntimeError("no tracked companies: load the registry (Status tab or `bridge universe-load`) and apply tracking first")
    added, errors, docs, nfin = 0, [], 0, 0
    d = start
    with netpolicy.Client(timeout=60, headers={"User-Agent": f"RCCSBridge/0.4 ({config.CONTACT})"}) as c:
        while d <= end:
            try:
                r = c.get(f"{BASE}/documents.json", params={"date": d.isoformat(), "type": 2, "Subscription-Key": config.EDINET_API_KEY})
                r.raise_for_status()
                for doc in r.json().get("results") or []:
                    sc = doc.get("secCode") or ""
                    if doc.get("docTypeCode") != ANNUAL_REPORT or sc not in comps or doc.get("csvFlag") != "1":
                        continue
                    z = c.get(f"{BASE}/documents/{doc['docID']}", params={"type": 5, "Subscription-Key": config.EDINET_API_KEY})
                    z.raise_for_status()
                    sec = extract_sections(z.content)
                    try:
                        pe = doc.get("periodEnd") or ""
                        fin = extract_financials(z.content, int(pe[:4])) if pe[:4].isdigit() else {}
                        nfin += store_financials(comps[sc]["id"], fin, doc["docID"]) if fin else 0
                    except Exception as ex:  # financials are a bonus: never lose the need text because of them
                        errors.append(f'{doc.get("docID")}: financials: {ex}')
                    time.sleep(delay)
                    docs += 1
                    comp = comps[sc]
                    spend = (sec["rd_expense_yen"] / 1e6) if sec["rd_expense_yen"] else None
                    prov = {"docID": doc["docID"], "periodEnd": doc.get("periodEnd"), "submitted": doc.get("submitDateTime"), "filer": doc.get("filerName")}
                    url = f'https://disclosure2.edinet-fsa.go.jp/WZEK0040.aspx?{doc["docID"]},,'
                    with db.db() as con:
                        for kind, key in (("edinet_issues", "issues"), ("edinet_rd", "rd")):
                            if sec[key]:
                                label = "対処すべき課題" if kind == "edinet_issues" else "研究開発活動"
                                added += store.add_need(con, source="edinet", kind=kind, company=comp["name_ja"], company_id=comp["id"],
                                                        sector=comp["industry33"] or "", title=f'{comp["name_ja"]} {label} {doc.get("periodEnd","")}',
                                                        text=sec[key], url=url, published=(doc.get("submitDateTime") or "")[:10],
                                                        rd_spend_jpy_m=spend, source_key=f'edinet:{doc["docID"]}:{kind}',
                                                        provenance=prov) is not None
                        con.execute("INSERT OR REPLACE INTO company_checks(company_id,source,last_checked,status,n_new,detail) VALUES(?,?,?,?,?,?)",
                                    (comp["id"], "edinet", db.now(), "ok", 1, doc["docID"]))
            except Exception as ex:
                errors.append(f"{d}: {ex}")
            d += timedelta(days=1)
            time.sleep(delay)
    status = "ok" if not errors else ("partial" if added else "failed")
    store.log_run("edinet", status, f"filings={docs}; added={added}; financial_facts={nfin}; errors={errors[:3]}", t0)
    return {"filings": docs, "added": added, "financial_facts": nfin, "errors": errors[:5]}
