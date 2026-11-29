# Photos Universe pipeline

The Photos Universe recovery exists as a receipt, but the media estate
needs a continuing pipeline: private raw custody, processed
metadata/atoms, duplicate proof, and public aggregate outputs that can
feed products without leaking private media (issue #56).

The generator is `src/media_ark/photos_universe.py` (stdlib-only). It
reads the private Photos-recovery evidence directory and the existing
pipeline outputs (`.media-ark/manifest.json` + `index.jsonl`) and emits
public aggregate receipts. It never writes into the private directory,
never copies raw media into the repo, and never publishes a private
path or fingerprint.

## Run it

```sh
python3 src/media_ark/photos_universe.py --config .config/process-captures.example.json
```

Or with explicit flags:

```sh
python3 src/media_ark/photos_universe.py \
  --private-evidence-dir ~/Photos-recovery \
  --manifest .media-ark/manifest.json \
  --index .media-ark/index.jsonl \
  --aggregate-out .media-ark/reports \
  --docs-out docs/photos-universe-aggregate.md
```

Add `--dry-run` to build the receipt without writing anything, and
`--json-report` to print the aggregate JSON to stdout.

When `--manifest` / `--index` are not given, they are derived from
the config file's top-level `out` — the capture pipeline's output
directory (`.capture-automation` in the example config) — because the
pipeline writes its manifest/index beneath `out`. Explicit CLI flags
always win over the derived paths. Outputs (`--aggregate-out`,
`--docs-out`) inside the private evidence directory are rejected:
the evidence directory is read-only, and a generated receipt must
never overwrite private evidence.

## Configuration

The `photos-universe` section of the JSON config file (see
`.config/process-captures.example.json`):

| Key | Meaning |
| --- | --- |
| `private_evidence_dir` | Private Photos-recovery evidence directory. Read-only; only file counts leave it. Empty means "not configured". |
| `aggregate_out` | Directory for `photos-universe-aggregate.json` + `portvs-candidates.json` (default `.media-ark/reports`, gitignored). |
| `candidate_predicates` | Triptych-candidate predicates; a candidate must satisfy all of them (default all four). |

CLI flags override config values. Unknown predicate names fail closed.

## Outputs

- `.media-ark/reports/photos-universe-aggregate.json` — inventory
  counts (total, by media type, by year/month), duplicate groups
  (group size + one stable group id each), processed atom counts,
  triptych-candidate count, and `blockers` as machine-readable owner
  predicates.
- `.media-ark/reports/portvs-candidates.json` — the triptych hand-off
  contract: opaque candidate tokens + the predicates each satisfies.
- `docs/photos-universe-aggregate.md` — the generated human-readable
  receipt (marked generated; do not edit by hand). The copy committed
  in this repo is a **sample** generated from the test fixture; run the
  generator to produce the real one.

## Candidate predicates

A triptych candidate is a processed atom satisfying every configured
predicate:

- `image` — the record is an image.
- `thumbnail-present` — a thumbnail was generated for it.
- `not-duplicate` — its fingerprint is not shared with another file.
- `ocr-present` — it has OCR/index text.

## Tokens are opaque by design — with one honest limit

Record `id` values in this repo are the first 12 hex characters of the
SHA-256 fingerprint, so raw ids, raw fingerprints, and raw paths are
never published. Duplicate-group ids (`dup-…`) and candidate ids
(`cand-…`) are one-way tokens: the first 12 hex characters of a
SHA-256 over the local-only identifier(s), including a per-file key
hashed from the source path, so a canonical file and its duplicate get
distinct candidate tokens. The owner resolves a token locally by
recomputing it from their manifest. Every emitted string also passes
through a final `redact()` pass that strips full SHA-256 digests and
absolute/home paths.

The limit: the tokens are *deterministic*, not keyed. Anyone who
already holds a given image can compute its fingerprint, derive its
record id, and recompute the token — so a token match in a published
receipt discloses that that known image is in the library (and, for a
candidate token, whether it qualifies). The receipt publishes no paths
or hashes and nothing about media the reader does not already hold.
Keyed tokens would close even that membership test, but they need a
key-management and owner-resolution decision, which is the owner's
call, not this generator's.

## Owner gates (blockers)

These are recorded as standing `blockers` predicates in every receipt.
The generator never performs them; only the owner can lift a gate,
explicitly, outside this tool:

- `owner-gate-media-deletion` — no media deletion.
- `owner-gate-photos-mutation` — no Photos library mutation.
- `owner-gate-bulk-dedupe` — no bulk dedupe.
- `owner-gate-raw-path-hash-publication` — no private path/hash
  publication.
- `portvs-handoff-out-of-scope` — no Portvs integration exists in this
  repo; the hand-off is a contract only (tokens + predicates). The
  actual hand-off stays out of scope.

Missing inputs are also blockers, not silent gaps:
`private-evidence-dir-not-configured` /
`private-evidence-dir-missing`, `media-ark-manifest-missing`,
`media-ark-index-missing`, `no-processed-records`.

## Tests

`tests/test_photos_universe_receipt.py` builds a fake private dir plus
a fake manifest/index (with realistic private `/Users/…` paths and real
SHA-256 fingerprints) and asserts counts, duplicate grouping, the
candidate list, redaction, read-only behaviour against the private
dir, and the missing-input blockers.
