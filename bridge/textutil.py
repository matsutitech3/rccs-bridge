"""Bilingual (English/Japanese) tokenisation and a small BM25 index. No external models needed."""
import math
import re
import unicodedata
from collections import Counter

_WORD = re.compile(r"[a-z0-9][a-z0-9\-\+\.]*[a-z0-9]|[a-z0-9]")
_CJK = re.compile(r"[぀-ヿ㐀-䶿一-鿿ｦ-ﾟ]+")
STOP = set("""a an the of and or for to in on with by from at as is are be this that these those it its we our their
using use used based via into over under between among can may will such not no than then also more most""".split())


def normalize(s: str) -> str:
    return unicodedata.normalize("NFKC", s or "").lower()


def tokens(text: str) -> list[str]:
    t = normalize(text)
    out = [w for w in _WORD.findall(t) if w not in STOP and len(w) > 1]
    for run in _CJK.findall(t):
        if len(run) == 1:
            out.append(run)
        else:
            out.extend(run[i:i + 2] for i in range(len(run) - 1))
    return out


class BM25:
    def __init__(self, docs: list[str], k1: float = 1.4, b: float = 0.75):
        self.k1, self.b = k1, b
        self.tf = [Counter(tokens(d)) for d in docs]
        self.len = [sum(c.values()) for c in self.tf]
        self.avg = (sum(self.len) / len(self.len)) if self.len else 1.0
        df: Counter = Counter()
        for c in self.tf:
            df.update(c.keys())
        n = len(docs)
        self.idf = {t: math.log(1 + (n - f + 0.5) / (f + 0.5)) for t, f in df.items()}

    def scores(self, query: str) -> list[float]:
        q = Counter(tokens(query))
        res = []
        for i, c in enumerate(self.tf):
            s = 0.0
            dl = self.len[i] or 1
            for t, qn in q.items():
                f = c.get(t)
                if not f:
                    continue
                s += self.idf.get(t, 0.0) * (f * (self.k1 + 1)) / (f + self.k1 * (1 - self.b + self.b * dl / self.avg))
            res.append(s)
        return res

    def normalized(self, query: str) -> list[float]:
        s = self.scores(query)
        m = max(s) if s else 0.0
        return [x / m if m > 0 else 0.0 for x in s]
