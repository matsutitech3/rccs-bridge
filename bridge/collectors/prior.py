"""Synthesized needs (grade E): explicit hypotheses, never evidence.

  * prior          – the sector prior in data/sector_priors.yaml applied to a registered company (deterministic, no LLM).
  * llm_hypothesis – optional: the configured LLM proposes 2-3 plausible simulation/AI challenges for the company *given its real signals*;
                     stored with grade E and the real-signal ids it was based on.
Both are flagged synthetic so they can be purged and are excluded from "real" counts and prospect ranking weight.
"""
import hashlib

import yaml

from .. import config, db, llm, store


def load_priors() -> dict:
    return yaml.safe_load((config.DATA_DIR / "sector_priors.yaml").read_text(encoding="utf-8-sig"))["priors"]


def prior_for(company: dict) -> dict | None:
    return load_priors().get(company.get("industry33") or "")


def add_prior(company: dict) -> int:
    p = prior_for(company)
    if not p:
        return 0
    arch = p["archetypes"]
    text = f'{company["name_ja"]}（{company["industry33"]}）の業種に典型的な計算課題（業種一般の仮説であり企業の発言ではない）: {p["note"]}. archetypes: {", ".join(arch)}'
    with db.db() as con:
        r = store.add_need(con, source="prior", kind="prior", company=company["name_ja"], company_id=company["id"], sector=company["industry33"],
                           title=f'[prior] {company["name_ja"]} / {company["industry33"]}', text=text,
                           source_key=f'prior:{company["id"]}:{company["industry33"]}',
                           tags_extra={a: 0.6 for a in arch}, provenance={"prior": company["industry33"]})
    return int(r is not None)


HYP_SYSTEM = ("You help a supercomputing research centre anticipate industry computing needs. Reply with JSON only: "
              '{"hypotheses":[{"title":"...","text":"...","archetypes":["id",...]}]}. 2-3 items. Be specific and cautious; these are hypotheses.')


def add_llm_hypotheses(company: dict, max_signals: int = 5) -> int:
    if not llm.available("hypotheses"):
        return 0
    with db.db() as con:
        sig = db.rows(con, "SELECT id,title,substr(text,1,400) t FROM needs WHERE company_id=? AND synthetic=0 ORDER BY grade, id DESC LIMIT ?",
                      (company["id"], max_signals))
    if not sig:
        return 0
    ctx = "\n".join(f'- {s["title"]}: {s["t"]}' for s in sig)
    out = llm.chat_json(HYP_SYSTEM, f'Company: {company["name_ja"]} ({company["industry33"]})\nObserved public signals:\n{ctx}\n'
                                    f'Valid archetype ids: {", ".join(sorted(load_arch_ids()))}', task="hypotheses")
    n = 0
    with db.db() as con:
        for i, h in enumerate((out or {}).get("hypotheses") or []):
            ar = {a: 0.6 for a in h.get("archetypes") or [] if a in load_arch_ids()}
            n += store.add_need(con, source="llm_hypothesis", kind="llm_hypothesis", company=company["name_ja"], company_id=company["id"],
                                sector=company["industry33"], title=f'[hypothesis] {h.get("title","")}'[:200], text=h.get("text", ""),
                                source_key=f'llmhyp:{company["id"]}:{hashlib.sha1(h.get("title","").encode()).hexdigest()[:12]}', tags_extra=ar,
                                provenance={"based_on_need_ids": [s["id"] for s in sig], "model": llm.effective_model()}) is not None
    return n


def load_arch_ids() -> set:
    from .. import archetypes
    return set(archetypes.load())
