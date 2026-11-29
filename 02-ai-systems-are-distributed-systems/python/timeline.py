"""Follow one request across every service's log.

    python timeline.py ../runs/live/logs <request id>     every line carrying that id, from all four logs, in time order
    python timeline.py ../runs/live/logs --list           the request ids in the logs, with their first event

The merge works because all four processes share one machine and one clock. Across machines, clock skew would
make the order of lines from different services unreliable, and a real system would use trace and span ids
propagated with the request instead (see Article #34).
"""

import sys

from shared.log import read_logs

SKIP = {"t", "ts", "service", "event", "request_id"}


def fmt(record, t0):
    rest = " ".join(f"{k}={v}" for k, v in record.items() if k not in SKIP)
    return f"+{(record['t'] - t0) * 1000:9.1f} ms  {record['service']:9}  {record['event']:18} {rest}"


def main(argv):
    if len(argv) != 2:
        sys.exit(__doc__)
    records = read_logs(argv[0])
    if argv[1] == "--list":
        seen = {}
        for r in records:
            if r.get("request_id") not in (None, "-") and r["request_id"] not in seen:
                seen[r["request_id"]] = r
        for rid, r in seen.items():
            print(f"{rid:24} {r['ts']}  {r['service']:9} {r['event']}")
        return
    lines = [r for r in records if r.get("request_id") == argv[1]]
    if not lines:
        sys.exit(f"no log line carries request id {argv[1]!r} in {argv[0]}")
    for r in lines:
        print(fmt(r, lines[0]["t"]))
    services = sorted({r["service"] for r in lines})
    print(f"\n{len(lines)} lines from {len(services)} services: {', '.join(services)}")


if __name__ == "__main__":
    main(sys.argv[1:])
