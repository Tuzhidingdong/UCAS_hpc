#!/usr/bin/env python3
"""Conservative resource advice from matching successful production runs.

Smoke/benchmark runs are excluded. Slurm MaxRSS is per task; multi-task memory
advice requires a verified whole-job peak stored in the local run record.
"""
from __future__ import annotations
import argparse, json, math, re, sys
from pathlib import Path

def duration_seconds(value):
    if not value: return None
    value = str(value).strip(); days = 0
    if "-" in value:
        d, value = value.split("-", 1)
        if not d.isdigit(): return None
        days = int(d)
    p = value.split(":")
    if len(p) != 3 or not all(x.isdigit() for x in p): return None
    h, m, s = map(int, p)
    return days * 86400 + h * 3600 + m * 60 + s

def memory_gib(value):
    if not value: return None
    m = re.fullmatch(r"\s*([0-9]+(?:\.[0-9]+)?)\s*([KMGTP]?)\s*", str(value), re.I)
    if not m: return None
    unit = m.group(2).upper() or "B"
    scale = {"B":1,"K":1024,"M":1024**2,"G":1024**3,"T":1024**4,"P":1024**5}[unit]
    return float(m.group(1)) * scale / 1024**3

def matching_records(root, software, module, workload):
    folder = root / ".agents" / "skills" / "hpc-remote-workflow" / ".hpc" / "job-records"
    out = []
    if not folder.is_dir(): return out
    for path in folder.glob("*.json"):
        try: r = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError): continue
        s, app = r.get("slurm", {}), r.get("application", {})
        if r.get("schema_version") != 1 or r.get("purpose") != "production": continue
        if r.get("status") != "PASS" or app.get("normal_termination") is not True: continue
        if r.get("software","").lower() != software.lower(): continue
        if r.get("module","").lower() != module.lower(): continue
        if r.get("workload_class") != workload: continue
        if s.get("state") != "COMPLETED" or s.get("exit_code") not in {"0:0","0"}: continue
        out.append(r)
    # Filesystem iteration order is not stable. Keep chronological ordering
    # when timestamps exist and use the numeric Job ID as a deterministic
    # tie-breaker (and fallback for legacy records without timestamps).
    def record_order(record):
        job_id = str(record.get("job_id", ""))
        match = re.match(r"^(\\d+)(?:_(\\d+))?$", job_id)
        natural_id = (int(match.group(1)), int(match.group(2) or 0)) if match else (2**63 - 1, 2**63 - 1)
        return (str(record.get("created_at_utc") or ""), natural_id, job_id)
    return sorted(out, key=record_order)

def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--project-root", required=True)
    p.add_argument("--software", required=True)
    p.add_argument("--module", required=True)
    p.add_argument("--workload-class", required=True)
    p.add_argument("--memory-margin", type=float, default=1.30)
    p.add_argument("--time-margin", type=float, default=1.50)
    a = p.parse_args()
    if a.memory_margin < 1 or a.time_margin < 1: p.error("margins must be >= 1.0")
    root = Path(a.project_root).expanduser().resolve(strict=True)
    rows = matching_records(root, a.software, a.module, a.workload_class)
    print(f"software={a.software}\nmodule={a.module}\nworkload_class={a.workload_class}")
    print(f"matching_successful_production_runs={len(rows)}")
    if not rows:
        print("recommendation=INSUFFICIENT_EVIDENCE")
        print("No numeric resources invented; smoke-test runs are excluded.")
        return 0
    latest = rows[-1]; s = latest["slurm"]
    result = {
        "reference_job_id": latest.get("job_id"),
        "sample_count": len(rows),
        "confidence": "LOW" if len(rows) == 1 else "MEDIUM",
        "nodes_reference": s.get("nodes", 1),
        "ntasks_reference": s.get("ntasks", 1),
        "cpus_per_task_reference": s.get("cpus_per_task", 1),
        "partition_reference": s.get("partition"),
        "gres_reference": s.get("gres"),
        "memory": "NO_AUTOMATIC_ESTIMATE",
        "time_limit": "NO_AUTOMATIC_ESTIMATE",
        "note": "Advisory only; no script is modified and no job is submitted."
    }
    times = [duration_seconds(r.get("slurm",{}).get("elapsed")) for r in rows]
    times = [x for x in times if x and x > 0]
    if times:
        mins = max(1, math.ceil(max(times) * a.time_margin / 60))
        result["time_limit"] = f"{mins} minutes (max elapsed x {a.time_margin:g})"
    aggregate = [
        float(r["slurm"]["memory_peak_job_gib"])
        for r in rows
        if r.get("slurm",{}).get("memory_peak_job_gib") is not None
        and r.get("slurm",{}).get("memory_peak_source") in {"sacct:TRESUsageInMax", "site-monitoring"}
    ]
    if len(aggregate) == len(rows):
        peak = max(aggregate)
        result["memory"] = f"{max(1,math.ceil(peak*a.memory_margin))}G (whole-job peak {peak:.2f} GiB x {a.memory_margin:g})"
    elif all(int(r.get("slurm",{}).get("nodes") or 1) == 1
             and int(r.get("slurm",{}).get("ntasks") or 1) == 1 for r in rows):
        peaks = [memory_gib(r.get("slurm",{}).get("max_rss")) for r in rows]
        if len(peaks) == len(rows) and all(x is not None and x > 0 for x in peaks):
            peak = max(peaks)
            result["memory"] = f"{max(1,math.ceil(peak*a.memory_margin))}G (single-task MaxRSS {peak:.2f} GiB x {a.memory_margin:g})"
    if result["memory"] == "NO_AUTOMATIC_ESTIMATE":
        result["memory_note"] = (
            "No verified whole-job memory peak. For MPI/multi-task jobs, MaxRSS is one task's peak, "
            "not the total memory; retain/review the prior request and collect aggregate TRES/site metrics."
        )
    if len(rows) == 1:
        result["confidence_note"] = "One matching production run: preliminary reference only."
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0

if __name__ == "__main__":
    try: raise SystemExit(main())
    except (OSError, ValueError) as e:
        print(f"ERROR: {e}", file=sys.stderr); raise SystemExit(1)
