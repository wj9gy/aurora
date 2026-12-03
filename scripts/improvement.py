#!/usr/bin/env python3
"""Auditable improvement candidates with an append-only hash-chained event log.

The event ledger is authoritative; candidates.jsonl contains append-only projection
snapshots.  This module records runtime/tool release metadata and external patch
references only.  It never edits, applies, commits, or lands upstream source code.

Conventions intentionally follow aurora.py: UTC timestamps, UTF-8 JSON with
ensure_ascii=False, fsync before releasing the same-directory exclusive lock, and
errors are not silently swallowed.  Run ``python3 improvement.py --self-test``.
"""

from __future__ import annotations

import argparse
import builtins
import copy
import hashlib
import io
import json
import math
import os
import re
import stat
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import unquote

# Import the sibling lock without leaving __pycache__ in the skill directory.
sys.dont_write_bytecode = True
_SCRIPT_DIR = Path(__file__).resolve().parent
if str(_SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPT_DIR))
import filelock  # noqa: E402


STATES = (
    "observed",
    "reproduced",
    "proposed",
    "approved",
    "implementing",
    "shadow",
    "canary",
    "adopted",
    "rejected",
    "reverted",
)
TERMINAL_STATES = {"rejected", "reverted"}
REJECTABLE_STATES = {
    "observed",
    "reproduced",
    "proposed",
    "approved",
    "implementing",
    "shadow",
    "canary",
}
TARGET_LAYERS = {"runtime_policy", "tool_runtime", "core_source"}
ZERO_HASH = "0" * 64
HASH_RE = re.compile(r"^[0-9a-f]{64}$")
ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
UTC_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
MAX_JSON_BYTES = 1024 * 1024
MAX_DEPTH = 32
MAX_ITEMS = 10000

# event type -> (required current state, next state).  reject is handled separately.
TRANSITIONS = {
    "observe": (None, "observed"),
    "reproduce": ("observed", "reproduced"),
    "propose": ("reproduced", "proposed"),
    "approve": ("proposed", "approved"),
    "start_implementation": ("approved", "implementing"),
    "shadow": ("implementing", "shadow"),
    "canary": ("shadow", "canary"),
    "adopt": ("canary", "adopted"),
    "reject": (None, "rejected"),
    "revert": ("adopted", "reverted"),
}
EVENT_FIELDS = {
    "event_seq",
    "prev_hash",
    "event_type",
    "improvement_id",
    "actor",
    "timestamp",
    "from_state",
    "to_state",
    "payload",
    "event_hash",
}
OBSERVE_FIELDS = {
    "task_id",
    "episode",
    "launch",
    "title",
    "problem",
    "evidence",
    "target_layer",
    "policy_version",
    "source_fingerprint",
    "proposer",
}

_SECRET_PARTS = {
    "key",
    "token",
    "secret",
    "password",
    "passwd",
    "credential",
    "credentials",
    "authorization",
    "bearer",
    "cookie",
    "cookies",
    "session",
    "sessionid",
}
_SECRET_COMPACT = {
    "apikey",
    "accesskey",
    "privatekey",
    "secretkey",
    "authtoken",
    "accesstoken",
    "refreshtoken",
    "clientsecret",
    "jsessionid",
}


class ImprovementError(ValueError):
    """Invalid input or a forbidden improvement transition."""


class LedgerError(ImprovementError):
    """The append-only ledger or its projection failed integrity checks."""


def utc_now():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _canonical(obj):
    try:
        return json.dumps(
            obj,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
    except (TypeError, ValueError, UnicodeError) as exc:
        raise ImprovementError("value is not deterministically JSON serializable") from exc


def _ensure_size(obj):
    try:
        size = len(_canonical(obj).encode("utf-8"))
    except UnicodeError as exc:
        raise ImprovementError("value is not valid UTF-8") from exc
    if size > MAX_JSON_BYTES:
        raise ImprovementError("JSON record exceeds the 1 MiB limit")


def _secret_key(name):
    snake = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", name).lower()
    parts = {part for part in re.split(r"[^a-z0-9]+", snake) if part}
    compact = re.sub(r"[^a-z0-9]", "", snake)
    return bool(parts & _SECRET_PARTS or compact in _SECRET_COMPACT)


def _has_traversal(value):
    decoded = value
    for _ in range(2):
        decoded = unquote(decoded)
    return ".." in re.split(r"[\\/]", decoded)


_SECRET_VALUE_PATTERNS = tuple(re.compile(pattern, re.IGNORECASE) for pattern in (
    r"\b(?:api[_-]?key|access[_-]?token|refresh[_-]?token|auth[_-]?token|"
    r"password|passwd|client[_-]?secret|secret[_-]?key|jsessionid|sessionid)\s*[:=]",
    r"\b(?:authorization|proxy-authorization)\s*:\s*(?:bearer|basic)\s+\S+",
    r"\bcookie\s*:\s*\S+",
    r"\bbearer\s+[A-Za-z0-9._~+/-]+=*\s*$",
    r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b",
    r"-----BEGIN (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----",
    r"\bhttps?://[^\s/:@]+:[^\s/@]+@",
))


def _secret_value(value):
    return any(pattern.search(value) for pattern in _SECRET_VALUE_PATTERNS)


def _validate_string(value, name="string"):
    if not isinstance(value, str):
        raise ImprovementError("%s must be a string" % name)
    if "\x00" in value:
        raise ImprovementError("%s contains a NUL byte" % name)
    if _has_traversal(value):
        raise ImprovementError("%s contains path traversal" % name)
    if _secret_value(value):
        raise ImprovementError("%s contains a suspected secret or credential value" % name)


def _validate_json_value(value, depth=0):
    if depth > MAX_DEPTH:
        raise ImprovementError("JSON nesting is too deep")
    if value is None or isinstance(value, (bool, int)):
        return
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ImprovementError("non-finite numbers are not allowed")
        return
    if isinstance(value, str):
        _validate_string(value)
        return
    if isinstance(value, builtins.list):
        if len(value) > MAX_ITEMS:
            raise ImprovementError("JSON array is too large")
        for item in value:
            _validate_json_value(item, depth + 1)
        return
    if isinstance(value, dict):
        if len(value) > MAX_ITEMS:
            raise ImprovementError("JSON object is too large")
        for key, item in value.items():
            if not isinstance(key, str) or not key:
                raise ImprovementError("JSON object keys must be non-empty strings")
            if _secret_key(key):
                raise ImprovementError("suspected secret or credential field rejected")
            _validate_string(key, "JSON object key")
            _validate_json_value(item, depth + 1)
        return
    raise ImprovementError("value contains a non-JSON type")


def _text(value, name, max_len=4096):
    _validate_string(value, name)
    value = value.strip()
    if not value:
        raise ImprovementError("%s must not be empty" % name)
    if len(value) > max_len:
        raise ImprovementError("%s is too long" % name)
    return value


def _identifier(value):
    value = _text(value, "improvement_id", 128)
    if not ID_RE.fullmatch(value):
        raise ImprovementError("improvement_id has an unsafe format")
    return value


def _target_layer(value):
    if not isinstance(value, str) or value not in TARGET_LAYERS:
        raise ImprovementError("unknown target_layer")
    return value


def _evidence(value):
    _validate_json_value(value)
    if isinstance(value, str):
        items = [_text(value, "evidence", 200000)]
    elif isinstance(value, builtins.list) and value:
        items = copy.deepcopy(value)
        for item in items:
            if isinstance(item, str):
                if not item.strip():
                    raise ImprovementError("evidence entries must not be empty")
            elif not isinstance(item, dict) or not item:
                raise ImprovementError("evidence entries must be non-empty strings or objects")
    else:
        raise ImprovementError("evidence must not be empty")
    return items


def _content(value, name):
    _validate_json_value(value)
    if isinstance(value, str):
        return _text(value, name, 200000)
    if isinstance(value, (dict, builtins.list)) and value:
        return copy.deepcopy(value)
    raise ImprovementError("%s must be non-empty JSON content" % name)


def _reference(value, name):
    return _text(value, name, 2048)


def _optional_reference(value, name):
    if value is None:
        return None
    return _reference(value, name)


def _payload_keys(payload, required, optional=()):
    if not isinstance(payload, dict):
        raise ImprovementError("event payload must be an object")
    keys = set(payload)
    missing = set(required) - keys
    extra = keys - set(required) - set(optional)
    if missing or extra:
        raise ImprovementError("event payload has missing or unknown fields")


def _canary_plan(value):
    _validate_json_value(value)
    if not isinstance(value, dict) or not value:
        raise ImprovementError("canary_plan must be a non-empty object")
    plan = copy.deepcopy(value)

    sample_size = plan.get("sample_size")
    has_sample_size = "sample_size" in plan
    if has_sample_size:
        if isinstance(sample_size, bool) or not isinstance(sample_size, int) or sample_size <= 0:
            raise ImprovementError("canary sample_size must be a positive integer")
    if "samples" in plan:
        samples = plan["samples"]
        if not isinstance(samples, (builtins.list, dict)) or not samples:
            raise ImprovementError("canary samples must be a non-empty array or object")
        inferred_size = len(samples)
        if has_sample_size and sample_size != inferred_size:
            raise ImprovementError("canary sample_size does not match samples")
        sample_size = inferred_size
        plan["samples"] = samples
    if not has_sample_size and "samples" not in plan:
        raise ImprovementError("canary sample_size must be a positive integer")
    plan["sample_size"] = sample_size

    metrics = plan.get("metrics", plan.get("success_metrics"))
    if metrics is None:
        raise ImprovementError("canary_plan must include metrics")
    plan["metrics"] = _content(metrics, "canary metrics")

    rollback = plan.get(
        "rollback_conditions",
        plan.get("rollback_condition", plan.get("rollback")),
    )
    if rollback is None:
        raise ImprovementError("canary_plan must include rollback conditions")
    plan["rollback_conditions"] = _content(rollback, "canary rollback conditions")
    return plan


def _store_paths(root=None):
    try:
        repo = Path(root) if root is not None else Path(__file__).resolve().parents[3]
        repo = repo.expanduser().resolve()
    except (TypeError, ValueError, OSError) as exc:
        raise ImprovementError("invalid root path") from exc
    if not repo.is_dir():
        raise ImprovementError("improvement root must be an existing directory")
    data = repo / ".aurora" / "improvements"
    paths = {
        "repo": repo,
        "data": data,
        "events": data / "events.jsonl",
        "candidates": data / "candidates.jsonl",
        "head": data / "head.json",
        "lock": data / ".improvements.lock",
    }
    _check_store_paths(paths)
    return paths


def _check_store_paths(paths):
    repo = paths["repo"]
    for key in ("data", "events", "candidates", "head", "lock"):
        path = paths[key]
        if path.is_symlink() or path.resolve() != path:
            raise ImprovementError("improvement store must not use symlinks")
        try:
            path.resolve().relative_to(repo)
        except ValueError as exc:
            raise ImprovementError("improvement store path escapes root") from exc
        if not path.exists():
            continue
        info = path.stat()
        if key == "data":
            if not stat.S_ISDIR(info.st_mode):
                raise ImprovementError("improvement store data path is not a directory")
            continue
        if not stat.S_ISREG(info.st_mode):
            raise ImprovementError("improvement store file is not regular")
        if info.st_nlink != 1:
            raise ImprovementError("improvement store files must not be hard-linked")


@contextmanager
def _write_lock(paths):
    paths["data"].mkdir(parents=True, exist_ok=True)
    _check_store_paths(paths)
    try:
        handle = filelock.open_locked(paths["lock"], blocking=True)
    except filelock.LockBusy as exc:
        raise ImprovementError("improvement store lock is busy") from exc
    try:
        yield
    finally:
        filelock.release(handle)


def _no_duplicate_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ImprovementError("duplicate JSON object key")
        result[key] = value
    return result


def _reject_constant(_value):
    raise ImprovementError("non-finite JSON number")


def load_payload(path):
    """Load one strict JSON object from a user-supplied payload file."""
    try:
        source = Path(path)
        with source.open("rb") as handle:
            raw = handle.read(MAX_JSON_BYTES + 1)
    except (OSError, TypeError, ValueError) as exc:
        raise ImprovementError("unable to read improvement payload") from exc
    if len(raw) > MAX_JSON_BYTES:
        raise ImprovementError("improvement payload exceeds the 1 MiB limit")
    try:
        payload = json.loads(
            raw.decode("utf-8"),
            object_pairs_hook=_no_duplicate_object,
            parse_constant=_reject_constant,
        )
    except ImprovementError:
        raise
    except (UnicodeError, json.JSONDecodeError, ValueError) as exc:
        raise ImprovementError("improvement payload is not valid JSON") from exc
    if not isinstance(payload, dict):
        raise ImprovementError("improvement payload must be a JSON object")
    _validate_json_value(payload)
    _ensure_size(payload)
    return payload


def _read_jsonl(path, label):
    if not path.exists():
        return []
    if not path.is_file():
        raise LedgerError("%s is not a regular file" % label)
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise LedgerError("unable to read %s" % label) from exc
    if not raw:
        return []
    if not raw.endswith(b"\n"):
        raise LedgerError("%s has an incomplete final record" % label)
    records = []
    for line_no, line in enumerate(raw.splitlines(), 1):
        if not line.strip():
            raise LedgerError("%s has a blank record at line %d" % (label, line_no))
        try:
            value = json.loads(
                line.decode("utf-8"),
                object_pairs_hook=_no_duplicate_object,
                parse_constant=_reject_constant,
            )
        except ImprovementError:
            raise
        except (UnicodeError, json.JSONDecodeError, ValueError) as exc:
            raise LedgerError("%s has invalid JSON at line %d" % (label, line_no)) from exc
        if not isinstance(value, dict):
            raise LedgerError("%s records must be JSON objects" % label)
        try:
            _validate_json_value(value)
        except ImprovementError as exc:
            raise LedgerError("%s line %d failed input validation" % (label, line_no)) from exc
        records.append(value)
    return records


def _read_head(path):
    if not path.exists():
        return None
    if not path.is_file():
        raise LedgerError("ledger head anchor is not a regular file")
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise LedgerError("unable to read ledger head anchor") from exc
    if len(raw) > 4096:
        raise LedgerError("ledger head anchor is too large")
    try:
        value = json.loads(
            raw.decode("utf-8"),
            object_pairs_hook=_no_duplicate_object,
            parse_constant=_reject_constant,
        )
    except ImprovementError:
        raise
    except (UnicodeError, json.JSONDecodeError, ValueError) as exc:
        raise LedgerError("ledger head anchor is invalid JSON") from exc
    if not isinstance(value, dict) or set(value) != {"event_count", "head_hash", "updated_at"}:
        raise LedgerError("ledger head anchor has missing or unknown fields")
    count = value["event_count"]
    if isinstance(count, bool) or not isinstance(count, int) or count < 0:
        raise LedgerError("ledger head anchor event_count is invalid")
    if not isinstance(value["head_hash"], str) or not HASH_RE.fullmatch(value["head_hash"]):
        raise LedgerError("ledger head anchor hash is invalid")
    if not isinstance(value["updated_at"], str) or not UTC_RE.fullmatch(value["updated_at"]):
        raise LedgerError("ledger head anchor timestamp is invalid")
    return value


def _verify_head_anchor(events, anchor):
    if anchor is None:
        if events:
            raise LedgerError("ledger head anchor is missing")
        return
    count = anchor["event_count"]
    if count > len(events):
        raise LedgerError("ledger is truncated before its head anchor")
    if count == 0:
        if anchor["head_hash"] != ZERO_HASH:
            raise LedgerError("empty ledger head anchor hash is invalid")
        return
    if events[count - 1]["event_hash"] != anchor["head_hash"]:
        raise LedgerError("ledger head anchor does not match the event chain")


def _write_head(paths, event_count, head_hash):
    record = {
        "event_count": event_count,
        "head_hash": head_hash,
        "updated_at": utc_now(),
    }
    _ensure_size(record)
    payload = (_canonical(record) + "\n").encode("utf-8")
    fd, temporary = tempfile.mkstemp(prefix=".head-", dir=str(paths["data"]))
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, paths["head"])
        directory_fd = os.open(str(paths["data"]), os.O_RDONLY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    except OSError as exc:
        raise ImprovementError("unable to update improvement ledger head anchor") from exc
    finally:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass


def _event_hash(event):
    body = {key: value for key, value in event.items() if key != "event_hash"}
    return hashlib.sha256(_canonical(body).encode("utf-8")).hexdigest()


def _verify_event(event, expected_seq, expected_prev):
    if set(event) != EVENT_FIELDS:
        raise LedgerError("event has missing or unknown fields")
    if isinstance(event["event_seq"], bool) or event["event_seq"] != expected_seq:
        raise LedgerError("event_seq is not contiguous")
    if event["prev_hash"] != expected_prev:
        raise LedgerError("prev_hash does not match the preceding event")
    if not isinstance(event["event_hash"], str) or not HASH_RE.fullmatch(event["event_hash"]):
        raise LedgerError("event_hash has an invalid format")
    if event["event_hash"] != _event_hash(event):
        raise LedgerError("event_hash mismatch")
    if event["event_type"] not in TRANSITIONS:
        raise LedgerError("unknown event type")
    try:
        _identifier(event["improvement_id"])
        _text(event["actor"], "actor", 256)
    except ImprovementError as exc:
        raise LedgerError("event identity is invalid") from exc
    if not isinstance(event["timestamp"], str) or not UTC_RE.fullmatch(event["timestamp"]):
        raise LedgerError("event timestamp is invalid")
    if event["from_state"] is not None and event["from_state"] not in STATES:
        raise LedgerError("unknown from_state")
    if event["to_state"] not in STATES:
        raise LedgerError("unknown to_state")
    if not isinstance(event["payload"], dict):
        raise LedgerError("event payload must be an object")
    _ensure_size(event)


def _project_event(candidates, event):
    event_type = event["event_type"]
    improvement_id = event["improvement_id"]
    payload = event["payload"]
    expected_from, expected_to = TRANSITIONS[event_type]

    if event_type == "observe":
        if improvement_id in candidates:
            raise ImprovementError("duplicate improvement_id")
        _payload_keys(payload, OBSERVE_FIELDS)
        if payload["proposer"] != event["actor"]:
            raise ImprovementError("observe actor must equal proposer")
        target_layer = _target_layer(payload["target_layer"])
        candidate = {
            "improvement_id": improvement_id,
            "task_id": _text(payload["task_id"], "task_id", 256),
            "episode": _text(payload["episode"], "episode", 256),
            "launch": _text(payload["launch"], "launch", 256),
            "title": _text(payload["title"], "title", 500),
            "problem": _text(payload["problem"], "problem", 100000),
            "evidence": _evidence(payload["evidence"]),
            "proposal": None,
            "target_layer": target_layer,
            "policy_version": _text(payload["policy_version"], "policy_version", 256),
            "source_fingerprint": _text(
                payload["source_fingerprint"], "source_fingerprint", 256
            ),
            "proposer": _text(payload["proposer"], "proposer", 256),
            "state": "observed",
            "created_at": event["timestamp"],
            "updated_at": event["timestamp"],
            "implementation_boundary": (
                "external_patch_only"
                if target_layer == "core_source"
                else "runtime_metadata_only"
            ),
        }
        return candidate

    if improvement_id not in candidates:
        raise ImprovementError("unknown improvement_id")
    current = candidates[improvement_id]
    if current["state"] in TERMINAL_STATES:
        raise ImprovementError("candidate is terminal")
    if event_type == "reject":
        if current["state"] not in REJECTABLE_STATES:
            raise ImprovementError("candidate cannot be rejected from this state")
    elif current["state"] != expected_from:
        raise ImprovementError(
            "illegal transition: %s -> %s" % (current["state"], expected_to)
        )
    if event["from_state"] != current["state"] or event["to_state"] != expected_to:
        raise ImprovementError("event states do not match the candidate projection")

    updated = copy.deepcopy(current)
    updated["state"] = expected_to
    updated["updated_at"] = event["timestamp"]

    if event_type == "reproduce":
        _payload_keys(payload, {"evidence"})
        updated["reproduction_evidence"] = _evidence(payload["evidence"])
    elif event_type == "propose":
        _payload_keys(payload, {"proposal"})
        updated["proposal"] = _content(payload["proposal"], "proposal")
    elif event_type == "approve":
        _payload_keys(payload, {"host_signature_ref", "approved_by"})
        approved_by = _text(payload["approved_by"], "approved_by", 256)
        if approved_by != event["actor"]:
            raise ImprovementError("approval actor must equal approved_by")
        if approved_by != "host":
            raise ImprovementError("approval actor must be host")
        if approved_by == current["proposer"]:
            raise ImprovementError("self-approval is forbidden")
        updated["approval"] = {
            "host_signature_ref": _reference(
                payload["host_signature_ref"], "host_signature_ref"
            ),
            "approved_by": approved_by,
            "approved_at": event["timestamp"],
        }
    elif event_type == "start_implementation":
        _payload_keys(
            payload,
            set(),
            {"implementation_ref", "external_patch_ref"},
        )
        implementation_ref = _optional_reference(
            payload.get("implementation_ref"), "implementation_ref"
        )
        external_patch_ref = _optional_reference(
            payload.get("external_patch_ref"), "external_patch_ref"
        )
        implementation = {"started_at": event["timestamp"], "actor": event["actor"]}
        if current["target_layer"] == "core_source":
            if implementation_ref is not None:
                raise ImprovementError("core_source does not accept implementation_ref")
            if external_patch_ref is None:
                raise ImprovementError("core_source requires an external_patch_ref")
            implementation["external_patch_ref"] = external_patch_ref
        else:
            if external_patch_ref is not None:
                raise ImprovementError("external_patch_ref is only valid for core_source")
            if implementation_ref is not None:
                implementation["implementation_ref"] = implementation_ref
        updated["implementation"] = implementation
    elif event_type == "shadow":
        _payload_keys(payload, {"shadow_report"})
        updated["shadow_report"] = {
            "report": _content(payload["shadow_report"], "shadow_report"),
            "actor": event["actor"],
            "recorded_at": event["timestamp"],
        }
    elif event_type == "canary":
        _payload_keys(payload, {"canary_plan"})
        updated["canary_plan"] = {
            "plan": _canary_plan(payload["canary_plan"]),
            "actor": event["actor"],
            "recorded_at": event["timestamp"],
        }
    elif event_type == "adopt":
        _payload_keys(
            payload,
            {"result", "evidence", "host_signature_ref", "approved_by"},
            {"release_policy_version", "external_patch_ref"},
        )
        approved_by = _text(payload["approved_by"], "approved_by", 256)
        if approved_by != event["actor"] or approved_by != "host":
            raise ImprovementError("adoption actor must be host")
        if approved_by == current["proposer"]:
            raise ImprovementError("self-approval is forbidden")
        result = _content(payload["result"], "result")
        evidence = _evidence(payload["evidence"])
        release_policy_version = _optional_reference(
            payload.get("release_policy_version"), "release_policy_version"
        )
        external_patch_ref = _optional_reference(
            payload.get("external_patch_ref"), "external_patch_ref"
        )
        adoption = {
            "result": result,
            "evidence": evidence,
            "host_signature_ref": _reference(
                payload["host_signature_ref"], "host_signature_ref"
            ),
            "approved_by": approved_by,
            "actor": event["actor"],
            "adopted_at": event["timestamp"],
        }
        if current["target_layer"] == "core_source":
            if release_policy_version is not None:
                raise ImprovementError(
                    "core_source adoption cannot record a release policy version"
                )
            if external_patch_ref is None:
                raise ImprovementError("core_source adoption requires external_patch_ref")
            implemented_ref = current.get("implementation", {}).get("external_patch_ref")
            if implemented_ref != external_patch_ref:
                raise ImprovementError("external_patch_ref differs from implementation")
            adoption["external_patch_ref"] = external_patch_ref
        else:
            if external_patch_ref is not None:
                raise ImprovementError("external_patch_ref is only valid for core_source")
            if release_policy_version is not None:
                adoption["release_policy_version"] = release_policy_version
        updated["adoption"] = adoption
    elif event_type == "reject":
        _payload_keys(payload, {"reason"})
        updated["rejection"] = {
            "reason": _text(payload["reason"], "reason", 100000),
            "actor": event["actor"],
            "rejected_at": event["timestamp"],
        }
    elif event_type == "revert":
        _payload_keys(payload, {"reason"}, {"evidence"})
        reversion = {
            "reason": _text(payload["reason"], "reason", 100000),
            "actor": event["actor"],
            "reverted_at": event["timestamp"],
        }
        if "evidence" in payload:
            reversion["evidence"] = _evidence(payload["evidence"])
        updated["reversion"] = reversion
    else:  # Defensive: TRANSITIONS and branches must stay in sync.
        raise ImprovementError("unsupported event type")
    return updated


def _replay(events):
    candidates = {}
    history = []
    previous_hash = ZERO_HASH
    for index, event in enumerate(events, 1):
        _verify_event(event, index, previous_hash)
        try:
            candidate = _project_event(candidates, event)
        except ImprovementError as exc:
            raise LedgerError("event %d failed projection: %s" % (index, exc)) from exc
        candidates[event["improvement_id"]] = candidate
        history.append(
            {
                "event_seq": event["event_seq"],
                "event_hash": event["event_hash"],
                "candidate": copy.deepcopy(candidate),
            }
        )
        previous_hash = event["event_hash"]
    return candidates, history, previous_hash


def _load(paths):
    events = _read_jsonl(paths["events"], "events ledger")
    snapshots = _read_jsonl(paths["candidates"], "candidates projection")
    anchor = _read_head(paths["head"])
    if snapshots and not events:
        raise LedgerError("candidates projection exists without an event ledger")
    candidates, history, head_hash = _replay(events)
    _verify_head_anchor(events, anchor)
    if len(snapshots) > len(history):
        raise LedgerError("candidates projection has extra records")
    for index, snapshot in enumerate(snapshots):
        if _canonical(snapshot) != _canonical(history[index]):
            raise LedgerError("candidates projection mismatch at record %d" % (index + 1))
    return events, candidates, history, head_hash, len(snapshots), anchor


def _append_jsonl(path, record):
    _ensure_size(record)
    payload = (_canonical(record) + "\n").encode("utf-8")
    flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    try:
        before = path.stat() if path.exists() else None
        if before is not None and (not stat.S_ISREG(before.st_mode) or before.st_nlink != 1):
            raise ImprovementError("improvement ledger files must be regular and not hard-linked")
        fd = os.open(str(path), flags, 0o644)
        try:
            opened = os.fstat(fd)
            if not stat.S_ISREG(opened.st_mode) or opened.st_nlink != 1:
                raise ImprovementError("improvement ledger files must be regular and not hard-linked")
            if before is not None and (opened.st_dev, opened.st_ino) != (before.st_dev, before.st_ino):
                raise ImprovementError("improvement ledger file changed while opening")
            view = memoryview(payload)
            while view:
                written = os.write(fd, view)
                if written <= 0:
                    raise OSError("short write")
                view = view[written:]
            os.fsync(fd)
        finally:
            os.close(fd)
    except ImprovementError:
        raise
    except OSError as exc:
        raise ImprovementError("unable to append improvement ledger") from exc


def _repair_projection(paths, history, loaded_count):
    for snapshot in history[loaded_count:]:
        _append_jsonl(paths["candidates"], snapshot)


def _mutate(root, improvement_id, event_type, actor, payload):
    improvement_id = _identifier(improvement_id)
    actor = _text(actor, "actor", 256)
    _validate_json_value(payload)
    paths = _store_paths(root)
    with _write_lock(paths):
        events, candidates, history, head_hash, loaded_count, anchor = _load(paths)
        event = {
            "event_seq": len(events) + 1,
            "prev_hash": head_hash,
            "event_type": event_type,
            "improvement_id": improvement_id,
            "actor": actor,
            "timestamp": utc_now(),
            "from_state": None if event_type == "observe" else candidates[improvement_id]["state"]
            if improvement_id in candidates
            else None,
            "to_state": TRANSITIONS[event_type][1],
            "payload": copy.deepcopy(payload),
        }
        # Replay validates the whole JSONL record, including its envelope.
        _validate_json_value(event)
        event["event_hash"] = _event_hash(event)
        _verify_event(event, len(events) + 1, head_hash)
        try:
            candidate = _project_event(candidates, event)
        except ImprovementError as exc:
            raise ImprovementError(str(exc)) from exc
        projection = {
            "event_seq": event["event_seq"],
            "event_hash": event["event_hash"],
            "candidate": candidate,
        }
        # Check the exact record before touching any of the three ledger files.
        _validate_json_value(projection)
        _ensure_size(projection)
        if anchor is None:
            # _load only permits a missing anchor on an empty store. Save its
            # starting point so a fully written first event can be replayed.
            _write_head(paths, 0, ZERO_HASH)
        _repair_projection(paths, history, loaded_count)
        _append_jsonl(paths["events"], event)
        _append_jsonl(paths["candidates"], projection)
        _write_head(paths, len(events) + 1, event["event_hash"])
        return copy.deepcopy(candidate)


def observe(
    improvement_id,
    task_id,
    episode,
    launch,
    title,
    problem,
    evidence,
    target_layer,
    policy_version,
    source_fingerprint,
    proposer,
    root=None,
):
    """Create an observed candidate; all source identity fields are required."""
    payload = {
        "task_id": task_id,
        "episode": episode,
        "launch": launch,
        "title": title,
        "problem": problem,
        "evidence": evidence,
        "target_layer": target_layer,
        "policy_version": policy_version,
        "source_fingerprint": source_fingerprint,
        "proposer": proposer,
    }
    return _mutate(root, improvement_id, "observe", proposer, payload)


def reproduce(improvement_id, evidence, actor, root=None):
    return _mutate(
        root,
        improvement_id,
        "reproduce",
        actor,
        {"evidence": evidence},
    )


def propose(improvement_id, proposal, actor, root=None):
    return _mutate(
        root,
        improvement_id,
        "propose",
        actor,
        {"proposal": proposal},
    )


def _require_host_confirmation(improvement_id, root, verb):
    improvement_id = _identifier(improvement_id)
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        raise ImprovementError("宿主批准／采纳必须来自交互终端；非交互执行不能代替宿主签字")
    pending = get(improvement_id, root=root)
    if pending is None:
        raise ImprovementError("unknown improvement_id: %s" % improvement_id)
    print("待宿主确认改进：{}｜{}｜{}".format(
        pending["improvement_id"], pending["target_layer"], pending["title"]), file=sys.stderr)
    print("来源指纹：{}｜当前状态：{}".format(
        pending["source_fingerprint"], pending["state"]), file=sys.stderr)
    print("宿主确认：输入 %s %s 以签字：" % (verb, improvement_id),
          end="", file=sys.stderr, flush=True)
    confirmation = sys.stdin.readline().strip()
    if confirmation != "%s %s" % (verb, improvement_id):
        raise ImprovementError("host approval requires explicit interactive confirmation")


def approve(improvement_id, host_signature_ref, approved_by, root=None):
    if approved_by != "host":
        raise ImprovementError("approval actor must be host")
    _require_host_confirmation(improvement_id, root, "APPROVE")
    return _mutate(
        root,
        improvement_id,
        "approve",
        approved_by,
        {"host_signature_ref": host_signature_ref, "approved_by": approved_by},
    )


def start_implementation(
    improvement_id,
    actor,
    root=None,
    *,
    implementation_ref=None,
    external_patch_ref=None,
):
    payload = {}
    if implementation_ref is not None:
        payload["implementation_ref"] = implementation_ref
    if external_patch_ref is not None:
        payload["external_patch_ref"] = external_patch_ref
    return _mutate(root, improvement_id, "start_implementation", actor, payload)


def shadow(improvement_id, shadow_report, actor, root=None):
    return _mutate(
        root,
        improvement_id,
        "shadow",
        actor,
        {"shadow_report": shadow_report},
    )


def canary(improvement_id, canary_plan, actor, root=None):
    return _mutate(
        root,
        improvement_id,
        "canary",
        actor,
        {"canary_plan": canary_plan},
    )


def adopt(
    improvement_id,
    result,
    evidence,
    actor,
    root=None,
    *,
    host_signature_ref=None,
    release_policy_version=None,
    external_patch_ref=None,
):
    if actor != "host":
        raise ImprovementError("adoption actor must be host")
    if host_signature_ref is None:
        raise ImprovementError("adoption requires host_signature_ref")
    _require_host_confirmation(improvement_id, root, "ADOPT")
    payload = {
        "result": result,
        "evidence": evidence,
        "host_signature_ref": host_signature_ref,
        "approved_by": "host",
    }
    if release_policy_version is not None:
        payload["release_policy_version"] = release_policy_version
    if external_patch_ref is not None:
        payload["external_patch_ref"] = external_patch_ref
    return _mutate(root, improvement_id, "adopt", actor, payload)


def reject(improvement_id, reason, actor, root=None):
    return _mutate(root, improvement_id, "reject", actor, {"reason": reason})


def revert(improvement_id, reason, actor, root=None, *, evidence=None):
    payload = {"reason": reason}
    if evidence is not None:
        payload["evidence"] = evidence
    return _mutate(root, improvement_id, "revert", actor, payload)


def transition(improvement_id, event_type, actor, payload, root=None):
    """Append one validated lifecycle event without interpreting its payload."""
    if event_type not in TRANSITIONS:
        raise ImprovementError("unknown improvement event type")
    if event_type in {"approve", "adopt"}:
        raise ImprovementError("host-gated events must use approve() or adopt()")
    return _mutate(root, improvement_id, event_type, actor, payload)


def list_candidates(root=None, state=None, target_layer=None):
    """Return event-projected candidates without creating or changing any file."""
    if state is not None and (not isinstance(state, str) or state not in STATES):
        raise ImprovementError("unknown state")
    if target_layer is not None:
        _target_layer(target_layer)
    _events, candidates, _history, _head, _loaded, _anchor = _load(_store_paths(root))
    values = [
        candidate
        for candidate in candidates.values()
        if (state is None or candidate["state"] == state)
        and (target_layer is None or candidate["target_layer"] == target_layer)
    ]
    return copy.deepcopy(sorted(values, key=lambda item: item["improvement_id"]))


# Public API uses the requested name while internal code keeps the builtin unambiguous.
list = list_candidates


def get(improvement_id, root=None):
    """Return one event-projected candidate, or None when it does not exist."""
    improvement_id = _identifier(improvement_id)
    _events, candidates, _history, _head, _loaded, _anchor = _load(_store_paths(root))
    return copy.deepcopy(candidates.get(improvement_id))


def replay_verify(root=None):
    """Read-only hash-chain and projection verification; never repairs files."""
    try:
        paths = _store_paths(root)
        events, candidates, _history, head_hash, loaded_count, anchor = _load(paths)
    except ImprovementError as exc:
        return {"ok": False, "error": str(exc)}
    projection_synced = loaded_count == len(events)
    anchor_count = anchor["event_count"] if anchor is not None else 0
    head_synced = anchor is not None and anchor_count == len(events)
    if not events and anchor is None:
        head_synced = True
    report = {
        "ok": projection_synced and head_synced,
        "event_count": len(events),
        "candidate_count": len(candidates),
        "projection_records": loaded_count,
        "candidates_synced": projection_synced,
        "head_anchor_event_count": anchor_count,
        "head_anchor_synced": head_synced,
        "head_hash": head_hash,
    }
    if not projection_synced:
        report["error"] = "candidates projection is incomplete"
    elif not head_synced:
        report["error"] = "ledger head anchor is incomplete"
    return report


@contextmanager
def _raises(error_type, contains=None):
    try:
        yield
    except error_type as exc:
        if contains is not None and contains not in str(exc):
            raise AssertionError("unexpected error message: %s" % exc) from exc
    else:
        raise AssertionError("expected %s" % error_type.__name__)


class _TTYStringIO(io.StringIO):
    def isatty(self):
        return True


@contextmanager
def _host_response(improvement_id, verb):
    previous = sys.stdin, sys.stdout, sys.stderr
    sys.stdin = _TTYStringIO("%s %s\n" % (verb, improvement_id))
    sys.stdout = _TTYStringIO()
    sys.stderr = _TTYStringIO()
    try:
        yield
    finally:
        sys.stdin, sys.stdout, sys.stderr = previous


@contextmanager
def _non_interactive():
    previous = sys.stdin, sys.stdout, sys.stderr
    sys.stdin = io.StringIO("")
    sys.stdout = io.StringIO("")
    sys.stderr = io.StringIO("")
    try:
        yield
    finally:
        sys.stdin, sys.stdout, sys.stderr = previous


def _host_approve(improvement_id, signature_ref, root):
    with _host_response(improvement_id, "APPROVE"):
        return approve(improvement_id, signature_ref, "host", root=root)


def _host_adopt(improvement_id, result, evidence, root, **kwargs):
    with _host_response(improvement_id, "ADOPT"):
        return adopt(
            improvement_id,
            result,
            evidence,
            "host",
            root=root,
            host_signature_ref=kwargs.pop("host_signature_ref", "host-signature://adoption/001"),
            **kwargs,
        )


def _base_candidate(improvement_id, target_layer="runtime_policy", proposer="agent-a"):
    return {
        "improvement_id": improvement_id,
        "task_id": "task-001",
        "episode": "episode-001",
        "launch": "launch-001",
        "title": "Reduce retry amplification",
        "problem": "Repeated transient failures amplify retry traffic.",
        "evidence": [{"kind": "metric", "path": "evidence/retries.json", "value": 17}],
        "target_layer": target_layer,
        "policy_version": "policy-1",
        "source_fingerprint": "a" * 64,
        "proposer": proposer,
    }


def _to_proposed(root, improvement_id, target_layer="runtime_policy"):
    candidate = observe(root=root, **_base_candidate(improvement_id, target_layer))
    candidate = reproduce(
        improvement_id,
        [{"kind": "reproduction", "path": "evidence/reproduce.json"}],
        "agent-b",
        root=root,
    )
    return propose(
        improvement_id,
        {"summary": "Bound retries", "steps": ["measure", "limit", "verify"]},
        "agent-a",
        root=root,
    )


def _to_canary(root, improvement_id, target_layer="runtime_policy"):
    candidate = _to_proposed(root, improvement_id, target_layer)
    candidate = _host_approve(
        improvement_id, "host-signature://approval/001", root)
    refs = {"external_patch_ref": "patches/core-fix.diff"} if target_layer == "core_source" else {
        "implementation_ref": "implementation/runtime-001.json"
    }
    candidate = start_implementation(improvement_id, "agent-b", root=root, **refs)
    candidate = shadow(
        improvement_id,
        {"path": "reports/shadow.json", "result": "pass", "samples": 100},
        "agent-b",
        root=root,
    )
    return canary(
        improvement_id,
        {
            "sample_size": 25,
            "metrics": {"error_rate": 0.01},
            "rollback_conditions": ["error_rate > 0.05"],
        },
        "release-bot",
        root=root,
    )


def _self_test():
    checks = []

    with tempfile.TemporaryDirectory(prefix="aurora-improvement-full-") as tmp:
        root = Path(tmp)
        candidate = observe(root=root, **_base_candidate("imp-runtime-001"))
        assert candidate["state"] == "observed"
        candidate = reproduce(
            "imp-runtime-001", ["reproduced with fixture"], "agent-b", root=root
        )
        assert candidate["state"] == "reproduced"
        candidate = propose(
            "imp-runtime-001", "Add bounded retry policy", "agent-a", root=root
        )
        candidate = _host_approve(
            "imp-runtime-001", "host-signature://approval/001", root)
        candidate = start_implementation(
            "imp-runtime-001",
            "agent-b",
            root=root,
            implementation_ref="implementation/runtime-001.json",
        )
        candidate = shadow(
            "imp-runtime-001", {"result": "pass", "samples": 100}, "agent-b", root=root
        )
        candidate = canary(
            "imp-runtime-001",
            {
                "sample_size": 25,
                "metrics": {"error_rate": 0.01},
                "rollback_conditions": ["error_rate > 0.05"],
            },
            "release-bot",
            root=root,
        )
        candidate = _host_adopt(
            "imp-runtime-001",
            {"result": "pass"},
            ["evidence/canary-result.json"],
            root,
            host_signature_ref="host-signature://adoption/runtime-001",
            release_policy_version="policy-2",
        )
        assert candidate["state"] == "adopted"
        assert candidate["adoption"]["release_policy_version"] == "policy-2"
        candidate = revert(
            "imp-runtime-001",
            "Canary regression observed",
            "release-bot",
            root=root,
            evidence=["evidence/rollback.json"],
        )
        assert candidate["state"] == "reverted"
        assert get("imp-runtime-001", root=root)["state"] == "reverted"
        assert len(list(root=root)) == 1
        verified = replay_verify(root=root)
        assert verified["ok"] is True and verified["head_anchor_synced"] is True
        checks.append("full_chain_and_revert")

    with tempfile.TemporaryDirectory(prefix="aurora-improvement-jump-") as tmp:
        root = Path(tmp)
        observe(root=root, **_base_candidate("imp-jump-001"))
        with _raises(ImprovementError, "illegal transition"):
            propose("imp-jump-001", "skip reproduction", "agent-a", root=root)
        assert get("imp-jump-001", root=root)["state"] == "observed"
        assert replay_verify(root=root)["event_count"] == 1
        checks.append("skip_rejected")

    with tempfile.TemporaryDirectory(prefix="aurora-improvement-self-") as tmp:
        root = Path(tmp)
        _to_proposed(root, "imp-self-001")
        with _raises(ImprovementError, "approval actor must be host"):
            approve(
                "imp-self-001", "host-signature://approval/002", "agent-a", root=root
            )
        with _non_interactive(), _raises(ImprovementError, "交互终端"):
            approve(
                "imp-self-001", "host-signature://approval/002", "host", root=root
            )
        assert get("imp-self-001", root=root)["state"] == "proposed"
        observe(root=root, **_base_candidate("imp-host-self-001", proposer="host"))
        reproduce("imp-host-self-001", ["reproduced"], "agent-b", root=root)
        propose("imp-host-self-001", "host proposal", "host", root=root)
        with _host_response("imp-host-self-001", "APPROVE"), _raises(
                ImprovementError, "self-approval"):
            approve(
                "imp-host-self-001", "host-signature://approval/003", "host", root=root
            )
        assert get("imp-host-self-001", root=root)["state"] == "proposed"
        checks.append("self_approval_rejected")

    with tempfile.TemporaryDirectory(prefix="aurora-improvement-tamper-") as tmp:
        root = Path(tmp)
        observe(root=root, **_base_candidate("imp-tamper-001"))
        events_path = root / ".aurora" / "improvements" / "events.jsonl"
        event = json.loads(events_path.read_text(encoding="utf-8").splitlines()[0])
        event["payload"]["title"] = "tampered title"
        events_path.write_text(_canonical(event) + "\n", encoding="utf-8")
        report = replay_verify(root=root)
        assert report["ok"] is False
        assert "event_hash mismatch" in report["error"]
        checks.append("hash_tamper_detected")

    with tempfile.TemporaryDirectory(prefix="aurora-improvement-core-") as tmp:
        root = Path(tmp)
        upstream = root / "upstream.py"
        upstream.write_text("SENTINEL = 'unchanged'\n", encoding="utf-8")
        before = upstream.read_bytes()
        _to_proposed(root, "imp-core-ref-001", "core_source")
        _host_approve(
            "imp-core-ref-001", "host-signature://approval/core-ref", root)
        with _raises(ImprovementError, "does not accept implementation_ref"):
            start_implementation(
                "imp-core-ref-001", "agent-b", root=root,
                implementation_ref="implementation/forbidden.json",
                external_patch_ref="patches/core-fix.diff",
            )
        assert get("imp-core-ref-001", root=root)["state"] == "approved"
        candidate = _to_canary(root, "imp-core-001", "core_source")
        assert candidate["implementation_boundary"] == "external_patch_only"
        with _raises(ImprovementError, "requires external_patch_ref"):
            _host_adopt(
                "imp-core-001",
                "pass",
                ["evidence/core-result.json"],
                root,
            )
        with _raises(ImprovementError, "cannot record a release policy version"):
            _host_adopt(
                "imp-core-001",
                "pass",
                ["evidence/core-result.json"],
                root,
                release_policy_version="policy-2",
                external_patch_ref="patches/core-fix.diff",
            )
        candidate = _host_adopt(
            "imp-core-001",
            "pass",
            ["evidence/core-result.json"],
            root,
            external_patch_ref="patches/core-fix.diff",
        )
        assert candidate["state"] == "adopted"
        assert candidate["adoption"]["external_patch_ref"] == "patches/core-fix.diff"
        assert "release_policy_version" not in candidate["adoption"]
        with _raises(ImprovementError, "cannot be rejected"):
            reject("imp-core-001", "too late", "host", root=root)
        assert upstream.read_bytes() == before
        assert replay_verify(root=root)["ok"] is True
        checks.append("core_source_external_patch_only")

    with tempfile.TemporaryDirectory(prefix="aurora-improvement-input-") as tmp:
        root = Path(tmp)
        bad = _base_candidate("../escape")
        with _raises(ImprovementError):
            observe(root=root, **bad)
        bad = _base_candidate("imp-empty-title")
        bad["title"] = "   "
        with _raises(ImprovementError, "title"):
            observe(root=root, **bad)
        bad = _base_candidate("imp-no-evidence")
        bad["evidence"] = []
        with _raises(ImprovementError, "evidence"):
            observe(root=root, **bad)
        bad = _base_candidate("imp-secret")
        bad["evidence"] = [{"path": "evidence/x.json", "api_key": "not-recorded"}]
        with _raises(ImprovementError, "secret"):
            observe(root=root, **bad)
        bad = _base_candidate("imp-cookie")
        bad["evidence"] = [{"cookie": "session=not-recorded"}]
        with _raises(ImprovementError, "secret"):
            observe(root=root, **bad)
        bad = _base_candidate("imp-jsessionid")
        bad["evidence"] = [{"JSESSIONID": "not-recorded"}]
        with _raises(ImprovementError, "secret"):
            observe(root=root, **bad)
        for _index, _secret_text in enumerate((
            "JSESSIONID=not-recorded",
            "Authorization: Bearer not-recorded",
            "Cookie: session=not-recorded",
            "GET / HTTP/1.1\nCookie: session=not-recorded",
            "-----BEGIN PRIVATE KEY-----\nnot-recorded\n-----END PRIVATE KEY-----",
        )):
            bad = _base_candidate("imp-secret-value-%d" % _index)
            bad["evidence"] = [{"path": "evidence/x.json", "note": _secret_text}]
            with _raises(ImprovementError, "secret"):
                observe(root=root, **bad)
        bad = _base_candidate("imp-traversal")
        bad["evidence"] = [{"path": "../outside.json"}]
        with _raises(ImprovementError, "traversal"):
            observe(root=root, **bad)
        observe(root=root, **_base_candidate("imp-duplicate"))
        with _raises(ImprovementError, "duplicate"):
            observe(root=root, **_base_candidate("imp-duplicate"))
        with _raises(ImprovementError, "unknown state"):
            list(root=root, state="unknown")
        assert _canonical({"b": 1, "a": 2}) == _canonical({"a": 2, "b": 1})
        assert replay_verify(root=root)["ok"] is True
        checks.append("input_boundaries_and_determinism")

    with tempfile.TemporaryDirectory(prefix="aurora-improvement-payload-") as tmp:
        root = Path(tmp)
        payload_path = root / "payload.json"
        payload_path.write_text('{"evidence":["reproduced"]}', encoding="utf-8")
        payload = load_payload(payload_path)
        assert payload == {"evidence": ["reproduced"]}
        payload_path.write_text('{"evidence":["a"],"evidence":["b"]}', encoding="utf-8")
        with _raises(ImprovementError, "duplicate JSON object key"):
            load_payload(payload_path)
        payload_path.write_text('{"value":NaN}', encoding="utf-8")
        with _raises(ImprovementError, "non-finite JSON number"):
            load_payload(payload_path)
        with _raises(ImprovementError, "unknown improvement event type"):
            transition("imp-payload-001", "apply_patch", "agent-a", {}, root=root)
        observe(root=root, **_base_candidate("imp-payload-001"))
        candidate = transition(
            "imp-payload-001", "reproduce", "agent-b", payload, root=root)
        assert candidate["state"] == "reproduced"
        assert replay_verify(root=root)["ok"] is True
        checks.append("strict_payload_and_transition")

    with tempfile.TemporaryDirectory(prefix="aurora-improvement-host-") as tmp:
        root = Path(tmp)
        _to_proposed(root, "imp-host-gate-001")
        with _raises(ImprovementError, "host-gated events"):
            transition(
                "imp-host-gate-001", "approve", "host",
                {"host_signature_ref": "host-signature://forged", "approved_by": "host"},
                root=root,
            )
        with _raises(ImprovementError, "host-gated events"):
            transition(
                "imp-host-gate-001", "adopt", "host",
                {"result": "pass", "evidence": ["evidence/x"]}, root=root,
            )
        _to_canary(root, "imp-host-gate-002")
        with _raises(ImprovementError, "adoption actor must be host"):
            adopt(
                "imp-host-gate-002", "pass", ["evidence/x"], "release-bot", root=root,
                host_signature_ref="host-signature://forged",
            )
        with _non_interactive(), _raises(ImprovementError, "交互终端"):
            adopt(
                "imp-host-gate-002", "pass", ["evidence/x"], "host", root=root,
                host_signature_ref="host-signature://adoption/002",
            )
        with _raises(ImprovementError, "samples must be"):
            _canary_plan({
                "samples": "twenty", "metrics": {"error_rate": 0.01},
                "rollback_conditions": ["error_rate > 0.05"],
            })
        with _raises(ImprovementError, "samples must be"):
            _canary_plan({
                "sample_size": 1, "samples": 0, "metrics": {"error_rate": 0.01},
                "rollback_conditions": ["error_rate > 0.05"],
            })
        with _raises(ImprovementError, "does not match samples"):
            _canary_plan({
                "sample_size": 2, "samples": ["one"], "metrics": {"error_rate": 0.01},
                "rollback_conditions": ["error_rate > 0.05"],
            })
        with _raises(ImprovementError, "sample_size must be a positive integer"):
            _canary_plan({
                "sample_size": True, "samples": ["one"], "metrics": {"error_rate": 0.01},
                "rollback_conditions": ["error_rate > 0.05"],
            })
        with _raises(ImprovementError, "sample_size must be a positive integer"):
            _canary_plan({
                "sample_size": 1.0, "samples": ["one"], "metrics": {"error_rate": 0.01},
                "rollback_conditions": ["error_rate > 0.05"],
            })
        with _raises(ImprovementError, "samples must be a non-empty"):
            _canary_plan({
                "sample_size": 1, "samples": None, "metrics": {"error_rate": 0.01},
                "rollback_conditions": ["error_rate > 0.05"],
            })
        assert get("imp-host-gate-002", root=root)["state"] == "canary"
        checks.append("host_gates_and_canary_contract")

    with tempfile.TemporaryDirectory(prefix="aurora-improvement-record-size-") as tmp:
        root = Path(tmp)
        improvement_id = "imp-record-size"
        base = _base_candidate(improvement_id)
        base["evidence"] = ["日志" * 80000]
        candidate = observe(root=root, **base)
        paths = _store_paths(root)
        files = [paths[name] for name in ("events", "candidates", "head")]
        before = [path.read_bytes() for path in files]

        # The candidate alone fits; the event sequence and hash push its record over the cap.
        candidate.update(state="reproduced", reproduction_evidence=[""])
        spare_bytes = MAX_JSON_BYTES - len(_canonical(candidate).encode("utf-8"))
        evidence = ["x" * (spare_bytes - 24)]
        with _raises(ImprovementError, "1 MiB"):
            reproduce(improvement_id, evidence, "agent-b", root=root)
        assert [path.read_bytes() for path in files] == before, "oversized projection changed the ledger"
        assert replay_verify(root=root)["ok"] is True
        retried = reproduce(improvement_id, ["short evidence"], "agent-b", root=root)
        assert retried["state"] == "reproduced"
        assert replay_verify(root=root)["ok"] is True
        checks.append("oversized_projection_refused_before_write")

    with tempfile.TemporaryDirectory(prefix="aurora-improvement-record-depth-") as tmp:
        root = Path(tmp)
        event_id = "imp-event-depth"
        projection_id = "imp-projection-depth"
        observe(root=root, **_base_candidate(event_id))
        _to_proposed(root, projection_id)
        _host_approve(projection_id, "host-signature://approval/depth", root)
        start_implementation(projection_id, "agent-b", root=root)
        paths = _store_paths(root)
        files = [paths[name] for name in ("events", "candidates", "head")]
        before = [path.read_bytes() for path in files]

        nested = "proof"
        for _ in range(MAX_DEPTH - 3):
            nested = {"check": nested}
        with _raises(ImprovementError, "nesting"):
            reproduce(event_id, [{"proof": nested}], "agent-b", root=root)
        # This report fits in the event, but the projection nests it one level deeper.
        with _raises(ImprovementError, "nesting"):
            shadow(projection_id, {"proof": nested}, "agent-b", root=root)
        assert [path.read_bytes() for path in files] == before, "overdeep record changed the ledger"
        assert replay_verify(root=root)["ok"] is True
        retried = shadow(projection_id, {"proof": "short"}, "agent-b", root=root)
        assert retried["state"] == "shadow"
        assert replay_verify(root=root)["ok"] is True
        checks.append("overdeep_records_refused_before_write")

    with tempfile.TemporaryDirectory(prefix="aurora-improvement-store-") as tmp:
        root = Path(tmp)
        missing = replay_verify(root=root / "missing")
        assert missing["ok"] is False and "existing directory" in missing["error"]
        assert replay_verify(root=root)["ok"] is True

        upstream = root / "upstream.py"
        upstream.write_bytes(b"")
        data = root / ".aurora" / "improvements"
        data.mkdir(parents=True)
        os.link(upstream, data / "events.jsonl")
        with _raises(ImprovementError, "hard-linked"):
            observe(root=root, **_base_candidate("imp-hardlink-001"))
        assert upstream.read_bytes() == b""

    with tempfile.TemporaryDirectory(prefix="aurora-improvement-initial-head-") as tmp:
        from unittest.mock import patch

        root = Path(tmp)
        improvement_id = "imp-initial-head"
        candidate = _base_candidate(improvement_id)
        paths = _store_paths(root)
        with _raises(ImprovementError, "evidence must not be empty"):
            observe(root=root, **dict(candidate, evidence=[]))
        assert not paths["head"].exists()

        write_head = _write_head

        def fail_final_head(paths, event_count, head_hash):
            if event_count == 1:
                raise ImprovementError("simulated first head update failure")
            return write_head(paths, event_count, head_hash)

        with patch(__name__ + "._write_head", side_effect=fail_final_head):
            with _raises(ImprovementError, "simulated first head update failure"):
                observe(root=root, **candidate)
        incomplete = replay_verify(root=root)
        assert incomplete["error"] == "ledger head anchor is incomplete"
        assert incomplete["head_anchor_event_count"] == 0
        assert get(improvement_id, root=root)["state"] == "observed"
        recovered = reproduce(improvement_id, ["recovery proof"], "agent-b", root=root)
        assert recovered["state"] == "reproduced"
        assert replay_verify(root=root)["ok"] is True
        checks.append("initial_head_update_can_be_recovered")

    with tempfile.TemporaryDirectory(prefix="aurora-improvement-truncate-") as tmp:
        root = Path(tmp)
        observe(root=root, **_base_candidate("imp-truncate-001"))
        reproduce("imp-truncate-001", ["reproduced"], "agent-b", root=root)
        events_path = root / ".aurora" / "improvements" / "events.jsonl"
        first_line = events_path.read_text(encoding="utf-8").splitlines()[0]
        events_path.write_text(first_line + "\n", encoding="utf-8")
        truncated = replay_verify(root=root)
        assert truncated["ok"] is False and "truncated" in truncated["error"]
        head_path = root / ".aurora" / "improvements" / "head.json"
        head_path.unlink()
        missing_anchor = replay_verify(root=root)
        assert missing_anchor["ok"] is False and "head anchor is missing" in missing_anchor["error"]
        checks.append("store_integrity_boundaries")

    return {"ok": True, "checks": checks, "check_count": len(checks)}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--self-test", action="store_true", help="run isolated self-tests")
    parser.add_argument("--verify", action="store_true", help="verify a store without writing")
    parser.add_argument("--root", default=None, help="repository root")
    args = parser.parse_args(argv)
    if args.self_test:
        try:
            report = _self_test()
        except Exception as exc:  # Self-test failures must be visible and non-zero.
            print(_canonical({"ok": False, "error": str(exc)}), file=sys.stderr)
            return 1
        print(_canonical(report))
        return 0
    if args.verify:
        report = replay_verify(root=args.root)
        print(_canonical(report))
        return 0 if report["ok"] else 1
    parser.print_help()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
