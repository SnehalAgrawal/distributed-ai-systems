"""A small client for trying the system by hand (start it first: python services.py up).

    python client.py ask "How long does a refund for a duplicate charge take?" [--key K] [--timeout S] [--id ID]
    python client.py refund CASE-311 [--policy safe|lookup_only|naive|key_per_attempt|redecide]
    python client.py reconcile CASE-311
    python client.py case CASE-311                  the app's view of the case
    python client.py refunds                        what payments holds (the authoritative view)
    python client.py request <request id>           a request's stored state
    python client.py fault <service> <op> <mode> [--seconds S] [--status N] [--times N]
    python client.py faults <service> [--clear]
    python client.py setting <service> <name> <json value>     e.g. setting payments enforce_refundable false

Every command prints the HTTP status, the error category if the call failed, and the JSON reply.
"""

import argparse
import json
import sys

from shared.calls import call
from shared.config import base_urls, load_config


def show(result):
    head = f"HTTP {result.status}" if result.status else f"no reply: {result.category}"
    if result.category and result.status:
        head += f" ({result.category})"
    extra = {k: v for k, v in result.headers.items() if k in ("x-request-id", "idempotent-replayed", "retry-after")}
    print(head, f"in {result.duration_s * 1000:.0f} ms", json.dumps(extra) if extra else "")
    if result.body is not None:
        print(json.dumps(result.body, indent=2, ensure_ascii=False))
    return 0 if result.ok else 1


def main(argv):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--profile", default="live")
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("ask")
    a.add_argument("question")
    a.add_argument("--key")
    a.add_argument("--id")
    a.add_argument("--timeout", type=float, default=10.0)
    r = sub.add_parser("refund")
    r.add_argument("case_id")
    r.add_argument("--policy", default="safe")
    sub.add_parser("reconcile").add_argument("case_id")
    sub.add_parser("case").add_argument("case_id")
    sub.add_parser("refunds")
    sub.add_parser("request").add_argument("request_id")
    f = sub.add_parser("fault")
    f.add_argument("service")
    f.add_argument("op")
    f.add_argument("mode")
    f.add_argument("--seconds", type=float)
    f.add_argument("--status", type=int)
    f.add_argument("--times", type=int)
    fs = sub.add_parser("faults")
    fs.add_argument("service")
    fs.add_argument("--clear", action="store_true")
    s = sub.add_parser("setting")
    s.add_argument("service")
    s.add_argument("name")
    s.add_argument("value", help='a JSON value: true, false, 3, ["PAY-5006", "PAY-5007"]')
    args = ap.parse_args(argv)
    urls = base_urls(load_config(), args.profile)

    if args.cmd == "ask":
        headers = {"Idempotency-Key": args.key} if args.key else None
        return show(
            call(
                urls["app"],
                "POST",
                "/ask",
                {"question": args.question},
                timeout=args.timeout,
                request_id=args.id,
                headers=headers,
            )
        )
    if args.cmd == "refund":
        return show(call(urls["app"], "POST", f"/cases/{args.case_id}/refund", {"policy": args.policy}, timeout=10))
    if args.cmd == "reconcile":
        return show(call(urls["app"], "POST", f"/cases/{args.case_id}/reconcile", timeout=10))
    if args.cmd == "case":
        return show(call(urls["app"], "GET", f"/cases/{args.case_id}", timeout=10))
    if args.cmd == "refunds":
        return show(call(urls["payments"], "GET", "/refunds", timeout=10))
    if args.cmd == "request":
        return show(call(urls["app"], "GET", f"/requests/{args.request_id}", timeout=10))
    if args.cmd == "fault":
        rule = {"op": args.op, "mode": args.mode, "seconds": args.seconds, "times": args.times}
        if args.status:
            rule["status"] = args.status
        return show(call(urls[args.service], "POST", "/admin/faults", rule, timeout=10))
    if args.cmd == "faults":
        return show(call(urls[args.service], "DELETE" if args.clear else "GET", "/admin/faults", timeout=10))
    if args.cmd == "setting":
        return show(
            call(urls[args.service], "POST", "/admin/settings", {args.name: json.loads(args.value)}, timeout=10)
        )
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
