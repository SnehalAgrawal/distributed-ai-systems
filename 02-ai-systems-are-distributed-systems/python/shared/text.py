"""The one text rule retrieval and the scripted model share: how a question becomes search terms."""

import re

STOP = frozenset(
    """a an and are as at be by can do does for from how i if in is it my of on or our the this to was we
what when where which who will with you your much there any long""".split()
)


def terms(text):
    """Lowercase word terms without stop words; a trailing "s" is dropped from words longer than three letters."""
    out = []
    for word in re.findall(r"[a-z0-9$%]+", text.lower()):
        if word in STOP:
            continue
        if len(word) > 3 and word.endswith("s"):
            word = word[:-1]
        out.append(word)
    return out


def sentences(text):
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+", text) if s.strip()]
