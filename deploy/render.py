#!/usr/bin/env python3
"""Render deploy/out/config.json from config.tmpl.json, gateway.env and a grants file.

render.py [--grants FILE]               write deploy/out/config.json (default grants: deploy/grants.json)
render.py [--grants FILE] --verify-ids  also check every grant's ids against the GitHub API (needs gh)
render.py --print-env [--execute]       print the validated, resolved settings as shell assignments
                                        (deploy.sh); --execute refuses the placeholder project id
                                        and, with dynamic grants, the placeholder CLOUD_ID

Every form takes --local FILE (default deploy/gateway.local.env; a named file must exist)
and --project ID (overrides P from gateway.env and the local file).

Standard library only. The gateway re-validates the rendered file (`jira-gateway -check`).
"""

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ENV_KEYS = (
    "P",
    "R",
    "N",
    "AUD",
    "ISSUER",
    "CONFIG_SECRET",
    "READ_ID_SECRET",
    "READ_SECRET_SECRET",
    "WRITE_ID_SECRET",
    "WRITE_SECRET_SECRET",
    "MIN_INSTANCES",
    "MAX_INSTANCES",
    "CONCURRENCY",
    "CPU",
    "MEMORY",
    "MAX_RESPONSE_BYTES",
    "FILTER_SLOTS",
    "CLOUD_ID",
    "GRANTS_PROPERTY_KEY",
    "GRANTS_REFRESH_SECONDS",
)
INT_KEYS = ("MAX_INSTANCES", "CONCURRENCY", "CPU", "MAX_RESPONSE_BYTES", "FILTER_SLOTS")
# These may be empty: an empty GRANTS_PROPERTY_KEY renders the static grants file
# instead of fetching grants from Jira (and CLOUD_ID goes with it).
OPTIONAL_EMPTY = ("CLOUD_ID", "GRANTS_PROPERTY_KEY")
# These may be empty in gateway.env, meaning derived from N: AUD is N itself and each
# secret name is N plus its suffix.
SECRET_SUFFIXES = {
    "CONFIG_SECRET": "-grants",
    "READ_ID_SECRET": "-read-client-id",
    "READ_SECRET_SECRET": "-read-client-secret",
    "WRITE_ID_SECRET": "-write-client-id",
    "WRITE_SECRET_SECRET": "-write-client-secret",
}
DERIVED = ("AUD", *SECRET_SUFFIXES)
# N names the Cloud Run service, the Artifact Registry repository and the runtime
# service account. A service account id is 6 to 30 characters: lower-case letters,
# digits and hyphens, starting with a letter and not ending with a hyphen. That is
# stricter than Cloud Run's own service-name rule (at most 49 characters).
SERVICE_NAME = re.compile(r"^[a-z][a-z0-9-]{4,28}[a-z0-9]$")
SECRET_NAME = re.compile(r"^[A-Za-z0-9_-]{1,255}$")
# A GCP project id: 6 to 30 characters, same character rule.
PROJECT_ID = re.compile(r"^[a-z][a-z0-9-]{4,28}[a-z0-9]$")
# Your own values go in a git-ignored local file, one KEY=VALUE per line: by default
# gateway.local.env, or one file per environment with --local. It may set only these
# keys: the values that differ per environment. Every other setting (issuer,
# audience, secret names, sizes) is trust or capacity configuration and stays in the
# reviewed gateway.env.
LOCAL_ENV = "gateway.local.env"
LOCAL_KEYS = (
    "P",
    "R",
    "N",
    "CLOUD_ID",
    "GRANTS_PROPERTY_KEY",
    "GRANTS_REFRESH_SECONDS",
    "MIN_INSTANCES",
    "MAX_INSTANCES",
)
# gateway.env's project id is a placeholder: a real deploy (--execute) must set P
# with --project or in the local file.
PLACEHOLDER_PROJECT = "example-project"
# gateway.env's cloud id is a placeholder too: with dynamic grants on, a real deploy
# must set CLOUD_ID in the local file.
PLACEHOLDER_CLOUD_ID = "00000000-0000-0000-0000-000000000000"
# Memory budget per request in flight, in copies of a maximum-size response: the read
# buffer (up to 2 copies while it grows) plus the filter (measured at about 3 copies by
# internal/respfilter TestStripMemoryBudget, which asserts at most 12). 12 is the
# conservative figure, applied to every request, not only filtered ones.
COPIES_PER_RESPONSE = 12
MEMORY_HEADROOM = 32 << 20
# GOMEMLIMIT is this share of MEMORY.
GOMEMLIMIT_SHARE = 0.8
MEMORY_RE = re.compile(r"^([0-9]+)(Mi|Gi)$")
# deploy.sh evals the --print-env output: keep values to shell-inert characters.
SAFE_VALUE = re.compile(r"^[A-Za-z0-9._:/-]+$")
REPO = re.compile(r"^[A-Za-z0-9-]+/[A-Za-z0-9._-]+$")
DIGITS = re.compile(r"^[1-9][0-9]{0,19}$")
CLOUD_ID = re.compile(r"^[A-Za-z0-9-]{1,64}$")
PROJECT = re.compile(r"^[A-Z][A-Z0-9_]+$")
# The Jira project entity property holding grant values (set through Jira's REST API).
GRANTS_PROPERTY_KEY_RE = re.compile(r"^[A-Za-z0-9._-]{1,255}$")
GRANT_KEYS = {
    "repository",
    "repository_id",
    "repository_owner_id",
    "cloudId",
    "level",
    "projects",
}


def load_env(
    execute: bool = False, local: Path | None = None, project: str | None = None
) -> dict:
    """Plain KEY=VALUE lines; no quoting, no inline comments, no duplicates.

    Precedence for P: project (the command line), then the local file, then
    gateway.env. The local file is HERE/gateway.local.env if it exists, or `local`,
    which must exist. Returns the resolved values (derived AUD and secret names).
    """
    env = {}
    for n, line in enumerate((HERE / "gateway.env").read_text().splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        key, sep, value = line.partition("=")
        if not sep or key not in ENV_KEYS:
            raise ValueError(
                f"gateway.env:{n}: expected KEY=VALUE with KEY in {ENV_KEYS} and a plain value"
            )
        if value == "" and key not in OPTIONAL_EMPTY + DERIVED:
            raise ValueError(f"gateway.env:{n}: {key} must not be empty")
        if value and not SAFE_VALUE.match(value):
            raise ValueError(
                f"gateway.env:{n}: expected KEY=VALUE with KEY in {ENV_KEYS} and a plain value"
            )
        if key in env:
            raise ValueError(f"gateway.env:{n}: duplicate {key}")
        env[key] = value
    if local is None:
        local = HERE / LOCAL_ENV
        if not local.exists():
            local = None
    elif not local.is_file():
        raise ValueError(f"--local {local}: no such file")
    name = local.name if local else LOCAL_ENV
    if local:
        seen = set()
        for n, line in enumerate(local.read_text().splitlines(), 1):
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            key, sep, value = line.partition("=")
            if not sep or not key:
                raise ValueError(f"{name}:{n}: expected KEY=VALUE")
            if key not in LOCAL_KEYS:
                raise ValueError(
                    f"{name}:{n}: {key} may not be set here; only {', '.join(LOCAL_KEYS)} may"
                )
            if key in seen:
                raise ValueError(f"{name}:{n}: duplicate {key}")
            if value == "" and key not in OPTIONAL_EMPTY:
                raise ValueError(f"{name}:{n}: {key} must not be empty")
            if value and not SAFE_VALUE.match(value):
                raise ValueError(f"{name}:{n}: {key} must be a plain value")
            seen.add(key)
            env[key] = value
        # Names only, on stderr: deploy.sh evals stdout of --print-env.
        for key in sorted(seen):
            print(f"{name} overrides {key}", file=sys.stderr)
    if project is not None:
        env["P"] = project
        print("command line overrides P", file=sys.stderr)
    missing = [k for k in ENV_KEYS if k not in env]
    if missing:
        raise ValueError(f"gateway.env: missing {missing}")
    for k in INT_KEYS:
        if not env[k].isdigit() or int(env[k]) < 1:
            raise ValueError(f"gateway.env: {k} must be a positive integer")
    if not SERVICE_NAME.match(env["N"]):
        raise ValueError(
            "N must be 6 to 30 lower-case letters, digits and hyphens, starting with a "
            "letter and not ending with a hyphen (it is also the service account id)"
        )
    if not PROJECT_ID.match(env["P"]):
        raise ValueError(
            "P must be a GCP project id: 6 to 30 lower-case letters, digits and hyphens, "
            "starting with a letter and not ending with a hyphen"
        )
    if execute and env["P"] == PLACEHOLDER_PROJECT:
        raise ValueError(
            f"P is the placeholder {PLACEHOLDER_PROJECT}; pass --project <your-project-id> "
            f"or set P=<your-project-id> in {name} to deploy"
        )
    # Empty means derived from N. An explicit value can come only from gateway.env.
    if not env["AUD"]:
        env["AUD"] = env["N"]
    for k, suffix in SECRET_SUFFIXES.items():
        if not env[k]:
            env[k] = env["N"] + suffix
        if not SECRET_NAME.match(env[k]):
            raise ValueError(f"gateway.env: {k} must be a Secret Manager secret name")
    if not env["MIN_INSTANCES"].isdigit() or int(env["MIN_INSTANCES"]) > int(
        env["MAX_INSTANCES"]
    ):
        raise ValueError(
            "gateway.env: MIN_INSTANCES must be an integer between 0 and MAX_INSTANCES"
        )
    if not MEMORY_RE.match(env["MEMORY"]):
        raise ValueError("gateway.env: MEMORY must look like 512Mi or 1Gi")
    limit = gomemlimit_bytes(env)
    need = (
        COPIES_PER_RESPONSE * int(env["CONCURRENCY"]) * int(env["MAX_RESPONSE_BYTES"])
        + MEMORY_HEADROOM
    )
    if need > limit:
        raise ValueError(
            f"gateway.env: {COPIES_PER_RESPONSE} x CONCURRENCY x MAX_RESPONSE_BYTES + 32 MiB = "
            f"{need >> 20} MiB exceeds GOMEMLIMIT {limit >> 20} MiB (80% of MEMORY {env['MEMORY']}); "
            "lower CONCURRENCY or MAX_RESPONSE_BYTES, or raise MEMORY"
        )
    if int(env["FILTER_SLOTS"]) > 16:
        raise ValueError("gateway.env: FILTER_SLOTS must be at most 16")
    # Dynamic grants: the property key names the Jira project entity property that
    # holds grant values; CLOUD_ID is the site the gateway scans.
    # 0 (no refresh) is refused: the gateway refuses every call once its table is
    # three refresh intervals (at least 3 minutes) old.
    r = env["GRANTS_REFRESH_SECONDS"]
    if not r.isdigit() or not 60 <= int(r) <= 3600:
        raise ValueError(
            "gateway.env: GRANTS_REFRESH_SECONDS must be between 60 and 3600"
        )
    if env["GRANTS_PROPERTY_KEY"]:
        if not CLOUD_ID.match(env["CLOUD_ID"]):
            raise ValueError(
                "gateway.env: CLOUD_ID is required when GRANTS_PROPERTY_KEY is set"
            )
        if execute and env["CLOUD_ID"] == PLACEHOLDER_CLOUD_ID:
            raise ValueError(
                f"CLOUD_ID is the placeholder {PLACEHOLDER_CLOUD_ID}; set CLOUD_ID=<your-site-cloud-id> in {name} to deploy"
            )
        if not GRANTS_PROPERTY_KEY_RE.match(env["GRANTS_PROPERTY_KEY"]):
            raise ValueError("gateway.env: GRANTS_PROPERTY_KEY must be a property key")
    elif env["CLOUD_ID"]:
        raise ValueError("gateway.env: CLOUD_ID is only used with GRANTS_PROPERTY_KEY")
    return env


def gomemlimit_bytes(env: dict) -> int:
    m = MEMORY_RE.match(env["MEMORY"])
    memory = int(m.group(1)) << (20 if m.group(2) == "Mi" else 30)
    return int(memory * GOMEMLIMIT_SHARE)


def no_duplicates(pairs):
    d = {}
    for k, v in pairs:
        if k in d:
            raise ValueError(f"duplicate key {k!r}")
        d[k] = v
    return d


def load_grants(path: Path) -> list:
    """Load and validate the static grants file.

    Several entries for one repository are merged (one level per project), so a
    repository may read one project and write another; entries that disagree about a
    repository's ids or that grant one project at two levels are refused.
    """
    grants = json.loads(path.read_text(), object_pairs_hook=no_duplicates)
    if not isinstance(grants, list) or not grants:
        raise ValueError(f"{path.name}: expected a non-empty JSON list of grants")
    merged: dict = {}  # repository → {ids, cloudId, levels: {project: level}}
    ids: dict = {}  # repository_id → repository
    for g in grants:
        if not isinstance(g, dict) or set(g) != GRANT_KEYS:
            raise ValueError(
                f"{path.name}: each grant needs exactly {sorted(GRANT_KEYS)}: {g!r}"
            )
        if not isinstance(g["repository"], str) or not REPO.match(g["repository"]):
            raise ValueError(f"{path.name}: {g['repository']!r} is not owner/name")
        for k in ("repository_id", "repository_owner_id"):
            if not isinstance(g[k], str) or not DIGITS.match(g[k]):
                raise ValueError(
                    f"{path.name}: {g['repository']}: {k} must be a quoted positive digit string without a leading zero"
                )
        if not isinstance(g["cloudId"], str) or not CLOUD_ID.match(g["cloudId"]):
            raise ValueError(
                f"{path.name}: {g['repository']}: cloudId is not a cloud id"
            )
        if g["level"] not in ("read", "write"):
            raise ValueError(
                f"{path.name}: {g['repository']}: level must be read or write"
            )
        projects = g["projects"]
        if (
            not isinstance(projects, list)
            or not projects
            or not all(isinstance(p, str) and PROJECT.match(p) for p in projects)
        ):
            raise ValueError(
                f"{path.name}: {g['repository']}: projects must be a non-empty list of project keys"
            )
        repo = g["repository"]
        prev = merged.get(repo)
        if prev is None:
            other = ids.get(g["repository_id"])
            if other is not None and other != repo:
                raise ValueError(
                    f"{path.name}: repository_id {g['repository_id']} is granted to both {other} and {repo}"
                )
            merged[repo] = {
                "repository_id": g["repository_id"],
                "repository_owner_id": g["repository_owner_id"],
                "cloudId": g["cloudId"],
                "levels": {p: g["level"] for p in projects},
            }
            ids[g["repository_id"]] = repo
            continue
        for k in ("repository_id", "repository_owner_id", "cloudId"):
            if prev[k] != g[k]:
                raise ValueError(
                    f"{path.name}: {repo}: {k} differs between entries for one repository"
                )
        for p in projects:
            if prev["levels"].get(p, g["level"]) != g["level"]:
                raise ValueError(
                    f"{path.name}: {repo}: project {p} is granted at both levels"
                )
            prev["levels"][p] = g["level"]
    # One entry per repository and level, sorted, so the rendered file is stable.
    out = []
    for repo in sorted(merged):
        m = merged[repo]
        for level in ("read", "write"):
            ps = sorted(p for p, lvl in m["levels"].items() if lvl == level)
            if ps:
                out.append(
                    {
                        "repository": repo,
                        "repository_id": m["repository_id"],
                        "repository_owner_id": m["repository_owner_id"],
                        "cloudId": m["cloudId"],
                        "level": level,
                        "projects": ps,
                    }
                )
    return out


def render(
    grants_path: Path, local: Path | None = None, project: str | None = None
) -> str:
    env = load_env(local=local, project=project)
    cfg = json.loads(
        (HERE / "config.tmpl.json").read_text(), object_pairs_hook=no_duplicates
    )
    cfg["issuer"] = env["ISSUER"]
    cfg["audience"] = env["AUD"]
    cfg["max_response_bytes"] = int(env["MAX_RESPONSE_BYTES"])
    cfg["filter_slots"] = int(env["FILTER_SLOTS"])
    if env["GRANTS_PROPERTY_KEY"]:
        # Dynamic grants: the gateway fetches the table from the Jira site's project
        # entity properties at startup (fail closed) and refreshes it; no static file.
        cfg["cloud_id"] = env["CLOUD_ID"]
        cfg["grants_property_key"] = env["GRANTS_PROPERTY_KEY"]
        cfg["grants_refresh_seconds"] = int(env["GRANTS_REFRESH_SECONDS"])
        cfg["grants"] = []
    else:
        cfg["grants"] = load_grants(grants_path)
    return json.dumps(cfg, indent=2, sort_keys=True) + "\n"


def verify_ids(grants_path: Path) -> None:
    bad = 0
    for g in load_grants(grants_path):
        try:
            out = subprocess.run(
                [
                    "gh",
                    "api",
                    f"repos/{g['repository']}",
                    "--jq",
                    "{full_name, id: (.id|tostring), owner_id: (.owner.id|tostring)}",
                ],
                check=True,
                capture_output=True,
                text=True,
            ).stdout
        except (subprocess.CalledProcessError, FileNotFoundError) as e:
            sys.exit(f"--verify-ids: gh api repos/{g['repository']} failed: {e}")
        got = json.loads(out)
        want = {
            "full_name": g["repository"],
            "id": g["repository_id"],
            "owner_id": g["repository_owner_id"],
        }
        if got != want:
            print(f"MISMATCH {g['repository']}: grants {want} != GitHub {got}")
            bad += 1
    if bad:
        sys.exit(1)
    print("all grant ids match GitHub")


def main(argv: list) -> None:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawTextHelpFormatter
    )
    ap.add_argument("--grants", default=str(HERE / "grants.json"))
    ap.add_argument("--verify-ids", action="store_true")
    ap.add_argument("--print-env", action="store_true")
    ap.add_argument("--print-gomemlimit", action="store_true")
    ap.add_argument(
        "--local",
        type=Path,
        help="the local settings file (default deploy/gateway.local.env, used if present)",
    )
    ap.add_argument("--project", help="the GCP project id; overrides P everywhere else")
    ap.add_argument(
        "--execute",
        action="store_true",
        help="the values are for a real deploy: refuse the placeholder project id and, with dynamic grants, cloud id",
    )
    args = ap.parse_args(argv)
    where = {"local": args.local, "project": args.project}
    try:
        if args.print_gomemlimit:
            print(f"{gomemlimit_bytes(load_env(args.execute, **where)) >> 20}MiB")
            return
        if args.print_env:
            for k, v in load_env(args.execute, **where).items():
                print(f"{k}={v}")
            return
        grants = Path(args.grants)
        if args.verify_ids:
            verify_ids(grants)
        text = render(grants, **where)
    except (ValueError, KeyError, TypeError, OSError) as e:
        sys.exit(str(e))
    out = HERE / "out"
    out.mkdir(exist_ok=True)
    (out / "config.json").write_text(text)
    print(f"wrote {out / 'config.json'}")


if __name__ == "__main__":
    main(sys.argv[1:])
