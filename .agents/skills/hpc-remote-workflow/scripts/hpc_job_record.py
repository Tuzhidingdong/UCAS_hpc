#!/usr/bin/env python3
"""Maintain explicit local Slurm run records; hashes only named files."""
from __future__ import annotations
import argparse, hashlib, json, os, re, shlex, subprocess, sys, tempfile
from datetime import datetime, timezone
from pathlib import Path

JOB_RE = re.compile(r"^[0-9]+(?:_[0-9]+)?$")
STATES = {"PENDING","RUNNING","COMPLETED","FAILED","TIMEOUT","OUT_OF_MEMORY",
          "CANCELLED","NODE_FAIL","PREEMPTED","BOOT_FAIL","DEADLINE","SUSPENDED","UNKNOWN"}

def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")

def file_info(raw, root):
    p = Path(raw).expanduser()
    if not p.is_absolute():
        p = root / p
    p = p.resolve(strict=True)
    if not p.is_file():
        raise ValueError(f"Not a regular file: {raw}")
    try:
        rel = str(p.relative_to(root.resolve()))
    except ValueError:
        rel = None
    h = hashlib.sha256()
    with p.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(chunk)
    return {"path": str(p), "project_relative_path": rel,
            "size_bytes": p.stat().st_size, "sha256": h.hexdigest()}

def target_path(root, job_id):
    if not JOB_RE.fullmatch(job_id):
        raise ValueError(f"Invalid Slurm job ID: {job_id}")
    return root / ".agents" / "skills" / "hpc-remote-workflow" / ".hpc" / "job-records" / (job_id.replace("_", "-") + ".json")

def save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
            f.write("\n"); f.flush(); os.fsync(f.fileno())
        os.replace(tmp, path)
    except Exception:
        try: os.unlink(tmp)
        except OSError: pass
        raise

def load(path):
    data = json.loads(path.read_text(encoding="utf-8"))
    if data.get("schema_version") != 1:
        raise ValueError(f"Unsupported job record schema: {path}")
    return data

def refresh_status(r):
    s = r["slurm"]
    state = str(s.get("state", "UNKNOWN")).split()[0].split("+")[0].upper()
    code = str(s.get("exit_code") or "")
    app_ok = r["application"].get("normal_termination")
    if state == "COMPLETED" and code in {"0:0","0"} and app_ok is True:
        r["status"] = "PASS"
    elif state in {"FAILED","TIMEOUT","OUT_OF_MEMORY","CANCELLED","NODE_FAIL","PREEMPTED","BOOT_FAIL","DEADLINE"}:
        r["status"] = "FAIL"
    elif state == "COMPLETED" and code in {"0:0","0"}:
        r["status"] = "AWAITING_APPLICATION_CHECK"
    elif state in {"PENDING","RUNNING","SUSPENDED"}:
        r["status"] = state
    else:
        r["status"] = "UNKNOWN"

def create(a):
    root = Path(a.project_root).expanduser().resolve(strict=True)
    if min(a.nodes, a.ntasks, a.cpus_per_task) < 1:
        raise ValueError("nodes, ntasks, and cpus-per-task must be positive integers")
    if not a.mem.strip() or not a.time.strip():
        raise ValueError("memory and time requests must be non-empty")
    primary = file_info(a.primary_input, root)
    script = file_info(a.script, root)
    inputs, seen = [primary], {primary["path"]}
    for raw in a.input:
        item = file_info(raw, root)
        if item["path"] not in seen:
            inputs.append(item); seen.add(item["path"])
    path = target_path(root, a.job_id)
    if path.exists():
        raise FileExistsError(f"Refusing to overwrite existing record: {path}")
    record = {
        "schema_version": 1, "job_id": a.job_id, "created_at_utc": now(),
        "updated_at_utc": now(), "status": "SUBMITTED", "purpose": a.purpose,
        "software": a.software, "module": a.module,
        "workload_class": a.workload_class or None, "project_root": str(root),
        "primary_input": primary, "inputs": inputs, "job_script": script,
        "remote": {"connection_alias": a.connection_alias, "directory": a.remote_dir},
        "slurm": {
            "account": a.account, "partition": a.partition, "qos": a.qos or None,
            "nodes": a.nodes, "ntasks": a.ntasks, "cpus_per_task": a.cpus_per_task,
            "memory_requested": a.mem, "time_limit": a.time, "gres": a.gres or None,
            "state": "SUBMITTED", "node_list": None, "elapsed": None,
            "max_rss": None, "max_rss_scope": None, "memory_peak_job_gib": None,
            "memory_peak_source": None, "exit_code": None},
        "application": {"normal_termination": None, "success_marker": a.success_marker or None,
                        "observed_marker": None, "stdout": None, "stderr": None, "diagnosis": None},
        "results": [], "notes": []}
    save(path, record)
    print(path)
    return 0

def update(a):
    root = Path(a.project_root).expanduser().resolve(strict=True)
    path = target_path(root, a.job_id)
    r = load(path); s = r["slurm"]; app = r["application"]
    if a.state:
        state = a.state.upper().split()[0].split("+")[0]
        if state not in STATES and state != "SUBMITTED":
            raise ValueError(f"Unsupported Slurm state: {a.state}")
        s["state"] = state
    for arg, key in (("node","node_list"),("elapsed","elapsed"),("max_rss","max_rss"),
                     ("max_rss_scope","max_rss_scope"),("exit_code","exit_code")):
        value = getattr(a, arg)
        if value is not None: s[key] = value
    if a.memory_peak_job_gib is not None:
        if a.memory_peak_job_gib <= 0: raise ValueError("--memory-peak-job-gib must be positive")
        if not a.memory_peak_source:
            raise ValueError("provide --memory-peak-source sacct:TRESUsageInMax or site-monitoring")
        s["memory_peak_job_gib"] = a.memory_peak_job_gib
        s["memory_peak_source"] = a.memory_peak_source
    if a.application_ok is not None:
        app["normal_termination"] = {"yes":True,"no":False,"unknown":None}[a.application_ok]
    for arg, key in (("marker","observed_marker"),("stdout","stdout"),
                     ("stderr","stderr"),("diagnosis","diagnosis")):
        value = getattr(a, arg)
        if value: app[key] = value
    for result in a.result:
        item = file_info(result, root)
        existing_paths = {
            existing.get("path") if isinstance(existing, dict) else str(existing)
            for existing in r["results"]
        }
        if item["path"] not in existing_paths:
            r["results"].append(item)
    r["updated_at_utc"] = now(); refresh_status(r); save(path, r)
    print(f"{path}\nstatus={r['status']}")
    return 0

def parse_parsable_rows(raw, expected_fields):
    rows = []
    for line in raw.splitlines():
        if not line.strip():
            continue
        fields = line.rstrip("\r\n").split("|")
        # sacct -P may leave a final separator; preserve an empty last field
        # (for example an unset NodeList on a pending job).
        if len(fields) == expected_fields + 1 and fields[-1] == "":
            fields.pop()
        if len(fields) < expected_fields:
            continue
        rows.append(fields[:expected_fields])
    return rows

def memory_sort_key(value):
    match = re.fullmatch(r"\s*([0-9]+(?:\.[0-9]+)?)\s*([KMGTP]?)\s*", str(value), re.I)
    if not match:
        return -1.0
    unit = match.group(2).upper() or "B"
    scale = {"B":1,"K":1024,"M":1024**2,"G":1024**3,"T":1024**4,"P":1024**5}[unit]
    return float(match.group(1)) * scale

def ssh_sacct(alias, job_id, allocation_only):
    flag = "-X " if allocation_only else ""
    if allocation_only:
        fields = "JobIDRaw,State,Elapsed,ExitCode,NodeList"
    else:
        fields = "JobIDRaw,State,MaxRSS"
    command = (
        "sacct " + flag + "-n -P -j " + shlex.quote(job_id)
        + " --format=" + fields
    )
    try:
        result = subprocess.run(
            ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15", alias, command],
            capture_output=True, text=True, timeout=35, check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError(f"SSH/sacct query failed: {exc}") from exc
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "no diagnostic").strip()
        raise RuntimeError(f"Remote sacct command failed ({result.returncode}): {detail}")
    return result.stdout, fields.count(",") + 1

def sync_record(a):
    root = Path(a.project_root).expanduser().resolve(strict=True)
    path = target_path(root, a.job_id)
    r = load(path)
    allocation_raw, allocation_fields = ssh_sacct(a.connection_alias, a.job_id, True)
    allocation_rows = parse_parsable_rows(allocation_raw, allocation_fields)
    main = next((row for row in allocation_rows if row[0] == a.job_id), None)
    if main is None:
        raise RuntimeError(
            f"No allocation row for Job ID {a.job_id}; sacct may not have indexed it yet. "
            "Check the Job ID and try again later."
        )
    s = r["slurm"]
    s["state"] = main[1].split()[0].split("+")[0].upper()
    s["elapsed"] = main[2]
    s["exit_code"] = main[3]
    s["node_list"] = main[4] or None

    step_raw, step_fields = ssh_sacct(a.connection_alias, a.job_id, False)
    step_rows = parse_parsable_rows(step_raw, step_fields)
    step_peaks = []
    for row in step_rows:
        row_id, row_state, max_rss = row
        if row_id.startswith(a.job_id + ".") and not row_id.endswith(".extern"):
            if memory_sort_key(max_rss) > 0:
                step_peaks.append(max_rss)
    if step_peaks:
        peak = max(step_peaks, key=memory_sort_key)
        s["max_rss"] = peak
        s["max_rss_scope"] = "per_task"

    r["updated_at_utc"] = now()
    refresh_status(r)
    save(path, r)
    print(f"record={path}")
    print(f"state={s['state']}")
    print(f"elapsed={s.get('elapsed') or '-'}")
    print(f"node={s.get('node_list') or '-'}")
    print(f"max_rss_per_task={s.get('max_rss') or '-'}")
    print(f"exit_code={s.get('exit_code') or '-'}")
    print(f"status={r['status']}")
    print("application marker is unchanged; check the application log and run update --application-ok yes/no.")
    return 0

def list_records(a):
    root = Path(a.project_root).expanduser().resolve(strict=True)
    folder = root / ".agents" / "skills" / "hpc-remote-workflow" / ".hpc" / "job-records"
    if not folder.is_dir():
        print("No job records found."); return 0
    rows = []
    for p in sorted(folder.glob("*.json")):
        try: r = load(p)
        except Exception as e:
            print(f"WARNING: {p.name}: {e}", file=sys.stderr); continue
        if a.software and r.get("software","").lower() != a.software.lower(): continue
        rows.append(r)
    print("JOB_ID\tSOFTWARE\tPURPOSE\tWORKLOAD\tSTATUS\tSTATE\tELAPSED\tMAX_RSS")
    for r in rows:
        s = r["slurm"]
        print("\t".join(str(x or "-") for x in (
            r.get("job_id"),r.get("software"),r.get("purpose"),r.get("workload_class"),
            r.get("status"),s.get("state"),s.get("elapsed"),s.get("max_rss"))))
    return 0

def main():
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("create", help="Create record after sbatch returns a Job ID")
    for name in ("project-root","job-id","software","module","primary-input","script","remote-dir","partition","mem","time"):
        c.add_argument("--"+name, required=True)
    c.add_argument("--input", action="append", default=[])
    c.add_argument("--workload-class", default="")
    c.add_argument("--purpose", choices=("smoke","production","benchmark"), default="smoke")
    c.add_argument("--connection-alias", default="hpc"); c.add_argument("--account", default="research")
    c.add_argument("--qos", default=""); c.add_argument("--nodes", type=int, default=1)
    c.add_argument("--ntasks", type=int, default=1); c.add_argument("--cpus-per-task", type=int, default=1)
    c.add_argument("--gres", default=""); c.add_argument("--success-marker", default="")
    c.set_defaults(func=create)
    u = sub.add_parser("update", help="Update scheduler and application observations")
    u.add_argument("--project-root", required=True); u.add_argument("--job-id", required=True)
    u.add_argument("--state"); u.add_argument("--node"); u.add_argument("--elapsed")
    u.add_argument("--max-rss"); u.add_argument("--max-rss-scope", choices=("per_task","whole_job","unknown"))
    u.add_argument("--memory-peak-job-gib", type=float); u.add_argument("--memory-peak-source", choices=("sacct:TRESUsageInMax","site-monitoring"), default="")
    u.add_argument("--exit-code"); u.add_argument("--application-ok", choices=("yes","no","unknown"))
    u.add_argument("--marker"); u.add_argument("--stdout"); u.add_argument("--stderr")
    u.add_argument("--diagnosis"); u.add_argument("--result", action="append", default=[])
    u.set_defaults(func=update)
    l = sub.add_parser("list", help="List local job records")
    l.add_argument("--project-root", required=True); l.add_argument("--software")
    l.set_defaults(func=list_records)
    y = sub.add_parser("sync", help="Read allocation and step metrics from Slurm over SSH")
    y.add_argument("--project-root", required=True)
    y.add_argument("--job-id", required=True)
    y.add_argument("--connection-alias", default="hpc")
    y.set_defaults(func=sync_record)
    s = sub.add_parser("show", help="Print one record as JSON")
    s.add_argument("--project-root", required=True); s.add_argument("--job-id", required=True)
    s.set_defaults(func=lambda a: print(json.dumps(load(target_path(Path(a.project_root).resolve(),a.job_id)), indent=2, ensure_ascii=False)) or 0)
    a = p.parse_args()
    try: return a.func(a)
    except (OSError, ValueError, RuntimeError, json.JSONDecodeError) as e:
        print(f"ERROR: {e}", file=sys.stderr); return 1

if __name__ == "__main__":
    raise SystemExit(main())
