"""BM25 over a list of (doc_id, owner_tenant, text). k1 = 1.2, b = 0.75; documents scoring 0 are not returned."""

import math
from collections import Counter

from common import terms

K1, B = 1.2, 0.75


class Index:
    def __init__(self, docs):
        self.docs = [(d, owner, terms(text), text) for d, owner, text in docs]
        self.n = len(self.docs)
        self.avgdl = sum(len(t) for _, _, t, _ in self.docs) / self.n if self.n else 0.0
        self.df = Counter()
        for _, _, t, _ in self.docs:
            self.df.update(set(t))

    def idf(self, term):
        df = self.df.get(term, 0)
        return math.log(1 + (self.n - df + 0.5) / (df + 0.5))

    def score(self, query_terms, doc_terms):
        tf = Counter(doc_terms)
        s = 0.0
        for q in set(query_terms):
            if q not in tf:
                continue
            f = tf[q]
            s += self.idf(q) * f * (K1 + 1) / (f + K1 * (1 - B + B * len(doc_terms) / self.avgdl))
        return s

    def search(self, query, k, only_owner=None):
        """Ranks over every document (only_owner=None) or only over one owner's, using this index's statistics.
        Returns [(doc_id, owner, score, text)], highest first, ties by doc id."""
        q = terms(query)
        hits = []
        for d, owner, t, text in self.docs:
            if only_owner is not None and owner != only_owner:
                continue
            s = self.score(q, t)
            if s > 0:
                hits.append((d, owner, s, text))
        hits.sort(key=lambda h: (-h[2], h[0]))
        return hits[:k]
