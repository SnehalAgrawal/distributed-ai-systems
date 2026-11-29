"""The scripted model: fixed rules, no inference.

Its wording depends on the model snapshot and the prompt version, so a reply shows which ones produced it:
- snapshot example-model-2026-10-01 opens with "Sure. ", example-model-2026-11-15 with "Here's what to do: ";
- prompt support-v8 appends " (Source: <article or tool>)"; support-v7 appends nothing.
The body comes from the help-center article or the tool result it was given.
"""

OPENERS = {"example-model-2026-10-01": "Sure. ", "example-model-2026-11-15": "Here's what to do: "}


def body_for_tool(tool, result):
    if tool == "get_refund_status":
        status = result["status"]
        if status == "none":
            return "You have no refund requests."
        if status == "pending":
            return f"Your refund for {result['invoice']} was requested on {result['date']} and is pending."
        return f"Your refund for {result['invoice']} was approved on {result['date']}."
    if tool == "get_invoices":
        if result.get("error"):
            return "I couldn't check your invoices right now. Please try again in a minute."
        if not result["invoices"]:
            return "It appears that no invoices were found."
        return (
            "Your invoices: " + ", ".join(f"{i['id']} (${i['amount']}, {i['month']})" for i in result["invoices"]) + "."
        )
    raise ValueError(tool)


def reply(*, snapshot, prompt_version, article_id=None, article_text=None, tool=None, tool_result=None):
    body = article_text if article_id else body_for_tool(tool, tool_result)
    text = OPENERS[snapshot] + body
    if prompt_version == "support-v8":
        text += f" (Source: {article_id or tool})"
    return text
