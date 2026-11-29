#!/usr/bin/env python3
"""Photos Universe aggregate receipt generator (media-ark issue #56).

Turns the private Photos recovery evidence and the existing capture
pipeline outputs (``.media-ark/manifest.json`` + ``index.jsonl``) into
public aggregate receipts that can feed products without leaking
private media.

What it reads (all local, all read-only):

* a private Photos-recovery evidence directory (configured, never
  written to, never copied from -- only file *counts* leave it), and
* the pipeline's ``manifest.json`` / ``index.jsonl`` under ``.media-ark/``.

What it writes:

* ``<aggregate-out>/photos-universe-aggregate.json`` -- machine-readable
  aggregate (inventory counts, duplicate groups, triptych-candidate
  count, owner-gate blockers), and
* ``<aggregate-out>/portvs-candidates.json`` -- the triptych hand-off
  contract (opaque candidate tokens + the predicates each satisfies), and
* a generated human-readable receipt (default
  ``docs/photos-universe-aggregate.md``).

Safety -- the whole point of this module (issue #56):

* No media deletion, Photos library mutation, bulk dedupe, or private
  path/hash publication without an explicit owner gate. Those four
  owner gates are recorded as standing ``blockers`` predicates in every
  receipt; the generator never performs the gated actions.
* Record ``id`` values in this repo *are* the first 12 hex characters of
  the SHA-256 fingerprint (``process_captures.process_file`` sets
  ``"id": file_hash[:12]``), so raw record ids, raw fingerprints, and
  raw paths are NEVER published. Duplicate-group ids and triptych
  candidate ids are opaque one-way tokens -- ``dup-`` / ``cand-`` plus
  the first 12 hex characters of a SHA-256 over the local-only
  identifier(s). The owner can resolve a token locally by recomputing
  it from their manifest.
* Honest limit of those tokens: they are *deterministic* one-way
  tokens, not keyed ones. Anyone who already holds a given image can
  compute its fingerprint, derive its record id, and recompute the
  token -- so a token match in a published receipt discloses that that
  known image is in the library (and, for a candidate token, whether
  it qualifies). The receipt publishes no paths or hashes and nothing
  about media the reader does not already hold; keyed tokens would
  close even that membership test, but they need a key-management and
  owner-resolution decision, which is the owner's call, not this
  generator's.
* ``redact()`` is applied as a final pass over every emitted string:
  full SHA-256 digests and absolute/home paths are stripped even if a
  future code path accidentally includes one.

Usage::

    python3 src/media_ark/photos_universe.py --config .config/process-captures.example.json
    python3 src/media_ark/photos_universe.py --private-evidence-dir ~/Photos-recovery \\
        --manifest .media-ark/manifest.json --index .media-ark/index.jsonl --dry-run

Configuration lives in the ``"photos-universe"`` section of the JSON
config file (see ``.config/process-captures.example.json``)::

    "photos-universe": {
      "private_evidence_dir": "",
      "aggregate_out": ".media-ark/reports",
      "candidate_predicates": ["image", "thumbnail-present", "not-duplicate", "ocr-present"]
    }

CLI flags override config values. See ``docs/PHOTOS_UNIVERSE.md``.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

try:  # repo-root layout: unit tests and `python -m` from the repo root
    from src.media_ark import process_captures as pc
except ImportError:  # pragma: no cover - import-layout fallback
    try:  # PYTHONPATH=src layout (tox sets PYTHONPATH={toxinidir}/src)
        from media_ark import process_captures as pc
    except ImportError:  # script layout: `python3 src/media_ark/photos_universe.py`
        import process_captures as pc

logger = logging.getLogger(__name__)

SCHEMA_VERSION = 1
DEFAULT_AGGREGATE_OUT = ".media-ark/reports"
DEFAULT_DOCS_OUT = "docs/photos-universe-aggregate.md"
DEFAULT_MANIFEST = ".media-ark/manifest.json"
DEFAULT_INDEX = ".media-ark/index.jsonl"

# Triptych-candidate predicates, in the order they are documented.
# A candidate must satisfy every configured predicate.
KNOWN_PREDICATES = ("image", "thumbnail-present", "not-duplicate", "ocr-present")
DEFAULT_PREDICATES = list(KNOWN_PREDICATES)

# Owner gates from issue #56: recorded as standing blockers in every
# receipt. The generator never performs these actions; only the owner
# can lift a gate, explicitly, outside this tool.
OWNER_GATE_BLOCKERS = [
    {
        "predicate": "owner-gate-media-deletion",
        "detail": "No media deletion without an explicit owner gate.",
    },
    {
        "predicate": "owner-gate-photos-mutation",
        "detail": "No Photos library mutation without an explicit owner gate.",
    },
    {
        "predicate": "owner-gate-bulk-dedupe",
        "detail": "No bulk dedupe without an explicit owner gate.",
    },
    {
        "predicate": "owner-gate-raw-path-hash-publication",
        "detail": "No private path or hash publication without an explicit owner gate.",
    },
    {
        "predicate": "portvs-handoff-out-of-scope",
        "detail": (
            "No Portvs integration exists in this repo; the hand-off is a "
            "contract only (candidate tokens + predicates in "
            "portvs-candidates.json). The actual hand-off stays out of scope."
        ),
    },
]

_SHA256_RE = re.compile(r"\b[0-9a-fA-F]{64}\b")
_HOME_PATH_RE = re.compile(
    r"(?:/Users/[^\s\"'<>]+|/home/[^\s\"'<>]+|~[^\s\"'<>]*)"
)


def redact(text: str) -> str:
    """Strip full SHA-256 digests and absolute/home paths from *text*.

    Why: the receipt is public, so a leaked fingerprint or private path
    is a privacy failure, not a cosmetic one. This is the final safety
    pass over every emitted string -- the collection code already drops
    paths before this point, so a hit here means a bug upstream.
    """
    redacted = _SHA256_RE.sub("[redacted-sha256]", text)
    redacted = _HOME_PATH_RE.sub("[redacted-path]", redacted)
    return redacted


def _opaque_token(prefix: str, *parts: str) -> str:
    """One-way opaque token for a local-only identifier.

    Why: record ids are fingerprint prefixes, so publishing them (or
    anything reversible to them) would publish hash material. Hashing
    the identifier(s) with SHA-256 and keeping 12 hex characters gives a
    stable, owner-resolvable token: the owner recomputes it from their
    local manifest, nobody else can invert it. It does NOT hide
    membership from someone who already holds the media -- the token is
    deterministic, so a holder of a known image can recompute it and
    test whether that image is in the library. Only keyed tokens would
    close that test, and those need a key-management decision by the
    owner (see the module docstring).
    """
    digest = hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()
    return f"{prefix}-{digest[:12]}"


def stable_group_id(member_ids: Iterable[str]) -> str:
    """Stable id for a duplicate group, derived from its member ids.

    Sorted before hashing so the id does not depend on encounter order.
    """
    return _opaque_token("dup", *sorted(member_ids))


def _file_key(source_path: str, record_id: str = "") -> str:
    """Per-file discriminator, computed from the source path at collection.

    Why: a canonical file and its duplicate share one fingerprint (and
    one record id, which is the fingerprint prefix). The source path is
    the only thing that distinguishes the two files, so it is hashed
    here into a 12-hex opaque key. The path itself is never stored in
    the record and never published -- only this hash is kept, and only
    as an input to the candidate token. When no source path is known
    (an index row without one), the record id stands in; such records
    were already deduplicated by id, so no collision survives.
    """
    basis = source_path or record_id
    return hashlib.sha256(basis.encode("utf-8")).hexdigest()[:12]


def stable_candidate_id(
    record_id: str, status: str = "processed", file_key: str = ""
) -> str:
    """Stable id for a triptych candidate, derived from its record id.

    Why the file key is part of the token: a canonical file and its
    duplicate share one record id (both are the fingerprint prefix) AND
    the ``duplicate`` status, so a token over id + status alone would
    collide between the two files -- the hand-off contract would list
    two indistinguishable entries for one token. The per-file key (an
    opaque hash of the source path, computed at collection; see
    ``_file_key``) keeps the token per-file while staying opaque.
    """
    return _opaque_token("cand", record_id, status, file_key)


def _year_month(value: str) -> str:
    """``YYYY-MM`` bucket for an ISO timestamp, or ``"unknown"``."""
    if not value:
        return "unknown"
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return "unknown"
    return f"{parsed.year:04d}-{parsed.month:02d}"


def _record_timestamp(record: Dict[str, Any]) -> str:
    for key in ("captured_at", "created_at", "processed_at", "seen_at"):
        value = record.get(key)
        if isinstance(value, str) and value.strip():
            return value
    return ""


def _normalize_index_row(row: Dict[str, Any]) -> Dict[str, Any]:
    """Rich record from an ``index.jsonl`` row (CaptureRecord dict)."""
    sha256 = row.get("sha256")
    return {
        "id": str(row.get("id") or (str(sha256)[:12] if sha256 else "")),
        "sha256": str(sha256 or ""),
        "media_type": str(row.get("media_type") or "unknown"),
        "thumbnail": bool(row.get("thumbnail")),
        "ocr_text": bool(str(row.get("ocr_text") or "").strip()),
        "captured_at": _record_timestamp(row),
        "status": str(row.get("status") or "processed"),
        "source": "index",
    }


def _normalize_manifest_entry(
    source_path: Any, meta: Any
) -> Optional[Dict[str, Any]]:
    """Slim record from a ``manifest.json`` ``processed`` entry.

    Manifest entries carry no media_type / thumbnail / ocr / id, so
    those fields stay unknown here; the index row for the same file
    (joined on fingerprint) supplies them when it exists.
    """
    if isinstance(meta, str):
        canonical = meta
        sha256 = ""
    elif isinstance(meta, dict):
        canonical = str(meta.get("canonical_path") or "")
        sha256 = str(meta.get("sha256") or "")
    else:
        return None
    if not sha256 and not canonical:
        return None
    ext = Path(canonical).suffix.lower() if canonical else ""
    media_type = pc.media_type_for_ext(ext) if ext else "unknown"
    captured_at = ""
    if isinstance(meta, dict):
        captured_at = _record_timestamp(meta)
    return {
        "id": sha256[:12] if sha256 else "",
        "sha256": sha256,
        "media_type": media_type,
        "thumbnail": False,
        "ocr_text": False,
        "captured_at": captured_at,
        "status": str(meta.get("status") or "processed")
        if isinstance(meta, dict)
        else "processed",
        "source": "manifest",
    }


def _dedupe_key(
    sha256: str, status: str, source_path: str, record_id: str
) -> Tuple[str, str, str]:
    """Join key for the same file seen in manifest and index.

    Why a triple: the fingerprint alone cannot be the key -- a
    canonical file and its duplicate share one fingerprint (and one
    record id, which is the fingerprint prefix) but are two different
    files. The source path distinguishes them; it is used only as a
    dict key here and is never stored in the record, so it can never
    leak into a receipt.
    """
    if sha256:
        return ("sha256", sha256, f"{status}:{source_path or record_id}")
    if record_id:
        return ("id", record_id, f"{status}:{source_path}")
    return ("", "", f"{status}:{source_path}")


def collect_records(manifest_path: Path, index_path: Path) -> List[Dict[str, Any]]:
    """Collect deduplicated records from manifest + index.

    Paths are dropped at collection time: no record ever carries a
    source or canonical path, so nothing downstream can leak one.
    Index rows win over manifest entries for the same file because
    they carry the rich fields (media_type, thumbnail, ocr_text).
    Manifest duplicates live under ``manifest["duplicates"]``, not
    ``processed`` -- both sections are read.
    """
    by_key: Dict[Tuple[str, str, str], Dict[str, Any]] = {}

    def _absorb(record: Dict[str, Any], source_path: str) -> None:
        if record is None:
            return
        # Per-file discriminator for the candidate token (see _file_key):
        # without it, a canonical file and its duplicate would share
        # one token. The path itself is never stored or published.
        record["file_key"] = _file_key(source_path, record["id"])
        key = _dedupe_key(
            record["sha256"], record["status"], source_path, record["id"]
        )
        if not key[0] and not key[2]:
            return
        existing = by_key.get(key)
        if existing is None:
            by_key[key] = record
        elif existing["source"] == "manifest" and record["source"] == "index":
            by_key[key] = record

    if manifest_path.exists():
        manifest = pc.load_manifest(manifest_path)
        for section in ("processed", "duplicates"):
            entries = manifest.get(section, {})
            if not isinstance(entries, dict):
                continue
            for source_path, meta in entries.items():
                _absorb(
                    _normalize_manifest_entry(source_path, meta),
                    str(source_path),
                )

    if index_path.exists():
        # Read the index file the caller named: load_index_records
        # defaults to <out_root>/index.jsonl, so pass the file
        # explicitly -- otherwise a --index naming anything else
        # silently reads the wrong file (or nothing at all).
        for row in pc.load_index_records(index_path.parent, index_file=index_path):
            if not isinstance(row, dict):
                continue
            record = _normalize_index_row(row)
            _absorb(record, str(row.get("source_path") or ""))

    return sorted(by_key.values(), key=lambda r: (r["captured_at"], r["id"]))


def scan_private_evidence(evidence_dir: Path) -> Dict[str, Any]:
    """Read-only inventory counts for the private evidence directory.

    Only counts leave the directory: total files, files by media type,
    files by year/month (from mtime, UTC). No names, paths, sizes, or
    hashes are returned. The walk never follows symlinks and never
    writes anything.
    """
    by_media_type: Dict[str, int] = {}
    by_year_month: Dict[str, int] = {}
    total = 0
    for dirpath, dirnames, filenames in os.walk(evidence_dir, followlinks=False):
        dirnames[:] = [d for d in dirnames if not d.startswith(".")]
        for filename in filenames:
            if filename.startswith("."):
                continue
            file_path = Path(dirpath) / filename
            if file_path.is_symlink():
                continue
            ext = Path(filename).suffix.lower()
            media_type = pc.media_type_for_ext(ext) if ext else "unknown"
            by_media_type[media_type] = by_media_type.get(media_type, 0) + 1
            try:
                mtime = datetime.fromtimestamp(
                    file_path.stat().st_mtime, tz=timezone.utc
                )
                bucket = f"{mtime.year:04d}-{mtime.month:02d}"
            except OSError:
                bucket = "unknown"
            by_year_month[bucket] = by_year_month.get(bucket, 0) + 1
            total += 1
    return {
        "total": total,
        "by_media_type": dict(sorted(by_media_type.items())),
        "by_year_month": dict(sorted(by_year_month.items())),
    }


def group_duplicates(records: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Duplicate groups, keyed by fingerprint.

    Each group is ``{"group_id", "size"}`` only -- the stable group id
    is an opaque token (see ``stable_group_id``), never a hash or a
    path. Groups are ordered by size descending, then group id, so the
    output is deterministic.
    """
    by_fingerprint: Dict[str, List[Dict[str, Any]]] = {}
    for record in records:
        if record["sha256"] and len(record["sha256"]) == 64:
            by_fingerprint.setdefault(record["sha256"], []).append(record)
    groups = []
    for members in by_fingerprint.values():
        if len(members) < 2:
            continue
        member_ids = [m["id"] for m in members if m["id"]]
        if not member_ids:
            continue
        groups.append(
            {"group_id": stable_group_id(member_ids), "size": len(members)}
        )
    groups.sort(key=lambda g: (-g["size"], g["group_id"]))
    return groups


def _predicate_holds(
    predicate: str,
    record: Dict[str, Any],
    duplicate_fingerprints: Set[str],
) -> bool:
    if predicate == "image":
        return record["media_type"] == "image"
    if predicate == "thumbnail-present":
        return bool(record["thumbnail"])
    if predicate == "not-duplicate":
        return record["sha256"] not in duplicate_fingerprints
    if predicate == "ocr-present":
        return bool(record["ocr_text"])
    raise ValueError(f"unknown candidate predicate: {predicate!r}")


def select_candidates(
    records: List[Dict[str, Any]],
    duplicate_groups: List[Dict[str, Any]],
    predicates: List[str],
) -> List[Dict[str, Any]]:
    """Triptych-ready candidates: records satisfying every predicate.

    Why a contract, not an integration: no Portvs integration exists in
    this repo, so what the issue needs is a safe hand-off list. Each
    candidate carries only its opaque token and the predicates it
    satisfies; the actual hand-off stays out of scope (see the standing
    ``portvs-handoff-out-of-scope`` blocker).
    """
    for predicate in predicates:
        if predicate not in KNOWN_PREDICATES:
            raise ValueError(f"unknown candidate predicate: {predicate!r}")
    duplicate_fingerprints = set()
    grouped = {}
    for record in records:
        if record["sha256"]:
            grouped.setdefault(record["sha256"], []).append(record)
    duplicate_fingerprints = {
        fp for fp, members in grouped.items() if len(members) > 1
    }
    candidates = []
    for record in records:
        if not record["id"]:
            continue
        if all(
            _predicate_holds(p, record, duplicate_fingerprints)
            for p in predicates
        ):
            candidates.append(
                {
                    "candidate_id": stable_candidate_id(
                        record["id"],
                        record["status"],
                        record.get("file_key", ""),
                    ),
                    "predicates": list(predicates),
                }
            )
    candidates.sort(key=lambda c: c["candidate_id"])
    return candidates


def load_photos_universe_config(config_path: Optional[str]) -> Dict[str, Any]:
    """Read the ``"photos-universe"`` section of a JSON config file."""
    if not config_path:
        return {}
    config = pc.load_config_file(config_path)
    section = config.get("photos-universe", {})
    if not isinstance(section, dict):
        raise SystemExit(
            f"Config section 'photos-universe' must be an object: {config_path}"
        )
    return section


def pipeline_out_dir(config_path: Optional[str]) -> str:
    """Top-level ``"out"`` of a JSON config file: the pipeline's output dir.

    Why: the capture pipeline writes its manifest/index beneath ``out``
    (see ``process_captures.parse_args``, which applies config keys as
    argument defaults), so when the caller does not name a manifest or
    index explicitly, the generator's defaults must come from that same
    directory -- not from the hard-coded ``.media-ark/``. Returns ""
    when no config is given or it sets no string ``"out"``.
    """
    if not config_path:
        return ""
    config = pc.load_config_file(config_path)
    raw_out = config.get("out", "")
    return str(raw_out) if isinstance(raw_out, str) else ""


def build_aggregate(
    *,
    records: List[Dict[str, Any]],
    evidence: Optional[Dict[str, Any]],
    evidence_configured: bool,
    evidence_present: bool,
    manifest_present: bool,
    index_present: bool,
    predicates: List[str],
) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    """Build the aggregate receipt + the Portvs candidate list."""
    groups = group_duplicates(records)
    candidates = select_candidates(records, groups, predicates)

    by_media_type: Dict[str, int] = {}
    by_year_month: Dict[str, int] = {}
    for record in records:
        media_type = record["media_type"]
        by_media_type[media_type] = by_media_type.get(media_type, 0) + 1
        bucket = _year_month(record["captured_at"])
        by_year_month[bucket] = by_year_month.get(bucket, 0) + 1

    blockers: List[Dict[str, str]] = []
    if not evidence_configured:
        blockers.append(
            {
                "predicate": "private-evidence-dir-not-configured",
                "detail": (
                    "No private evidence directory configured; the "
                    "aggregate covers the pipeline manifest/index only."
                ),
            }
        )
    elif not evidence_present:
        blockers.append(
            {
                "predicate": "private-evidence-dir-missing",
                "detail": (
                    "Configured private evidence directory is absent; "
                    "the aggregate covers the pipeline manifest/index only."
                ),
            }
        )
    if not manifest_present:
        blockers.append(
            {
                "predicate": "media-ark-manifest-missing",
                "detail": "No manifest found; inventory counts come from the index only.",
            }
        )
    if not index_present:
        blockers.append(
            {
                "predicate": "media-ark-index-missing",
                "detail": (
                    "No index found; media types fall back to file "
                    "extensions and thumbnail/OCR facts are unknown."
                ),
            }
        )
    if not records:
        blockers.append(
            {
                "predicate": "no-processed-records",
                "detail": "No processed records found in manifest or index.",
            }
        )
    blockers.extend(OWNER_GATE_BLOCKERS)

    aggregate = {
        "schema_version": SCHEMA_VERSION,
        "generated_at": pc.now_utc_iso(),
        "generator": "media_ark.photos_universe",
        "source": {
            "manifest_present": manifest_present,
            "index_present": index_present,
            "private_evidence_dir_present": evidence_present
            if evidence_configured
            else None,
        },
        "inventory": {
            "total": len(records),
            "by_media_type": dict(sorted(by_media_type.items())),
            "by_year_month": dict(sorted(by_year_month.items())),
            "processed_atoms": len(records),
            "private_evidence_files": evidence or {"total": 0},
        },
        "duplicates": {
            "groups": groups,
            "total_duplicate_records": sum(g["size"] for g in groups),
        },
        "triptych_candidates": {
            "count": len(candidates),
            "predicates": list(predicates),
        },
        "blockers": blockers,
    }
    return aggregate, candidates


def render_markdown(
    aggregate: Dict[str, Any],
    candidates: List[Dict[str, Any]],
    *,
    sample: bool = False,
) -> str:
    """Human-readable receipt. Marked generated; never edited by hand."""
    lines = [
        "<!-- GENERATED by src/media_ark/photos_universe.py -- do not edit by hand. -->",
        "",
        "# Photos Universe aggregate receipt",
        "",
    ]
    if sample:
        lines += [
            "> **Sample receipt.** Generated from the test fixture in "
            "`tests/test_photos_universe_receipt.py`, not from the owner's "
            "real inventory. Regenerate against real evidence with "
            "`python3 src/media_ark/photos_universe.py --config "
            ".config/process-captures.example.json --private-evidence-dir "
            "<your-evidence-dir>` -- the example config leaves "
            "`private_evidence_dir` empty, so without that flag (or a "
            "configured directory) the receipt carries the "
            "`private-evidence-dir-not-configured` blocker instead of an "
            "evidence inventory.",
            "",
        ]
    inventory = aggregate["inventory"]
    lines += [
        f"Generated: `{aggregate['generated_at']}` (generator "
        f"`{aggregate['generator']}`, schema v{aggregate['schema_version']}`).",
        "",
        "## Inventory",
        "",
        f"- Processed atoms: **{inventory['total']}**",
        f"- Private evidence files counted: **{inventory['private_evidence_files'].get('total', 0)}**",
        "",
        "### By media type",
        "",
    ]
    for media_type, count in inventory["by_media_type"].items():
        lines.append(f"- {media_type}: {count}")
    lines += ["", "### By year/month", ""]
    for bucket, count in inventory["by_year_month"].items():
        lines.append(f"- {bucket}: {count}")
    duplicates = aggregate["duplicates"]
    lines += [
        "",
        "## Duplicate proof",
        "",
        f"- Duplicate groups: **{len(duplicates['groups'])}**",
        f"- Records in duplicate groups: **{duplicates['total_duplicate_records']}**",
        "",
    ]
    for group in duplicates["groups"]:
        lines.append(f"- `{group['group_id']}`: {group['size']} records")
    triptych = aggregate["triptych_candidates"]
    lines += [
        "",
        "## Triptych candidates (Portvs hand-off contract)",
        "",
        f"- Candidates: **{triptych['count']}**",
        f"- Predicates: `{', '.join(triptych['predicates'])}`",
        "",
        "Candidate tokens live in `portvs-candidates.json` next to the "
        "aggregate JSON. Tokens are opaque: resolve one locally by "
        "recomputing it from the manifest (see `docs/PHOTOS_UNIVERSE.md`).",
        "",
        "## Blockers (owner predicates)",
        "",
    ]
    for blocker in aggregate["blockers"]:
        lines.append(f"- `{blocker['predicate']}`: {blocker['detail']}")
    lines.append("")
    return redact("\n".join(lines))


def _write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8") as fp:
        fp.write(text)
    tmp.replace(path)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="photos_universe",
        description=(
            "Generate the public Photos Universe aggregate receipt from "
            "private evidence + the .media-ark manifest/index (read-only)."
        ),
    )
    parser.add_argument("--config", type=str, default="",
                        help="Optional JSON config file (photos-universe section)")
    parser.add_argument("--private-evidence-dir", type=str, default="",
                        help="Private Photos-recovery evidence directory (read-only)")
    parser.add_argument("--manifest", type=str, default="",
                        help="Pipeline manifest.json (default: <pipeline out>/manifest.json)")
    parser.add_argument("--index", type=str, default="",
                        help="Pipeline index.jsonl (default: <pipeline out>/index.jsonl)")
    parser.add_argument("--aggregate-out", type=str, default="",
                        help="Directory for the aggregate + candidates JSON "
                        "(default: .media-ark/reports)")
    parser.add_argument("--docs-out", type=str, default="",
                        help="Path for the generated markdown receipt "
                        "(default: docs/photos-universe-aggregate.md)")
    parser.add_argument("--dry-run", action="store_true",
                        help="Build the receipt, write nothing")
    parser.add_argument("--json-report", action="store_true",
                        help="Print the aggregate JSON to stdout")
    parser.add_argument("--sample", action="store_true",
                        help="Mark the markdown receipt as a fixture sample")
    parser.add_argument("--verbose", action="store_true",
                        help="Verbose logging")
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(
        level=logging.INFO if args.verbose else logging.WARNING,
        format="%(levelname)s %(message)s",
    )
    section = load_photos_universe_config(args.config)

    evidence_dir_raw = args.private_evidence_dir or str(
        section.get("private_evidence_dir") or ""
    )
    aggregate_out_raw = args.aggregate_out or str(
        section.get("aggregate_out") or DEFAULT_AGGREGATE_OUT
    )
    docs_out_raw = args.docs_out or str(
        section.get("docs_out") or DEFAULT_DOCS_OUT
    )
    predicates_raw = section.get("candidate_predicates", DEFAULT_PREDICATES)
    if isinstance(predicates_raw, str):
        predicates = [predicates_raw]
    elif isinstance(predicates_raw, list):
        predicates = [str(p) for p in predicates_raw]
    else:
        raise SystemExit(
            "Config 'candidate_predicates' must be a list of predicate names"
        )
    for predicate in predicates:
        if predicate not in KNOWN_PREDICATES:
            raise SystemExit(
                f"Unknown candidate predicate: {predicate!r} "
                f"(known: {', '.join(KNOWN_PREDICATES)})"
            )

    # Input defaults: an explicit CLI flag wins; otherwise derive the
    # manifest/index from the configured pipeline output directory
    # (config top-level "out", e.g. ".capture-automation"); only when
    # neither is given fall back to the hard-coded .media-ark/ paths.
    # (argparse defaults for --manifest/--index are "" precisely so an
    # explicit flag can be told apart from no flag at all.)
    pipeline_out = pipeline_out_dir(args.config)
    manifest_raw = args.manifest or (
        str(Path(pipeline_out) / "manifest.json") if pipeline_out else ""
    )
    index_raw = args.index or (
        str(Path(pipeline_out) / "index.jsonl") if pipeline_out else ""
    )
    manifest_path = Path(manifest_raw or DEFAULT_MANIFEST).expanduser()
    index_path = Path(index_raw or DEFAULT_INDEX).expanduser()
    aggregate_out = Path(aggregate_out_raw).expanduser()
    docs_out = Path(docs_out_raw).expanduser()

    evidence_configured = bool(evidence_dir_raw)
    if evidence_configured:
        # The private evidence directory is read-only by contract: no
        # output may land inside it, or a generated receipt would
        # overwrite private evidence. Reject before writing anything
        # (this also covers the case where the directory does not exist
        # yet -- _write_text would otherwise create it as a side effect).
        evidence_root = Path(evidence_dir_raw).expanduser().resolve()
        for out_path in (aggregate_out, docs_out):
            if out_path.resolve().is_relative_to(evidence_root):
                raise SystemExit(
                    "Output path must not be inside the private evidence "
                    f"directory: {out_path}"
                )
    evidence: Optional[Dict[str, Any]] = None
    evidence_present = False
    if evidence_configured:
        evidence_dir = Path(evidence_dir_raw).expanduser()
        evidence_present = evidence_dir.is_dir()
        if evidence_present:
            evidence = scan_private_evidence(evidence_dir)
        else:
            logger.warning(
                "Private evidence directory is absent: %s",
                "[redacted-path]",
            )

    records = collect_records(manifest_path, index_path)
    aggregate, candidates = build_aggregate(
        records=records,
        evidence=evidence,
        evidence_configured=evidence_configured,
        evidence_present=evidence_present,
        manifest_present=manifest_path.exists(),
        index_present=index_path.exists(),
        predicates=predicates,
    )

    aggregate_json = redact(
        json.dumps(aggregate, indent=2, sort_keys=True) + "\n"
    )
    candidates_payload = {
        "schema_version": SCHEMA_VERSION,
        "generated_at": aggregate["generated_at"],
        "generator": aggregate["generator"],
        "predicates": list(predicates),
        "candidates": candidates,
    }
    candidates_json = redact(
        json.dumps(candidates_payload, indent=2, sort_keys=True) + "\n"
    )
    markdown = render_markdown(aggregate, candidates, sample=args.sample)

    if args.dry_run:
        logger.info(
            "Dry run: %d records, %d duplicate groups, %d candidates; "
            "wrote nothing.",
            len(records),
            len(aggregate["duplicates"]["groups"]),
            len(candidates),
        )
    else:
        _write_text(
            aggregate_out / "photos-universe-aggregate.json", aggregate_json
        )
        _write_text(aggregate_out / "portvs-candidates.json", candidates_json)
        _write_text(docs_out, markdown)
        logger.info(
            "Wrote %s, %s, %s",
            aggregate_out / "photos-universe-aggregate.json",
            aggregate_out / "portvs-candidates.json",
            docs_out,
        )

    if args.json_report:
        print(aggregate_json, end="")
    return 0


if __name__ == "__main__":
    sys.exit(main())
