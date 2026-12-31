#!/usr/bin/env python3
"""Two prompts at once that the paged global KV pool cannot hold together (start the server with a small pool, e.g.
TF_INKLING2_GLOBAL_POOL_TOKENS=16384 CONTEXT=16384 PARALLEL=2), a long one beside a short one that fit, and a
lone request without max_tokens (the server fills the window: its promise reaches the context's end).

Before patch 0089 the second long prompt ran the pool dry on every rank and the server stopped. With it, the second
waits in the queue (requests_requeued_total in /metrics) and both answer; the pair that fits runs side by side.
Usage: pool_room_check.py [--url http://127.0.0.1:8888] [--tokens 9500]
"""
import argparse
import json
import threading
import time
import urllib.request


def post(url, path, body, timeout=600):
    req = urllib.request.Request(url + path, json.dumps(body).encode(), {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


def metric(url, name):
    with urllib.request.urlopen(url + "/metrics", timeout=10) as r:
        for line in r.read().decode().splitlines():
            if line.split(" ")[0].split("{")[0].endswith(name):
                return float(line.rsplit(" ", 1)[1])
    return None


def prompt(url, tag, tokens):
    """About `tokens` tokens of numbered lines (measured with /tokenize), distinct per tag so no prefix is shared."""
    lines, n = [], 0
    while True:
        lines.append("%s line %d: the river keeps its own count of the stones it has carried to the sea." % (tag, n))
        n += 1
        if n % 50 == 0:
            text = "\n".join(lines)
            got = len(post(url, "/tokenize", {"messages": [{"role": "user", "content": text}]})["tokens"])
            if got >= tokens:
                return text + "\n\nHow many lines are there above? Answer with one number."


def ask(url, text, out, key, max_tokens=None):
    t0 = time.time()
    body = {"model": "x", "temperature": 0, "messages": [{"role": "user", "content": text}]}
    if max_tokens:
        body["max_tokens"] = max_tokens
    try:
        r = post(url, "/v1/chat/completions", body)
        out[key] = ("ok", time.time() - t0, r["usage"]["prompt_tokens"], r["choices"][0]["finish_reason"])
    except Exception as e:  # an HTTP error or the server gone
        out[key] = ("error", time.time() - t0, str(e)[:200], None)


def pair(url, a, b, label):
    out = {}
    before = metric(url, "requests_requeued_total")
    ts = [threading.Thread(target=ask, args=(url, a, out, "first", 200)),
          threading.Thread(target=ask, args=(url, b, out, "second", 200))]
    ts[0].start()
    time.sleep(0.05)
    ts[1].start()
    for t in ts:
        t.join()
    after = metric(url, "requests_requeued_total")
    print("%s: first %s, second %s, requeued %s -> %s" % (label, out["first"], out["second"], before, after))
    return out, (after or 0) - (before or 0)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--url", default="http://127.0.0.1:8888")
    ap.add_argument("--tokens", type=int, default=9500)
    args = ap.parse_args()
    long_a, long_b = prompt(args.url, "alpha", args.tokens), prompt(args.url, "beta", args.tokens)
    short = prompt(args.url, "gamma", 1500)
    out, requeued = pair(args.url, long_a, long_b, "two long prompts")
    ok = all(v[0] == "ok" for v in out.values()) and requeued >= 1
    out, requeued = pair(args.url, prompt(args.url, "delta", args.tokens), short, "a long and a short one")
    ok &= all(v[0] == "ok" for v in out.values()) and requeued == 0
    # no max_tokens: the server fills the window, so the promise reaches the context's end; alone, it must still run
    out = {}
    ask(args.url, "Say hi in one word.", out, "lone")
    print("a lone request without max_tokens: %s" % (out["lone"],))
    ok &= out["lone"][0] == "ok"
    print("OK" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
