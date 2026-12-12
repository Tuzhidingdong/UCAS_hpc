"""Multi-engine input preflight and disposable validation helpers for UCAS HPC.

All remote commands are passed in by the CLI and are covered by mocked unit tests.
This module never invokes sbatch or creates a Slurm job.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import tempfile
import uuid
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Mapping

SUPPORTED_ENGINES = frozenset({"cp2k", "orca", "lammps"})
DEFAULT_MODULES = {
    "cp2k": "cp2k/2025.2-openmpi",
    "orca": "orca/6.1.0",
    "lammps": "lammps/22Jul2025",
}
MODULE_RE = re.compile(r"^[A-Za-z0-9_./:+-]{1,128}$")
SHA_RE = re.compile(r"^[0-9a-f]{64}$")
ROLE_RE = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
SUPPORTED_LAMMPS_PACKAGES = frozenset({
    "MANYBODY", "REAXFF", "MOLECULE", "KSPACE", "EXTRA-PAIR", "ML-IAP",
})
LAMMPS_PAIR_STYLE_PACKAGES = {
    "reaxff": "REAXFF", "reax/c": "REAXFF",
    "mliap": "ML-IAP", "mliap/kk": "ML-IAP",
    "mace": "ML-MACE", "mace/kk": "ML-MACE",
    "eam": "MANYBODY", "eam/alloy": "MANYBODY", "eam/fs": "MANYBODY",
    "tersoff": "MANYBODY", "tersoff/mod": "MANYBODY", "sw": "MANYBODY",
    "meam": "MANYBODY", "airebo": "MANYBODY", "rebo": "MANYBODY",
    "comb3": "MANYBODY", "bop": "MANYBODY",
    "lj/cut/tip4p/cut": "EXTRA-PAIR", "lj/cut/tip4p/long": "EXTRA-PAIR",
    "lj/charmm/coul/long": "EXTRA-PAIR", "coul/long/cs": "EXTRA-PAIR",
}
LAMMPS_CORE_PAIR_STYLES = frozenset({
    "lj/cut", "lj/cut/coul/cut", "harmonic", "buck", "buck/coul/cut",
    "morse", "born", "soft", "gauss", "dpd", "zero",
})


class MultiEngineValidationError(ValueError):
    """A local package or engine-specific input is invalid."""


def canonical_json(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def engine_for_operation(operation: Any) -> str | None:
    if not isinstance(operation, str) or not operation.strip():
        return None
    value = operation.strip().casefold()
    if value in SUPPORTED_ENGINES:
        return value
    if "." not in value:
        return None
    prefix, action = value.split(".", 1)
    if prefix not in SUPPORTED_ENGINES or not re.fullmatch(r"[a-z][a-z0-9_-]*", action):
        return None
    return prefix


def validate_engine_name(engine_name: Any, calculation_operation: Any, *, required: bool = False) -> str | None:
    if required and (not isinstance(calculation_operation, str) or not calculation_operation.strip()):
        raise MultiEngineValidationError("calculation_operation is required when engine_name is supplied")
    if engine_name is None:
        if required or calculation_operation:
            raise MultiEngineValidationError("engine_name is required when calculation_operation is supplied")
        return None
    if not isinstance(engine_name, str) or engine_name.strip().casefold() not in SUPPORTED_ENGINES:
        raise MultiEngineValidationError("engine_name must be one of cp2k, orca, or lammps")
    engine = engine_name.strip().casefold()
    if calculation_operation:
        operation_engine = engine_for_operation(calculation_operation)
        if operation_engine is None:
            raise MultiEngineValidationError(
                "calculation_operation must begin with cp2k., orca., or lammps. (or be an exact engine name)"
            )
        if operation_engine != engine:
            raise MultiEngineValidationError(
                f"engine_name {engine!r} does not match calculation_operation {str(calculation_operation)!r}"
            )
    return engine


def resolve_engine_module(root: Path, engine: str) -> str:
    configured_path = os.environ.get("UCAS_HPC_CONFIG", "").strip()
    config_path = Path(configured_path).expanduser() if configured_path else root / "hpc-project.json"
    config: dict[str, Any] = {}
    if configured_path and not config_path.is_file():
        raise MultiEngineValidationError("UCAS_HPC_CONFIG points to a missing or non-file configuration path")
    if config_path.exists():
        try:
            config = json.loads(config_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise MultiEngineValidationError("The local hpc-project.json configuration is unreadable") from exc
        if not isinstance(config, dict):
            raise MultiEngineValidationError("The local hpc-project.json root must be an object")
    software = config.get("software", {})
    preferred = software.get("preferred_modules", {}) if isinstance(software, Mapping) else {}
    module = preferred.get(engine, DEFAULT_MODULES[engine]) if isinstance(preferred, Mapping) else DEFAULT_MODULES[engine]
    if not isinstance(module, str) or not MODULE_RE.fullmatch(module):
        raise MultiEngineValidationError(f"The configured {engine} module identifier is invalid")
    return module


def render_slurm_template(template_text: str, values: Mapping[str, str]) -> str:
    """Render strict @@NAME@@ placeholders; missing and leftover tokens fail closed."""
    if not isinstance(template_text, str) or not isinstance(values, Mapping):
        raise MultiEngineValidationError("template text and replacement values are required")
    def replace(match: re.Match[str]) -> str:
        key = match.group(1)
        value = values.get(key)
        if not isinstance(value, str) or not value.strip():
            raise MultiEngineValidationError(f"template replacement {key} is missing or empty")
        if "\n" in value or "\r" in value or "\x00" in value:
            raise MultiEngineValidationError(f"template replacement {key} contains a control line")
        if key.endswith("_MODULE") and not MODULE_RE.fullmatch(value):
            raise MultiEngineValidationError(f"template replacement {key} is not a safe module identifier")
        if key == "ORCA_ABSOLUTE_PATH" and (
            not value.startswith("/")
            or any(char in value for char in ('"', "'", "$", "`", ";", "\\"))
        ):
            raise MultiEngineValidationError("ORCA_ABSOLUTE_PATH must be an injection-safe absolute POSIX path")
        return value
    rendered = re.sub(r"@@([A-Z0-9_]+)@@", replace, template_text)
    if re.search(r"@@[A-Z0-9_]+@@", rendered):
        raise MultiEngineValidationError("template contains unresolved placeholders")
    return rendered


def _safe_relative_name(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value or len(value) > 512:
        raise MultiEngineValidationError(f"{label} must be a non-empty relative POSIX path")
    if "\\" in value or ":" in value or any(ord(ch) < 32 for ch in value):
        raise MultiEngineValidationError(f"{label} must use safe relative POSIX path syntax")
    path = PurePosixPath(value)
    parts = value.split("/")
    if path.is_absolute() or any(part in {"", ".", ".."} or part.startswith("-") for part in parts):
        raise MultiEngineValidationError(f"{label} must not be absolute or contain traversal")
    # subprocess passes scp arguments directly, and modern scp uses SFTP where
    # shell quoting is not interpreted. Keep remote names portable and unambiguous.
    if any(not re.fullmatch(r"[A-Za-z0-9_.+@-]+", part) for part in parts):
        raise MultiEngineValidationError(
            f"{label} must use SCP-portable path components (ASCII letters, digits, dot, underscore, plus, @, or hyphen; no whitespace or shell metacharacters)"
        )
    return path.as_posix()


def _file_row(row: Any, label: str, default_role: str) -> dict[str, Any]:
    if not isinstance(row, Mapping):
        raise MultiEngineValidationError(f"{label} must be a JSON object")
    identity_field = "artifact_id" if default_role == "primary_input" else "reference"
    identity_value = row.get(identity_field)
    if not isinstance(identity_value, str) or not identity_value.strip():
        raise MultiEngineValidationError(f"{label}.{identity_field} must be a non-empty immutable package identity")
    local_path_value = row.get("local_path")
    if not isinstance(local_path_value, str) or not local_path_value.strip():
        raise MultiEngineValidationError(f"{label}.local_path is required")
    unresolved = Path(local_path_value).expanduser()
    if unresolved.is_symlink():
        raise MultiEngineValidationError(f"{label}.local_path must not be a symbolic link")
    try:
        local_path = unresolved.resolve(strict=True)
    except OSError as exc:
        raise MultiEngineValidationError(f"{label}.local_path is unavailable") from exc
    if not local_path.is_file():
        raise MultiEngineValidationError(f"{label}.local_path must be a regular file")
    expected = row.get("sha256")
    if not isinstance(expected, str) or not SHA_RE.fullmatch(expected.casefold()):
        raise MultiEngineValidationError(f"{label}.sha256 must be a 64-character SHA-256 digest")
    actual = sha256_file(local_path)
    if actual != expected.casefold():
        raise MultiEngineValidationError(f"SHA-256 mismatch for {label}")
    role = row.get("role", default_role)
    if not isinstance(role, str) or not ROLE_RE.fullmatch(role):
        raise MultiEngineValidationError(f"{label}.role is invalid")
    name = row.get("name") or row.get("relative_path") or local_path.name
    relative_path = _safe_relative_name(name, f"{label}.name")
    return {
        "artifact_ref": identity_value,
        "local_path": local_path,
        "sha256": actual,
        "role": role,
        "name": relative_path,
        "relative_path": relative_path,
        "format_id": row.get("format_id"),
    }


def _package_digest(package: Mapping[str, Any]) -> str:
    inputs = package.get("inputs", [])
    dependencies = package.get("dependencies", [])
    requested_outputs = package.get("requested_outputs", [])
    if not isinstance(inputs, list) or not inputs or not isinstance(dependencies, list):
        raise MultiEngineValidationError("package.inputs must be non-empty and package.dependencies must be an array")
    if not isinstance(requested_outputs, list) or any(
        not isinstance(item, str) or not item.strip() for item in requested_outputs
    ):
        raise MultiEngineValidationError("package.requested_outputs must be an array of non-empty strings")
    calculation_operation = package.get("calculation_operation")
    resource_profile = package.get("resource_profile")
    if not isinstance(calculation_operation, str) or not calculation_operation.strip():
        raise MultiEngineValidationError("package.calculation_operation must be a non-empty string")
    if not isinstance(resource_profile, str) or not resource_profile.strip():
        raise MultiEngineValidationError("package.resource_profile must be a non-empty string")
    identity = {
        "calculation_operation": calculation_operation,
        "resource_profile": resource_profile,
        "requested_outputs": sorted(requested_outputs),
        "inputs": [
            {key: item.get(key) for key in ("artifact_id", "sha256", "format_id", "role")}
            for item in inputs if isinstance(item, Mapping)
        ],
        "dependencies": [
            {key: item.get(key) for key in ("reference", "sha256", "format_id", "role", "name")}
            for item in dependencies if isinstance(item, Mapping)
        ],
    }
    if not identity["calculation_operation"] or not identity["resource_profile"]:
        raise MultiEngineValidationError("package.calculation_operation and resource_profile are required")
    return hashlib.sha256(canonical_json(identity)).hexdigest()


def _lammps_strip_comment(line: str) -> str:
    """Remove a LAMMPS # comment without truncating quoted text."""
    quote: str | None = None
    escaped = False
    for index, char in enumerate(line):
        if escaped:
            escaped = False
            continue
        if char == "\\" and quote is not None:
            escaped = True
            continue
        if quote is not None:
            if char == quote:
                quote = None
            continue
        if char in {"'", '"'}:
            quote = char
        elif char == "#":
            return line[:index]
    return line


def _validate_lammps_deck_text(text: str) -> tuple[list[int], list[str]]:
    """Validate a deliberately small, line-oriented LAMMPS run-0 subset."""
    forbidden = {
        "if", "include", "jump", "label", "next", "shell", "python",
        "minimize", "neb", "temper", "prd", "rerun", "read_restart",
        "read_dump", "molecule",
    }
    run_lines: list[int] = []
    read_data_paths: list[str] = []
    for line_no, line in enumerate(text.splitlines(), 1):
        code = _lammps_strip_comment(line)
        stripped = code.strip()
        if not stripped:
            continue
        if stripped.endswith("&"):
            raise MultiEngineValidationError(
                f"LAMMPS validation deck line {line_no} uses a continuation; multi-line commands are not accepted for run 0"
            )
        command = re.match(r"^([A-Za-z_][A-Za-z0-9_]*)\b", stripped)
        if not command:
            raise MultiEngineValidationError(
                f"LAMMPS validation deck line {line_no} is not a supported top-level command"
            )
        command_name = command.group(1).casefold()
        if command_name in forbidden:
            raise MultiEngineValidationError(
                f"LAMMPS validation deck command {command_name!r} is excluded from zero-step validation"
            )
        if command_name == "run":
            if not re.match(r"^run\s+[0-9]+(?:\s|$)", stripped, re.I):
                raise MultiEngineValidationError(
                    f"LAMMPS validation deck line {line_no} must use a literal non-negative integer run count"
                )
            run_lines.append(line_no - 1)
        elif re.search(r"\brun\b", stripped, re.I):
            raise MultiEngineValidationError(
                f"LAMMPS validation deck line {line_no} contains a run command outside a standalone top-level run line"
            )
        if command_name == "read_data":
            match = re.match(r"^read_data\s+([^\s#]+)(?:\s|$)", stripped, re.I)
            if not match:
                raise MultiEngineValidationError(
                    f"LAMMPS validation deck line {line_no} must use a literal read_data path"
                )
            read_data_paths.append(match.group(1))
    return run_lines, read_data_paths


def validate_package(engine: str, package: Mapping[str, Any], supplied_package_sha256: Any = None) -> dict[str, Any]:
    if not isinstance(package, Mapping):
        raise MultiEngineValidationError("package must be a JSON object")
    inputs, dependencies = package.get("inputs"), package.get("dependencies", [])
    if not isinstance(inputs, list) or not inputs or not isinstance(dependencies, list):
        raise MultiEngineValidationError("package.inputs must be non-empty and package.dependencies must be an array")
    rows: list[dict[str, Any]] = []
    refs: set[str] = set()
    names: set[str] = set()
    for index, row in enumerate(inputs):
        item = _file_row(row, f"package.inputs[{index}]", "primary_input")
        rows.append(item)
    for index, row in enumerate(dependencies):
        item = _file_row(row, f"package.dependencies[{index}]", "dependency")
        rows.append(item)
    for item in rows:
        if item["artifact_ref"] in refs:
            raise MultiEngineValidationError("duplicate artifact_id/reference values are not allowed")
        refs.add(item["artifact_ref"])
        if item["relative_path"] in names:
            raise MultiEngineValidationError("two package files resolve to the same relative name")
        names.add(item["relative_path"])
    primary = [item for item in rows if item["role"] == "primary_input"]
    if len(primary) != 1:
        raise MultiEngineValidationError("exactly one file must have role=primary_input")
    if engine == "orca":
        deck = primary[0]
        if PurePosixPath(deck["name"]).suffix.casefold() != ".inp":
            raise MultiEngineValidationError("ORCA primary input must be an .inp deck")
        try:
            content = deck["local_path"].read_text(encoding="utf-8-sig")
        except (OSError, UnicodeError) as exc:
            raise MultiEngineValidationError("ORCA input deck must be readable UTF-8 text") from exc
        if not re.search(r"(?im)^\s*!\s*\S+", content):
            raise MultiEngineValidationError("ORCA input deck must contain a non-empty ! method/keyword line")
        geometry = re.search(r"(?im)^\s*\*\s*(xyzfile|xyz)\b([^\r\n]*)", content)
        if not geometry:
            raise MultiEngineValidationError("ORCA input deck must contain an * xyz or * xyzfile geometry directive")
        geometry_kind = geometry.group(1).casefold()
        if geometry_kind == "xyzfile":
            fields = geometry.group(2).split()
            if len(fields) != 3:
                raise MultiEngineValidationError("ORCA * xyzfile requires charge, multiplicity and one coordinate filename")
            coordinate_name = _safe_relative_name(fields[2], "ORCA xyzfile coordinate name")
            if coordinate_name not in {item["name"] for item in rows if item is not deck}:
                raise MultiEngineValidationError("ORCA xyzfile coordinates must be declared as a package dependency")
        elif not re.search(r"(?m)^\s*\*\s*$", content[geometry.end():]):
            raise MultiEngineValidationError("ORCA inline xyz geometry block is not terminated by *")
    elif engine == "lammps":
        deck = primary[0]
        if PurePosixPath(deck["name"]).name != "in.lammps":
            raise MultiEngineValidationError("LAMMPS primary input must be named in.lammps")
        structures = [
            item for item in rows
            if item["role"] in {"structure", "structure_data"} or PurePosixPath(item["name"]).name == "structure.data"
        ]
        if len(structures) != 1 or structures[0]["name"] != "structure.data":
            raise MultiEngineValidationError("LAMMPS package must include one root-level structure.data file (role=structure)")
        potentials = [item for item in rows if item["role"] in {"potential", "potential_file", "force_field"}]
        sidecars = [item for item in rows if item["role"] in {"potential_sidecar", "sha256_sidecar"}]
        if package.get("potential_sidecar") is not None and not sidecars:
            raise MultiEngineValidationError(
                "potential_sidecar must also be declared in package.dependencies with role=potential_sidecar so its digest is package-bound"
            )
        if not potentials:
            raise MultiEngineValidationError("LAMMPS package must include at least one potential/force-field sidecar file")
        if len(sidecars) != 1:
            raise MultiEngineValidationError("LAMMPS package must include exactly one SHA-256 potential sidecar")
        sidecar = sidecars[0]
        expected: dict[str, str] = {}
        try:
            lines = sidecar["local_path"].read_text(encoding="utf-8-sig").splitlines()
        except (OSError, UnicodeError) as exc:
            raise MultiEngineValidationError("LAMMPS potential sidecar must be readable UTF-8 text") from exc
        for line_no, line in enumerate(lines, 1):
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            match = re.fullmatch(r"([0-9a-fA-F]{64})\s+[* ]?(.+?)", stripped)
            if not match:
                raise MultiEngineValidationError(f"LAMMPS potential sidecar line {line_no} is malformed")
            digest, filename = match.group(1).casefold(), match.group(2).strip()
            filename = _safe_relative_name(filename, f"potential sidecar line {line_no}")
            if filename in expected:
                raise MultiEngineValidationError("LAMMPS potential sidecar contains duplicate filenames")
            expected[filename] = digest
        potential_names = {item["name"] for item in potentials}
        if set(expected) != potential_names:
            raise MultiEngineValidationError("LAMMPS potential sidecar entries must exactly match staged potential files")
        for item in potentials:
            if expected[item["name"]] != item["sha256"]:
                raise MultiEngineValidationError(f"LAMMPS potential sidecar SHA-256 mismatch for {item['name']}")
        try:
            deck_text = deck["local_path"].read_text(encoding="utf-8-sig")
        except (OSError, UnicodeError) as exc:
            raise MultiEngineValidationError("LAMMPS in.lammps must be readable UTF-8 text") from exc
        _, read_data_paths = _validate_lammps_deck_text(deck_text)
        if read_data_paths != [structures[0]["name"]]:
            raise MultiEngineValidationError(
                "LAMMPS in.lammps must contain exactly one read_data command for the exact staged root-level structure.data path"
            )
        required_packages = required_lammps_packages(deck_text)
        unsupported = sorted(required_packages - SUPPORTED_LAMMPS_PACKAGES)
        if unsupported:
            raise MultiEngineValidationError(
                "LAMMPS package(s) are explicitly unsupported by this UCAS profile: " + ", ".join(unsupported)
            )
    elif engine == "cp2k":
        # Keep the historical CP2K input filename behavior; the legacy
        # cp2k.psmp --check validator remains authoritative for CP2K syntax.
        pass
    else:
        raise MultiEngineValidationError(f"unsupported engine: {engine}")

    package_digest = _package_digest(package)
    supplied = supplied_package_sha256 or package.get("package_sha256")
    if not isinstance(supplied, str) or not SHA_RE.fullmatch(supplied.casefold()):
        raise MultiEngineValidationError("package_sha256 must be a 64-character lowercase SHA-256 digest")
    if supplied.casefold() != package_digest:
        raise MultiEngineValidationError("package_sha256 differs from the canonical immutable package manifest")
    return {
        "files": rows,
        "primary": primary[0],
        "package_sha256": package_digest,
        "required_packages": sorted(required_lammps_packages(deck_text)) if engine == "lammps" else [],
        "input_digests": [{"artifact_ref": row["artifact_ref"], "sha256": row["sha256"]} for row in rows],
    }


def _module_setup(engine: str, module_name: str) -> str:
    setup = [
        "set -euo pipefail",
        "source /etc/profile.d/modules.sh",
        "module use /public/env/modules/apps",
        "module use /public/env/modules/tools",
    ]
    if engine == "lammps":
        setup.append('if [[ -d /public/software/oneapi-2025.2/modulefiles ]]; then module use /public/software/oneapi-2025.2/modulefiles; fi')
    setup.append("module load " + shlex.quote(module_name))
    return "\n".join(setup)


def _engine_probe_script(engine: str, module_name: str) -> str:
    setup = _module_setup(engine, module_name)
    package_probe = ""
    if engine == "cp2k":
        binary = 'exe="$(command -v cp2k.psmp)"'
    elif engine == "orca":
        binary = 'exe="$(command -v orca)"\nmpi="$(mpirun --version 2>&1)"\ngrep -Eqi "Open MPI|OpenRTE" <<< "$mpi" || { echo "OpenMPI runtime unavailable" >&2; exit 81; }\nprintf "__UCAS_MPI_BEGIN__%s__UCAS_MPI_END__\\n" "$mpi"'
    else:
        binary = 'exe="$(command -v lmp_mpi)"'
        package_probe = "\n".join([
            'help_output="$("$exe" -h 2>&1)"',
            'installed_packages="$(printf \'%s\n\' "$help_output" | awk \'/Installed packages:/ { active=1; sub(/^.*Installed packages:[[:space:]]*/, ""); if (NF) print; next } active { if (!NF) exit; print }\' | tr \'\\n\' \' \')"',
            'printf "__UCAS_LAMMPS_PACKAGES_BEGIN__%s__UCAS_LAMMPS_PACKAGES_END__\\n" "$installed_packages"',
        ])
    return setup + "\n" + binary + ("\n" + package_probe if package_probe else "") + "\n" + "\n".join([
        'test -n "$exe" && test -x "$exe"',
        'exe_abs="$(readlink -f -- "$exe")"',
        'exe_sha="$(sha256sum -- "$exe_abs" | awk \'{print $1}\')"',
        'printf "__UCAS_ENGINE_META__%s|%s\\n" "$exe_abs" "$exe_sha"',
    ])


def _parse_engine_probe(output: str, engine: str | None = None) -> dict[str, Any]:
    match = re.search(r"^__UCAS_ENGINE_META__(.+)\|([0-9a-f]{64})$", output, re.M)
    if not match:
        raise MultiEngineValidationError("remote engine probe omitted executable path or SHA-256 identity")
    result = {"executable_path": match.group(1), "executable_sha256": match.group(2)}
    mpi = re.search(r"__UCAS_MPI_BEGIN__(.*?)__UCAS_MPI_END__", output, re.S)
    if mpi:
        result["openmpi_version_evidence"] = mpi.group(1).strip()[:2000]
    if engine == "lammps":
        packages = re.search(
            r"__UCAS_LAMMPS_PACKAGES_BEGIN__(.*?)__UCAS_LAMMPS_PACKAGES_END__",
            output, re.S,
        )
        if not packages:
            raise MultiEngineValidationError(
                "LAMMPS package capability probe is missing; refusing to assume package support"
            )
        detected = sorted(set(re.findall(
            r"(?<![A-Z0-9-])[A-Z][A-Z0-9-]*(?![A-Z0-9-])", packages.group(1)
        )))
        if not detected:
            raise MultiEngineValidationError(
                "LAMMPS lmp_mpi -h did not report an Installed packages set"
            )
        result["detected_packages"] = detected
        result["supported_packages"] = sorted(SUPPORTED_LAMMPS_PACKAGES.intersection(detected))
    return result


def required_lammps_packages(deck_text: str) -> set[str]:
    """Infer package requirements from the validated immutable top-level deck."""
    required: set[str] = set()
    for line_no, line in enumerate(deck_text.splitlines(), 1):
        code = _lammps_strip_comment(line).strip()
        if not code:
            continue
        try:
            tokens = shlex.split(code, comments=False, posix=True)
        except ValueError as exc:
            raise MultiEngineValidationError(f"LAMMPS deck line {line_no} has malformed quoting") from exc
        if not tokens:
            continue
        command = tokens[0].casefold()
        if command == "pair_style":
            if len(tokens) < 2:
                raise MultiEngineValidationError(f"LAMMPS pair_style on line {line_no} is incomplete")
            style = tokens[1].casefold()
            if style in {"hybrid", "hybrid/overlay", "hybrid/scaled"}:
                raise MultiEngineValidationError(
                    "LAMMPS hybrid pair styles are not accepted until every sub-style has an explicit package mapping"
                )
            package = LAMMPS_PAIR_STYLE_PACKAGES.get(style)
            if package:
                required.add(package)
            elif style not in LAMMPS_CORE_PAIR_STYLES:
                raise MultiEngineValidationError(
                    f"LAMMPS pair_style {style!r} has no explicit package capability mapping; refusing to assume support"
                )
            if "long" in style:
                required.add("KSPACE")
        elif command == "kspace_style" and len(tokens) > 1 and tokens[1].casefold() != "none":
            required.add("KSPACE")
        elif command in {"bond_style", "angle_style", "dihedral_style", "improper_style", "molecule"}:
            required.add("MOLECULE")
        elif command == "fix" and len(tokens) > 3 and tokens[3].casefold() in {"shake", "rattle", "rigid", "rigid/small"}:
            required.add("MOLECULE")
        elif command == "compute" and len(tokens) > 3 and tokens[3].casefold() in {"mliap", "mliap/kk"}:
            required.add("ML-IAP")
    return required


def validate_lammps_package_support(required: set[str] | list[str], detected: set[str] | list[str]) -> None:
    required_set = {str(item).upper() for item in required}
    detected_set = {str(item).upper() for item in detected}
    unsupported = sorted(required_set - SUPPORTED_LAMMPS_PACKAGES)
    if unsupported:
        raise MultiEngineValidationError(
            "LAMMPS package(s) are explicitly unsupported by this UCAS profile: " + ", ".join(unsupported)
        )
    missing = sorted(required_set - detected_set)
    if missing:
        raise MultiEngineValidationError(
            "LAMMPS package(s) required by the input were not present in the lmp_mpi -h probe: " + ", ".join(missing)
        )


def preflight_engine(
    engine: str, package: Mapping[str, Any], package_sha256: str,
    module_name: str, alias: str, run_ssh: Callable[..., Any],
) -> dict[str, Any]:
    manifest = validate_package(engine, package, package_sha256)
    probe = run_ssh(alias, _engine_probe_script(engine, module_name), timeout=90)
    if int(getattr(probe, "returncode", 1)) != 0:
        raise MultiEngineValidationError(f"UCAS {engine} module/binary preflight failed")
    evidence = _parse_engine_probe(str(getattr(probe, "stdout", "") or ""), engine)
    if engine == "lammps":
        validate_lammps_package_support(manifest["required_packages"], evidence["detected_packages"])
        evidence["required_packages"] = manifest["required_packages"]
    return {
        "engine_name": engine,
        "module_name": module_name,
        **evidence,
        "files_verified": len(manifest["files"]),
        "package_sha256": manifest["package_sha256"],
    }


def _lammps_zero_step_deck(path: Path, target: Path) -> Path:
    text = path.read_text(encoding="utf-8-sig")
    run_lines, _ = _validate_lammps_deck_text(text)
    lines: list[str] = []
    for index, line in enumerate(text.splitlines()):
        if index in run_lines:
            code = _lammps_strip_comment(line)
            comment = line[len(code):]
            prefix = line[:len(line) - len(line.lstrip())]
            lines.append(prefix + "run 0" + (("  " + comment) if comment else ""))
        else:
            lines.append(line)
    if not run_lines:
        lines.append("run 0")
    target.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    return target


def validate_input_engine(
    engine: str, package: Mapping[str, Any], package_sha256: str,
    module_name: str, alias: str, run_ssh: Callable[..., Any],
    run_process: Callable[..., Any],
) -> dict[str, Any]:
    """Stage only declared files, verify remote hashes, validate, then owner-clean."""
    manifest = validate_package(engine, package, package_sha256)
    rows = list(manifest["files"])
    with tempfile.TemporaryDirectory(prefix="ucas-engine-validate-") as temp_dir:
        if engine == "lammps":
            dry_input = _lammps_zero_step_deck(manifest["primary"]["local_path"], Path(temp_dir) / ".ucas-validation.in")
            rows.append({
                "artifact_ref": "ucas-generated-run0-input",
                "local_path": dry_input,
                "sha256": sha256_file(dry_input),
                "role": "validation_input",
                "name": ".ucas-validation.in",
                "relative_path": ".ucas-validation.in",
            })
        token = uuid.uuid4().hex
        workdir_name = ".ucas-hpc-engine-validate-" + token
        workdir: str | None = None
        failure: tuple[str, str] | None = None
        validation: dict[str, Any] = {
            "engine_name": engine,
            "module_name": module_name,
            "staged_file_count": len(rows),
            "temporary_workspace_cleaned": False,
        }
        try:
            init_script = _engine_probe_script(engine, module_name) + "\n" + "\n".join([
                'work_dir="$HOME/' + workdir_name + '"',
                'mkdir -m 700 -- "$work_dir"',
                'printf "%s" ' + shlex.quote(token) + ' > "$work_dir/.ucas-owner"',
                'printf "__UCAS_WORKDIR__%s\\n" "$work_dir"',
            ])
            initialized = run_ssh(alias, init_script, timeout=90)
            init_output = str(getattr(initialized, "stdout", "") or "")
            work_match = re.search(r"^__UCAS_WORKDIR__(.+)$", init_output, re.M)
            if work_match:
                candidate = work_match.group(1).strip()
                parsed = PurePosixPath(candidate)
                if parsed.is_absolute() and parsed.name == workdir_name and ".." not in parsed.parts:
                    workdir = candidate
            if int(getattr(initialized, "returncode", 1)) != 0 or not workdir:
                failure = ("UCAS_ENGINE_ENVIRONMENT_UNAVAILABLE", f"UCAS could not load the configured {engine} module or create a private validation workspace")
            else:
                validation.update(_parse_engine_probe(init_output, engine))
                if engine == "lammps":
                    validate_lammps_package_support(manifest["required_packages"], validation["detected_packages"])
                    validation["required_packages"] = manifest["required_packages"]
                parents = sorted({
                    str(PurePosixPath(workdir) / str(PurePosixPath(row["relative_path"]).parent))
                    for row in rows
                })
                mkdir_script = "set -euo pipefail\n" + "\n".join("mkdir -p -- " + shlex.quote(item) for item in parents)
                made = run_ssh(alias, mkdir_script, timeout=30)
                if int(getattr(made, "returncode", 1)) != 0:
                    failure = ("INPUT_STAGING_FAILED", "UCAS could not create input directories in the private validation workspace")
                else:
                    for row in rows:
                        remote_path = str(PurePosixPath(workdir) / row["relative_path"])
                        target = alias + ":" + shlex.quote(remote_path)
                        copied = run_process(
                            ["scp", "-q", "--", str(row["local_path"]), target],
                            capture_output=True, text=True, timeout=120, check=False,
                        )
                        if int(getattr(copied, "returncode", 1)) != 0:
                            failure = ("INPUT_STAGING_FAILED", "An explicitly declared input/dependency could not be staged to UCAS")
                            break
                    if failure is None:
                        verify = ["set -euo pipefail", "cd -- " + shlex.quote(workdir)]
                        for index, row in enumerate(rows):
                            remote = str(PurePosixPath(workdir) / row["relative_path"])
                            verify.extend([
                                'actual="$(sha256sum -- ' + shlex.quote(remote) + " | awk '{print $1}')\"",
                                '[ "$actual" = ' + shlex.quote(row["sha256"]) + " ]",
                                'printf "__UCAS_INPUT_HASH_' + str(index) + '__%s\\n" "$actual"',
                            ])
                        if engine == "lammps":
                            probe = _engine_probe_script(engine, module_name)
                            # Re-load the module in the same shell that runs the dry-run command.
                            verify_script = probe + "\n" + "\n".join(verify) + "\n" + "\n".join([
                                'cd -- ' + shlex.quote(workdir),
                                'printf "%s\\n" "__UCAS_LAMMPS_RUN0_BEGIN__"',
                                '"$exe_abs" -in .ucas-validation.in -log none',
                                'printf "%s\\n" "__UCAS_LAMMPS_RUN0_END__"',
                            ])
                        else:
                            verify_script = "set -euo pipefail\n" + _module_setup(engine, module_name) + "\n" + "\n".join(verify)
                        checked = run_ssh(alias, verify_script, timeout=240 if engine == "lammps" else 120)
                        stdout = str(getattr(checked, "stdout", "") or "")
                        stderr = str(getattr(checked, "stderr", "") or "")
                        output = (stdout + "\n" + stderr).strip()
                        mismatch = False
                        for index, row in enumerate(rows):
                            marker = f"__UCAS_INPUT_HASH_{index}__"
                            found = re.search(r"^" + re.escape(marker) + r"([0-9a-f]{64})$", stdout, re.M)
                            if not found or found.group(1) != row["sha256"]:
                                mismatch = True
                        if mismatch:
                            failure = ("REMOTE_INPUT_DIGEST_MISMATCH", "A staged file SHA-256 did not match its local immutable declaration")
                        elif int(getattr(checked, "returncode", 1)) != 0:
                            failure = (
                                "LAMMPS_RUN0_FAILED" if engine == "lammps" else "ORCA_INPUT_VALIDATION_FAILED",
                                f"UCAS {engine} input validation returned a non-zero status",
                            )
                        else:
                            validation["input_hashes_verified"] = len(rows)
                            if engine == "lammps":
                                if "Loop time of" not in output and "Total wall time" not in output:
                                    failure = ("LAMMPS_RUN0_EVIDENCE_MISSING", "LAMMPS did not emit its run 0 completion evidence")
                                else:
                                    validation["dry_run_status"] = "passed"
                                    validation["dry_run_command"] = "lmp -in .ucas-validation.in"
                                    validation["dry_run_output"] = output[-8000:]
                            else:
                                validation["deck_status"] = "passed"
                            if failure is None:
                                validation["state"] = "VALIDATED"
        except (OSError, TimeoutError) as exc:
            failure = ("UCAS_ENGINE_TRANSPORT_FAILED", f"UCAS {engine} validation transport failed: {type(exc).__name__}")
        finally:
            try:
                cleanup = "\n".join([
                    "set -euo pipefail",
                    'work_dir="$HOME/' + workdir_name + '"',
                    'if [[ ! -e "$work_dir" ]]; then exit 0; fi',
                    'if [[ -f "$work_dir/.ucas-owner" ]] && [[ "$(cat -- "$work_dir/.ucas-owner")" == ' + shlex.quote(token) + ' ]]; then',
                    '  rm -rf -- "$work_dir"',
                    "else",
                    '  echo "temporary workspace ownership marker mismatch" >&2',
                    "  exit 73",
                    "fi",
                ])
                cleaned = run_ssh(alias, cleanup, timeout=30)
                if int(getattr(cleaned, "returncode", 1)) == 0:
                    validation["temporary_workspace_cleaned"] = True
                else:
                    validation["temporary_workspace_cleaned"] = False
                    failure = ("TEMPORARY_WORKSPACE_CLEANUP_FAILED", "UCAS temporary validation workspace cleanup could not be confirmed safely")
            except (OSError, TimeoutError):
                validation["temporary_workspace_cleaned"] = False
                failure = ("TEMPORARY_WORKSPACE_CLEANUP_FAILED", "UCAS temporary validation workspace cleanup could not be confirmed")
        if failure is not None:
            raise MultiEngineValidationError(f"{failure[0]}: {failure[1]}")
        if not validation.get("temporary_workspace_cleaned"):
            raise MultiEngineValidationError("TEMPORARY_WORKSPACE_CLEANUP_FAILED: UCAS temporary validation workspace cleanup was not confirmed")
        validation["state"] = "VALIDATED"
        validation["package_sha256"] = manifest["package_sha256"]
        validation["input_digests"] = manifest["input_digests"]
        return validation
