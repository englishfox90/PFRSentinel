#!/usr/bin/env python3
"""
Batch AI pre-labeller for PFR Sentinel.

Walks the ML data dir, sends each unlabelled lum frame to Claude Haiku, and
writes an `ai_suggestion` block into the calibration JSON.
The labeling tool then pre-fills the form from it so you only review + confirm.

Human labels are never touched. By default already-suggested frames are skipped.

Usage:
    ant auth login                                 # once (or set ANTHROPIC_API_KEY)
    python ml/ai_prelabel.py                       # all unlabelled frames on D:
    python ml/ai_prelabel.py --limit 20            # try 20 first (sanity check)
    python ml/ai_prelabel.py --overwrite           # redo existing AI suggestions
    python ml/ai_prelabel.py --include-labeled     # also suggest for human-labelled frames
"""
import sys
import json
import time
import argparse
from datetime import datetime
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor, as_completed

sys.path.insert(0, str(Path(__file__).parent.parent))

from ml.labeling_io import find_sample_sets
from ml.ai_labeler import (AI_COST_PER_FRAME, CREDENTIALS_HINT, ai_backend_label,
                           build_context_from_cal, is_credentials_error, label_lum_frame)
from ml.ai_label_cost import CostTally
from ml.ai_worker import store_ai_suggestion


def _should_process(cal: dict, include_labeled: bool, overwrite: bool) -> bool:
    if not include_labeled and cal.get("labels", {}).get("labeled_at"):
        return False
    if not overwrite and cal.get("ai_suggestion"):
        return False
    return True


def main():
    parser = argparse.ArgumentParser(description="Batch AI pre-labeller for lum frames")
    parser.add_argument("data_dir", nargs="?", default=r"D:\Pier Camera ML Data",
                        help="Directory containing calibration files")
    parser.add_argument("--model", default=None, help="Claude model ID (default claude-haiku-5-5, or PFR_AI_LABEL_MODEL)")
    parser.add_argument("--limit", type=int, default=0, help="Stop after N frames (0 = all)")
    parser.add_argument("--overwrite", action="store_true", help="Redo existing AI suggestions")
    parser.add_argument("--include-labeled", action="store_true",
                        help="Also suggest for human-labelled frames")
    parser.add_argument("--hints", action="store_true",
                        help="Send night/moon context to the model. OFF by default so the "
                             "prediction is purely image-derived and can be validated cleanly "
                             "against the config's existing labels.")
    parser.add_argument("--workers", type=int, default=6,
                        help="Number of concurrent classifiers (default 6)")
    parser.add_argument("--max-cost", type=float, default=0.0,
                        help="Stop once the run's cost passes this many dollars (0 = no cap). "
                             "On the CLI backend this is the list-price value of the "
                             "subscription usage spent.")
    args = parser.parse_args()

    data_dir = Path(args.data_dir)
    if not data_dir.exists():
        print(f"ERROR: directory not found: {data_dir}")
        sys.exit(1)

    samples = [s for s in find_sample_sets(data_dir) if "lum" in s]
    print(f"Found {len(samples)} samples with lum frames in {data_dir}")

    # Decide the work-list up front (cheap local JSON reads) so the pool only
    # spends paid API calls on frames that actually need a suggestion.
    jobs, skipped = [], 0
    for sample in samples:
        with open(sample["calibration"], "r") as f:
            cal = json.load(f)
        if not _should_process(cal, args.include_labeled, args.overwrite):
            skipped += 1
            continue
        jobs.append((sample, cal))
        if args.limit and len(jobs) >= args.limit:
            break

    total = len(jobs)
    print(f"To label: {total}  (skipped {skipped})  with {args.workers} workers")
    print(f"Model: {ai_backend_label()}  |  estimate ~${total * AI_COST_PER_FRAME:.3f}"
          + (f"  |  cap ${args.max_cost:.2f}" if args.max_cost else "") + "\n")
    if not total:
        return
    tally = CostTally()

    use_hints = args.hints

    def process_one(job):
        sample, cal = job
        context = build_context_from_cal(cal) if use_hints else None
        result = label_lum_frame(sample["lum"], context, model=args.model)
        result["suggested_at"] = datetime.now().isoformat()
        result["hints_used"] = bool(use_hints)
        store_ai_suggestion(sample["calibration"], result)
        return result

    done = failed = 0
    stopped = ""
    started = time.monotonic()
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futures = {pool.submit(process_one, job): job for job in jobs}
        for i, fut in enumerate(as_completed(futures), 1):
            sample = futures[fut][0]
            try:
                result = fut.result()
                done += 1
                usage = result.get("usage") or {}
                tally.add(usage)
                roof = "OPEN" if result["roof_open"] else "CLOSED"
                sky = result["sky_condition"] or "-"
                cost = usage.get("cost_usd")
                print(f"  [{i}/{total}] OK  {sample['timestamp']}: roof={roof} "
                      f"({result['roof_confidence']:.0%}) sky={sky}  "
                      f"{usage.get('output_tokens', 0)} out tok"
                      + (f" ${cost:.5f}" if cost is not None else "")
                      + f"  | run ${tally.cost_usd:.4f}")
            except Exception as e:
                failed += 1
                print(f"  [{i}/{total}] ERR {sample['timestamp']}: {e}")
                if is_credentials_error(e):
                    stopped = f"not signed in. {CREDENTIALS_HINT}"
            if not stopped and args.max_cost and tally.cost_usd >= args.max_cost:
                stopped = f"cost cap ${args.max_cost:.2f} reached"
            if stopped:
                # Queued frames are dropped; the few already in flight still finish.
                pool.shutdown(wait=False, cancel_futures=True)
                break

    elapsed = time.monotonic() - started
    rate = done / elapsed * 60 if elapsed else 0
    if stopped:
        print(f"\nStopped early: {stopped}")
    print(f"\nDone. labelled={done}  failed={failed}  "
          f"in {elapsed:.0f}s ({rate:.0f}/min)")
    print(f"Usage: {tally.summary()}")
    if tally.calls and done < total:
        print(f"Projected for the remaining {total - done}: ~${(total - done) * tally.per_call():.2f}")


if __name__ == "__main__":
    main()
