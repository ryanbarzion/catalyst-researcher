"""End-to-end check against a running API: generate -> beneficiaries -> watch -> research.

Usage: py -3.14 scripts/live_check.py [--base https://catalyst-researcher.onrender.com] [--focus "..."]
Prints a compact summary of each stage. Uses the real model on the target server (costs tokens).
"""

from __future__ import annotations

import argparse
import io
import json
import sys
import time

import httpx

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")


def wait_job(base: str, job_id: str, timeout_s: int = 900) -> dict:
    t0 = time.time()
    last = ""
    while True:
        job = httpx.get(f"{base}/jobs/{job_id}", timeout=60).json()
        line = " | ".join(f"{s['key']}:{s['status']}({s.get('seconds')}s)" + (f" {s['detail']}" if s.get("detail") else "") for s in job["steps"])
        if line != last:
            print(f"  [{int(time.time() - t0):3d}s] {line}")
            last = line
        if job["status"] in ("done", "error"):
            return job
        if time.time() - t0 > timeout_s:
            raise SystemExit("timed out waiting for job")
        time.sleep(4)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default="https://catalyst-researcher.onrender.com")
    parser.add_argument("--focus", default=None)
    parser.add_argument("--skip-generate", action="store_true", help="use the latest stored run")
    args = parser.parse_args()
    base = args.base.rstrip("/")

    health = httpx.get(f"{base}/health", timeout=60).json()
    print("health:", {k: health.get(k) for k in ("version", "model", "llm_mock", "status")}, "| db:", health.get("db"))

    if args.skip_generate:
        run = httpx.get(f"{base}/catalysts/latest", timeout=60).json()
    else:
        print("\n== generate")
        acc = httpx.post(f"{base}/catalysts/generate", json={"focus": args.focus}, timeout=60).json()
        job = wait_job(base, acc["job_id"])
        if job["status"] != "done":
            print("generate failed:", job.get("error"))
            return 1
        run = job["result"]
    print("model:", run["model"], "| context:", {k: run["context"][k] for k in ("headline_count", "source_count", "feeds_ok", "feeds_total", "headlines_in_prompt")})
    print("dropped:", run["dropped"])
    for p in run["predictions"]:
        pr = p["probability"]
        print(f"\n--- {p['title']}\n  claim: {p['claim']}\n  resolves {p['resolution_deadline']} via {p['resolution']['source']} | {pr['estimate_pct']}% [{pr['range_low_pct']}-{pr['range_high_pct']}] base {pr['base_rate_pct']} ({pr['reference_class'][:80]})")
        for a in pr["adjustments"]:
            print(f"    {a['points']:+d} {a['factor']}")
        print("  evidence+:", [(e["point"][:60], e["headline_ids"]) for e in p["evidence"]["supporting"]])
        print("  evidence-:", [(e["point"][:60], e["headline_ids"]) for e in p["evidence"]["contrary"]])
        print("  signals+:", [(s["signal"][:50], s["by_when"], s["prob_if_observed_pct"]) for s in p["signals"]["confirmation"]])
        print("  signals-:", [(s["signal"][:50], s["by_when"], s["prob_if_observed_pct"]) for s in p["signals"]["invalidation"]])
        print("  sources:", [(s["id"], s["source"]) for s in p["sources"]], "| in_headlines:", p["already_in_headlines"], "| notes:", p["validation_notes"])

    if not run["predictions"]:
        return 1
    target = run["predictions"][0]
    print(f"\n== beneficiaries for: {target['title']}")
    acc = httpx.post(f"{base}/catalysts/runs/{run['id']}/predictions/{target['id']}/beneficiaries", timeout=60).json()
    job = wait_job(base, acc["job_id"])
    if job["status"] != "done":
        print("beneficiaries failed:", job.get("error"))
        return 1
    bene = job["result"]["beneficiaries"]
    for c in bene["companies"]:
        q = c.get("quote") or {}
        print(f"  {c['ticker']:6} {c['company_name'][:30]:30} {c['direction']:8} {c['linkage']}/{c['exposure_type']:13} {c['time_to_impact']:5} px={q.get('price')} mcap={q.get('market_cap')} | {c['segment'][:30]} :: {c['mechanism'][:90]}")
    print("  rejected:", [(r["ticker"], r["reason"]) for r in bene["rejected"]], "| note:", bene["note"])

    if not bene["companies"]:
        return 1
    company = bene["companies"][0]
    print(f"\n== watch + research: {company['ticker']}")
    item = httpx.post(
        f"{base}/watchlist",
        json={
            "ticker": company["ticker"], "company_name": company["company_name"], "catalyst_title": target["title"],
            "probability_pct": target["probability"]["estimate_pct"], "resolution_deadline": target["resolution_deadline"],
            "price_at_add": (company.get("quote") or {}).get("price"),
            "snapshot": {"prediction": {k: v for k, v in target.items() if k != "beneficiaries"}, "company": company},
        },
        timeout=60,
    ).json()
    print("  watchlist id:", item["id"], "status:", item["status"])
    acc = httpx.post(f"{base}/research/{item['id']}", timeout=60).json()
    job = wait_job(base, acc["job_id"])
    if job["status"] != "done":
        print("research failed:", job.get("error"))
        return 1
    r = job["result"]
    s = r["snapshot"]
    print("  snapshot:", {k: s.get(k) for k in ("price", "change_pct", "market_cap", "sector", "ret_1m", "ret_3m", "rel_1m_vs_spy", "rel_3m_vs_spy", "first_seen_date", "rel_since_first_seen_vs_spy", "volume_ratio_10d_vs_6m")})
    print("  summary:", r["summary"])
    print("  link:", r["catalyst_link"])
    print("  steps:", [(x["step"][:50], x["status"], x["evidence_ids"]) for x in r["what_must_happen"]])
    print("  probability:", r["catalyst_probability"], "| capture:", r["company_capture"], "| joint:", r["joint_probability_pct"])
    print("  priced_in:", r["priced_in"]["verdict"], "(prior", r["priced_in_prior"] + ")", r["priced_in"]["rationale"])
    print("  key_dates:", [(d["date"], d["event"][:40]) for d in r["key_dates"]])
    print("  signals+:", [(x["signal"][:50], x["by_when"], x["prob_if_observed_pct"]) for x in r["signals"]["confirmation"]])
    print("  signals-:", [(x["signal"][:50], x["by_when"], x["prob_if_observed_pct"]) for x in r["signals"]["invalidation"]])
    print("  risks:", [(x["severity"], x["risk"][:50]) for x in r["risks"]])
    print("  news volume:", r["news_volume"]["total"], "share", r["news_volume"]["share_mentioning_catalyst"], "| sources:", len(r["sources"]), "| notes:", r["notes"])
    json.dump({"run": run, "beneficiaries": bene, "research": r}, open("live_check_last.json", "w", encoding="utf-8"), indent=1)
    return 0


if __name__ == "__main__":
    sys.exit(main())
