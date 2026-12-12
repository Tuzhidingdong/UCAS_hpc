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


def invocation_ledger_dir(root):
    """Return the existing UCAS job-record directory; reservations are not a second ledger."""
    return Path(root).expanduser().resolve() / ".agents" / "skills" / "hpc-remote-workflow" / ".hpc" / "job-records"


def invocation_record_path(root, invocation_ref):
    digest = hashlib.sha256(str(invocation_ref).encode("utf-8")).hexdigest()
    return invocation_ledger_dir(root) / ("invocation-" + digest + ".json")


def find_invocation(root, invocation_ref=None, idempotency_key=None):
    """Find a submission reservation/job record by stable invocation or idempotency identity."""
    if not invocation_ref and not idempotency_key:
        raise ValueError("invocation_ref or idempotency_key is required")
    folder = invocation_ledger_dir(root)
    matches = []
    if not folder.is_dir():
        return None
    for path in folder.glob("*.json"):
        try:
            record = load(path)
        except (OSError, ValueError, json.JSONDecodeError):
            continue
        if invocation_ref and record.get("invocation_ref") != invocation_ref:
            continue
        if idempotency_key and record.get("idempotency_key") != idempotency_key:
            continue
        if record.get("record_kind") == "callable_invocation":
            matches.append((path, record))
    if not matches:
        return None
    # A bind operation writes the numeric Job-ID record before deleting its reservation.
    # During that tiny atomicity window both entries may exist; prefer the numeric record.
    matches.sort(key=lambda item: (bool(item[1].get("job_id")), item[1].get("updated_at_utc", "")), reverse=True)
    first_path, first_record = matches[0]
    for _, other in matches[1:]:
        for field in ("invocation_ref", "idempotency_key", "package_sha256", "calculation_operation"):
            if first_record.get(field) != other.get(field):
                raise ValueError("Conflicting UCAS invocation records exist; refusing an ambiguous lookup")
    return first_path, first_record


def reserve_invocation(root, record):
    """Durably reserve an invocation in the existing job-record ledger before any sbatch call."""
    root = Path(root).expanduser().resolve(strict=True)
    required = ("invocation_ref", "idempotency_key", "package_sha256", "calculation_operation")
    if any(not isinstance(record.get(key), str) or not record[key].strip() for key in required):
        raise ValueError("invocation reservation is missing a stable identity or package binding")
    folder = invocation_ledger_dir(root)
    lock = acquire_ledger_lock(root)
    try:
        path = invocation_record_path(root, record["invocation_ref"])
        existing = find_invocation(root, invocation_ref=record["invocation_ref"])
        if existing:
            old_path, old_record = existing
            for field in required:
                if old_record.get(field) != record.get(field):
                    raise ValueError("invocation_ref already exists with a different immutable package or idempotency binding")
            return old_path, old_record, False
        by_key = find_invocation(root, idempotency_key=record["idempotency_key"])
        if by_key:
            old_path, old_record = by_key
            if old_record.get("invocation_ref") != record["invocation_ref"] or old_record.get("package_sha256") != record["package_sha256"]:
                raise ValueError("idempotency_key is already bound to a different invocation/package")
            return old_path, old_record, False
        payload = dict(record)
        payload.update({
            "schema_version": 1, "record_kind": "callable_invocation", "job_id": None,
            "created_at_utc": now(), "updated_at_utc": now(),
        })
        save(path, payload)
        return path, payload, True
    finally:
        lock.unlink(missing_ok=True)


def update_invocation(root, invocation_ref, updates):
    """Atomically update the existing invocation/job record without creating another store."""
    lock = acquire_ledger_lock(root)
    try:
        found = find_invocation(root, invocation_ref=invocation_ref)
        if not found:
            raise FileNotFoundError("No matching UCAS invocation reservation exists")
        path, record = found
        updated = dict(record)
        updated.update(dict(updates))
        updated["updated_at_utc"] = now()
        save(path, updated)
        return path, updated
    finally:
        lock.unlink(missing_ok=True)


def bind_invocation_job(root, invocation_ref, job_id):
    """Promote the reservation into the existing numeric Slurm job-record filename."""
    if not JOB_RE.fullmatch(str(job_id)):
        raise ValueError("Invalid Slurm job ID")
    lock = acquire_ledger_lock(root)
    try:
        found = find_invocation(root, invocation_ref=invocation_ref)
        if not found:
            raise FileNotFoundError("No matching UCAS invocation reservation exists")
        source, record = found
        target = target_path(Path(root).expanduser().resolve(), str(job_id))
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists():
            existing = load(target)
            if existing.get("invocation_ref") != invocation_ref or existing.get("package_sha256") != record.get("package_sha256"):
                raise FileExistsError("Refusing to overwrite an unrelated UCAS job record")
        promoted = dict(record)
        promoted["job_id"] = str(job_id)
        promoted["record_kind"] = "callable_invocation"
        promoted["status"] = "SUBMITTED"
        promoted["state"] = "SUBMITTED"
        promoted.setdefault("slurm", {})["state"] = "SUBMITTED"
        promoted["updated_at_utc"] = now()
        save(target, promoted)
        if source != target:
            source.unlink(missing_ok=True)
        return target, promoted
    finally:
        lock.unlink(missing_ok=True)


def record_invocation_results(root, job_id, result_paths):
    """Register only explicitly collected local files in the existing job record."""
    lock = acquire_ledger_lock(root)
    try:
        path = target_path(Path(root).expanduser().resolve(), str(job_id))
        record = load(path)
        results = list(record.get("results", []))
        known = {item.get("path") if isinstance(item, dict) else str(item) for item in results}
        for raw_path in result_paths:
            item = file_info(raw_path, Path(root).expanduser().resolve())
            if item["path"] not in known:
                results.append(item)
                known.add(item["path"])
        record["results"] = results
        record["updated_at_utc"] = now()
        save(path, record)
        return path, record
    finally:
        lock.unlink(missing_ok=True)


def ledger_lock_path(root):
    return invocation_ledger_dir(root) / ".callable-ledger.lock"


def acquire_ledger_lock(root):
    folder = invocation_ledger_dir(root)
    folder.mkdir(parents=True, exist_ok=True)
    lock = ledger_lock_path(root)
    try:
        fd = os.open(str(lock), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError as exc:
        raise RuntimeError("Another process is updating the UCAS job-record ledger; retry only after it exits") from exc
    os.close(fd)
    return lock


def claim_submission(root, invocation_ref, package_sha256, calculation_operation,
                     authorization_ref, consumed_at_utc):
    """Single-writer transition PREPARED -> SUBMITTING, consumed exactly once."""
    lock = acquire_ledger_lock(root)
    try:
        found = find_invocation(root, invocation_ref=invocation_ref)
        if not found:
            raise FileNotFoundError("No matching UCAS invocation reservation exists")
        path, record = found
        if record.get("state") != "PREPARED" or record.get("job_id"):
            raise ValueError("Only a PREPARED invocation without a Job ID can be claimed for submission")
        if record.get("package_sha256") != package_sha256 or record.get("calculation_operation") != calculation_operation:
            raise ValueError("Submission claim does not match the immutable package binding")
        auth = record.get("authorization")
        if not isinstance(auth, dict) or auth.get("authorization_ref") != authorization_ref or auth.get("consumed_at_utc"):
            raise ValueError("The one-time owner authorization is absent, mismatched, or already consumed")
        updated = dict(record)
        updated_auth = dict(auth)
        updated_auth["consumed_at_utc"] = consumed_at_utc
        updated["authorization"] = updated_auth
        updated["state"] = "SUBMITTING"
        updated["status"] = "SUBMITTING"
        updated["slurm"] = {**record.get("slurm", {}), "state": "SUBMITTING"}
        updated["updated_at_utc"] = now()
        save(path, updated)
        return path, updated
    finally:
        lock.unlink(missing_ok=True)

def create(a):
    root = Path(a.project_root).expanduser().resolve(strict=True)
    if min(a.nodes, a.ntasks, a.cpus_per_task) < 1:
        raise ValueError("nodes, ntasks, and cpus-per-task must be positive integers")
    if not isinstance(a.account, str) or not a.account.strip():
        raise ValueError("Set UCAS_HPC_ACCOUNT locally or pass --account before creating a job record")
    if not isinstance(a.account, str) or not a.account.strip():
        raise ValueError("Set UCAS_HPC_ACCOUNT locally or pass --account before creating a job record")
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
    c.add_argument("--connection-alias", default="hpc"); c.add_argument("--account", default=os.environ.get("UCAS_HPC_ACCOUNT", ""))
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
