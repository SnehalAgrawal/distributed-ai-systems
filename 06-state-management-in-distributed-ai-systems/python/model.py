"""The scripted model: fixed rules, no inference (PROTOCOL.md, "The scripted model").

Different output on every call is a rule here (odd and even call numbers), standing in for a
sampled model. Nothing about a real model's behaviour can be read from it.
"""

import re

PHONE_RE = re.compile(r"\b555-\d{4}\b")
EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
QUESTION = "Where will the confirmation go?"


def reply(context, message):
    if "send the confirmation to" in message:
        found = EMAIL_RE.findall(message)
        if found:
            return f"Done: the confirmation will go to {found[-1]}."
    if message == QUESTION:
        found = EMAIL_RE.findall(context)
        if found:
            return f"The confirmation will go to {found[-1]}."
        return "I don't have an address for the confirmation yet."
    return "I've added that to case-1203."


def summarize(turns, n):
    """turns: list of dicts with seq and content, in order."""
    if n % 2:
        text = "Duplicate charge on INV-1203; refund CH-7202 (case-1203)."
    else:
        text = "Refund of CH-7202 requested under case-1203 (INV-1203 charged twice)."
    joined = "\n".join(t["content"] for t in turns)
    phones = PHONE_RE.findall(joined)
    if phones:
        text += f" Phone: {phones[0]}."
    emails = EMAIL_RE.findall(joined)
    if emails:
        text += f" Confirmation to {emails[-1]}."
    return text + f" Covers turns {turns[0]['seq']}-{turns[-1]['seq']}."


def extract_notes(turns, n):
    joined = "\n".join(t["content"] for t in turns)
    phones = PHONE_RE.findall(joined)
    phone = phones[0] if phones else None
    if n % 2:
        notes = [f"Billing contact phone: {phone}" if phone else None, "Plan: Pro, billed annually"]
    else:
        notes = [
            f"Prefers a call at {phone}" if phone else None,
            "Annual Pro customer",
            "Had a duplicate renewal charge on INV-1203",
        ]
    return [note for note in notes if note]
