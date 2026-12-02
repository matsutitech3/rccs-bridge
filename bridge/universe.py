"""Company registry: a systematic list of Japanese listed companies from reputable public sources.

  1. JPX 東証上場銘柄一覧 (monthly Excel): code, name, market segment, 33/17-sector, TOPIX size class.
  2. FSA EDINET code list (CSV in a zip, Shift-JIS): EDINET code, English name, capital, fiscal year end, address, corporate number.
Both can be downloaded automatically (refresh) or dropped into data/universe/ and loaded (works offline / behind proxies).
The registry is joined on the securities code. Tracking rules live in data/universe.yaml.
"""
import csv
import io
import re
import unicodedata
import zipfile
from pathlib import Path

import httpx
import yaml

from . import config, db, netpolicy

SIZE_ORDER = {"TOPIX Core30": 0, "TOPIX Large70": 1, "TOPIX Mid400": 2, "TOPIX Small 1": 3, "TOPIX Small 2": 4}
_SUFFIX = re.compile(r"(株式会社|\(株\)|㈱|有限会社|㈲|合同会社|ホールディングス|ホールディング|ｈｏｌｄｉｎｇｓ|holdings?|co\.,?\s*ltd\.?|corporation|corp\.?|inc\.?|company|limited|ltd\.?|group)", re.I)


def norm_name(s: str) -> str:
    t = unicodedata.normalize("NFKC", s or "").lower()
    t = _SUFFIX.sub("", t)
    return re.sub(r"[\s・･\.\-_,'’]+", "", t)


def _n(s) -> str:
    return unicodedata.normalize("NFKC", str(s if s is not None else "")).strip()


def _clean(v) -> str:
    v = _n(v)
    return "" if v in ("-", "－", "ー", "nan", "None") else v


# ---------------------------------------------------------------------------------------------- JPX
def _read_table(path: Path) -> list[list]:
    suf = path.suffix.lower()
    if suf == ".xlsx":
        import openpyxl
        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
        return [list(r) for r in wb.worksheets[0].iter_rows(values_only=True)]
    if suf == ".xls":
        import xlrd
        sh = xlrd.open_workbook(str(path)).sheet_by_index(0)
        return [sh.row_values(i) for i in range(sh.nrows)]
    raw = path.read_bytes()
    for enc in ("utf-8-sig", "cp932"):
        try:
            return list(csv.reader(io.StringIO(raw.decode(enc))))
        except UnicodeDecodeError:
            continue
    raise ValueError("cannot decode CSV")


def parse_jpx(path: str | Path) -> list[dict]:
    rows = _read_table(Path(path))
    hi = next((i for i, r in enumerate(rows) if any(_n(c) == "コード" for c in r)), None)
    if hi is None:
        raise ValueError("JPX file: header row containing 'コード' not found")
    head = [_n(c) for c in rows[hi]]

    def col(*names):
        for n in names:
            for i, h in enumerate(head):
                if h == n:
                    return i
        for n in names:
            for i, h in enumerate(head):
                if n in h:
                    return i
        return None

    ix = {k: col(*v) for k, v in {"code": ("コード",), "name": ("銘柄名",), "market": ("市場・商品区分",), "i33c": ("33業種コード",),
                                  "i33": ("33業種区分",), "i17": ("17業種区分",), "sizec": ("規模コード",), "size": ("規模区分",)}.items()}
    if ix["code"] is None or ix["name"] is None:
        raise ValueError("JPX file: required columns 'コード'/'銘柄名' not found")
    out = []
    for r in rows[hi + 1:]:
        def g(k):
            i = ix[k]
            return _clean(r[i]) if i is not None and i < len(r) else ""
        code = g("code")
        if code.endswith(".0"):
            code = code[:-2]
        if not code:
            continue
        market = g("market")
        if market and "内国株式" not in market:  # drop ETF/ETN/REIT/PRO Market funds etc.
            continue
        out.append({"sec_code": code, "name_ja": g("name"), "market": market, "industry33_code": g("i33c"), "industry33": g("i33"),
                    "industry17": g("i17"), "size_class": g("size")})
    return out


def upsert_jpx(rows: list[dict], source_detail: str = "") -> int:
    n = 0
    with db.db() as con:
        for r in rows:
            cid = f"JP-{r['sec_code']}"
            ex = con.execute("SELECT 1 FROM companies WHERE id=?", (cid,)).fetchone()
            vals = (r["name_ja"], norm_name(r["name_ja"]), r["sec_code"], r["market"], r["industry33_code"], r["industry33"], r["industry17"],
                    r["size_class"], "JPX 東証上場銘柄一覧", source_detail, db.now())
            if ex:
                con.execute("""UPDATE companies SET name_ja=?, name_norm=?, sec_code=?, market=?, industry33_code=?, industry33=?, industry17=?,
                               size_class=?, source=?, source_detail=?, updated_at=? WHERE id=?""", (*vals, cid))
            else:
                con.execute("""INSERT INTO companies(name_ja,name_norm,sec_code,market,industry33_code,industry33,industry17,size_class,source,source_detail,
                               updated_at,id,first_seen) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""", (*vals, cid, db.now()))
            n += 1
    return n


# ---------------------------------------------------------------------------------------------- EDINET code list
def parse_edinet_codelist(path: str | Path) -> list[dict]:
    p = Path(path)
    raw = p.read_bytes()
    if p.suffix.lower() == ".zip" or raw[:2] == b"PK":
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            name = next(n for n in z.namelist() if n.lower().endswith(".csv"))
            raw = z.read(name)
    text = None
    for enc in ("cp932", "utf-8-sig"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        raise ValueError("cannot decode EDINET code list")
    rows = list(csv.reader(io.StringIO(text)))
    hi = next((i for i, r in enumerate(rows) if any("EDINETコード" in _n(c) for c in r)), None)  # NFKC folds ＥＤＩＮＥＴ to EDINET
    if hi is None:
        raise ValueError("EDINET code list: header row not found")
    head = [_n(c) for c in rows[hi]]
    idx = {h: i for i, h in enumerate(head)}

    def find(sub):
        return next((i for h, i in idx.items() if sub in h), None)

    cols = {"edinet": find("EDINETコード"), "listed": find("上場区分"), "capital": find("資本金"), "fye": find("決算日"),
            "name": idx.get("提出者名"), "name_en": find("英字"), "addr": find("所在地"),
            "sec": find("証券コード"), "corp": find("法人番号"), "ind": find("提出者業種")}
    out = []
    for r in rows[hi + 1:]:
        def g(k):
            i = cols[k]
            return _clean(r[i]) if i is not None and i < len(r) else ""
        if not g("edinet"):
            continue
        out.append({"edinet_code": g("edinet"), "listed": g("listed"), "capital": g("capital"), "fye": g("fye"), "name": g("name"),
                    "name_en": g("name_en"), "address": g("addr"), "sec_code5": g("sec"), "corp_number": g("corp"), "industry": g("ind")})
    return out


def enrich_edinet(rows: list[dict], source_detail: str = "") -> dict:
    matched = created = 0
    with db.db() as con:
        for r in rows:
            sec5 = r["sec_code5"]
            if not sec5:
                continue
            sec4 = sec5[:4]
            cap = None
            try:
                cap = float(r["capital"].replace(",", "")) * 1e6 if r["capital"] else None   # the EDINET code list gives millions of yen
            except ValueError:
                pass
            row = con.execute("SELECT id FROM companies WHERE sec_code=?", (sec4,)).fetchone()
            if row:
                con.execute("""UPDATE companies SET edinet_code=?, name_en=COALESCE(NULLIF(?,''),name_en), corp_number=COALESCE(NULLIF(?,''),corp_number),
                               capital_jpy=COALESCE(?,capital_jpy), fiscal_year_end=COALESCE(NULLIF(?,''),fiscal_year_end),
                               address=COALESCE(NULLIF(?,''),address), updated_at=?, source_detail=COALESCE(NULLIF(?,''),source_detail) WHERE id=?""",
                            (r["edinet_code"], r["name_en"], r["corp_number"], cap, r["fye"], r["address"], db.now(), source_detail, row[0]))
                matched += 1
            elif r["listed"] == "上場":
                con.execute("""INSERT INTO companies(id,name_ja,name_norm,name_en,sec_code,edinet_code,corp_number,capital_jpy,fiscal_year_end,address,market,
                               industry33,source,source_detail,first_seen,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                            (f"JP-{sec4}", r["name"], norm_name(r["name"]), r["name_en"], sec4, r["edinet_code"], r["corp_number"], cap, r["fye"],
                             r["address"], "", r["industry"], "FSA EDINET コードリスト", source_detail, db.now(), db.now()))
                created += 1
    return {"matched": matched, "created_from_edinet_only": created}


# ---------------------------------------------------------------------------------------------- download / load
def _download(url: str, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    with netpolicy.Client(timeout=120, follow_redirects=True, headers={"User-Agent": f"RCCSBridge/0.4 ({config.CONTACT})"}) as c:
        r = c.get(url)
        r.raise_for_status()
        dest.write_bytes(r.content)


def refresh() -> dict:
    """Download both lists into data/universe/ and load them. On failure, tell the operator to place the files manually."""
    d = config.DATA_DIR / "universe"
    res: dict = {"downloaded": [], "errors": []}
    for url, name in ((config.JPX_URL, "data_j.xlsx"), (config.EDINET_CODELIST_URL, "Edinetcode.zip")):
        try:
            _download(url, d / name)
            res["downloaded"].append(name)
        except Exception as e:
            res["errors"].append(f"{name}: {type(e).__name__}: {e}")
    if res["errors"]:
        res["hint"] = f"Download the files manually (JPX 東証上場銘柄一覧 data_j.xlsx; EDINET コードリスト Edinetcode.zip) into {d} and run load."
    res["loaded"] = load_local()
    return res


def load_local() -> dict:
    d = config.DATA_DIR / "universe"
    out: dict = {}
    jpx = next((p for p in (d / "data_j.xlsx", d / "data_j.xls", d / "data_j.csv") if p.exists()), None)
    if jpx:
        out["jpx"] = {"file": jpx.name, "companies": upsert_jpx(parse_jpx(jpx), jpx.name)}
    ed = next((p for p in (d / "Edinetcode.zip", d / "EdinetcodeDlInfo.csv") if p.exists()), None)
    if ed:
        out["edinet"] = {"file": ed.name, **enrich_edinet(parse_edinet_codelist(ed), ed.name)}
    if not out:
        out["note"] = f"no files in {d}"
    return out


# ---------------------------------------------------------------------------------------------- tracking
def apply_tracking(cfg_path: Path | None = None) -> dict:
    cfg = yaml.safe_load((cfg_path or config.DATA_DIR / "universe.yaml").read_text(encoding="utf-8-sig"))["track"]
    markets, inds, sizes = cfg.get("markets") or [], cfg.get("industries33") or [], cfg.get("size_classes") or []
    inc, exc = {str(x) for x in cfg.get("include") or []}, {str(x) for x in cfg.get("exclude") or []}
    cap = int(cfg.get("max_companies") or 0)
    with db.db() as con:
        rows = db.rows(con, "SELECT id, sec_code, market, industry33, size_class FROM companies")
        chosen = []
        for r in rows:
            if r["sec_code"] in exc:
                continue
            ok = (not markets or any(m in (r["market"] or "") for m in markets)) and (not inds or (r["industry33"] or "") in inds) \
                and (not sizes or (r["size_class"] or "") in sizes)
            if ok or r["sec_code"] in inc:
                chosen.append(r)
        chosen.sort(key=lambda r: (r["sec_code"] not in inc, SIZE_ORDER.get(r["size_class"] or "", 9), r["sec_code"]))
        if cap:
            forced = [r for r in chosen if r["sec_code"] in inc]
            rest = [r for r in chosen if r["sec_code"] not in inc]
            chosen = forced + rest[:max(0, cap - len(forced))]
        ids = [r["id"] for r in chosen]
        con.execute("UPDATE companies SET tracked=0")
        for i in range(0, len(ids), 500):
            batch = ids[i:i + 500]
            con.execute(f"UPDATE companies SET tracked=1 WHERE id IN ({','.join('?' * len(batch))})", batch)
        total = con.execute("SELECT COUNT(*) FROM companies").fetchone()[0]
    return {"registry": total, "tracked": len(ids)}
