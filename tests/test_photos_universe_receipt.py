from __future__ import annotations

import hashlib
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timezone
from pathlib import Path

from src.media_ark import photos_universe as pu

# Private paths / hashes that must NEVER appear in any receipt output.
PRIVATE_HOME = "/Users/anthony"
PRIVATE_DIR = f"{PRIVATE_HOME}/Photos/Universe"


def _sha(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def _manifest_entry(canonical: str, digest: str, status: str,
                    captured_at: str = "", processed_at: str = "") -> dict:
    entry = {
        "canonical_path": canonical,
        "sha256": digest,
        "size_bytes": 1234,
        "status": status,
    }
    if captured_at:
        entry["captured_at"] = captured_at
    if processed_at:
        entry["processed_at"] = processed_at
    return entry


def _index_row(record_id: str, source: str, canonical: str, digest: str,
               media_type: str, status: str, captured_at: str,
               thumbnail=None, ocr_text=None) -> dict:
    return {
        "id": record_id,
        "source_path": source,
        "canonical_path": canonical,
        "media_type": media_type,
        "sha256": digest,
        "size_bytes": 1234,
        "captured_at": captured_at,
        "title": "duplicate" if status == "duplicate" else "test capture",
        "dimensions": {},
        "duration": None,
        "ocr_text": ocr_text,
        "tags": [],
        "notes": "",
        "status": status,
        "created_at": captured_at,
        "thumbnail": thumbnail,
    }


class PhotosUniverseFixture(unittest.TestCase):
    """Fake private evidence dir + fake manifest/index, per the plan."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

        # Private evidence dir: 3 files, distinct months (mtime-driven).
        self.evidence = self.root / "private-evidence"
        self.evidence.mkdir()
        self._evidence_file("IMG_20260629_182431.jpg", "2026-06-29")
        self._evidence_file("IMG_20260704_120000.png", "2026-07-04")
        self._evidence_file("VID_20260801_090000.mp4", "2026-08-01")

        # Fingerprints for the fake pipeline records.
        self.sha_a = _sha(b"photo-a-content")
        self.sha_b = _sha(b"photo-b-content")
        self.sha_c = _sha(b"video-c-content")
        self.sha_d = _sha(b"document-d-content")

        # .media-ark/manifest.json: processed A, B, C, D + duplicate of A.
        # Source paths are realistic private paths (redaction targets).
        self.out_root = self.root / ".media-ark"
        self.out_root.mkdir()
        manifest = {
            "schema_version": 2,
            "created_at": "2026-11-17T00:00:00Z",
            "processed": {
                f"{PRIVATE_DIR}/IMG_a.jpg": _manifest_entry(
                    f"{PRIVATE_HOME}/.media-ark/image/2026/06/20260629_182431_{self.sha_a[:10]}.jpg",
                    self.sha_a, "processed",
                    processed_at="2026-06-29T18:30:00Z"),
                f"{PRIVATE_DIR}/IMG_b.jpg": _manifest_entry(
                    f"{PRIVATE_HOME}/.media-ark/image/2026/07/20260704_120000_{self.sha_b[:10]}.jpg",
                    self.sha_b, "processed",
                    processed_at="2026-07-04T12:05:00Z"),
                f"{PRIVATE_DIR}/VID_c.mp4": _manifest_entry(
                    f"{PRIVATE_HOME}/.media-ark/video/2026/08/20260801_090000_{self.sha_c[:10]}.mp4",
                    self.sha_c, "processed",
                    processed_at="2026-08-01T09:05:00Z"),
                f"{PRIVATE_DIR}/DOC_d.pdf": _manifest_entry(
                    f"{PRIVATE_HOME}/.media-ark/document/2026/08/20260802_100000_{self.sha_d[:10]}.pdf",
                    self.sha_d, "processed",
                    processed_at="2026-08-02T10:05:00Z"),
            },
            "duplicates": {
                f"{PRIVATE_DIR}/IMG_a_copy.jpg": _manifest_entry(
                    f"{PRIVATE_HOME}/.media-ark/image/2026/06/20260629_182431_{self.sha_a[:10]}.jpg",
                    self.sha_a, "duplicate",
                    captured_at="2026-06-29T18:24:31Z"),
            },
            "stats": {"runs": 1},
        }
        (self.out_root / "manifest.json").write_text(
            json.dumps(manifest, indent=2), encoding="utf-8")

        # .media-ark/index.jsonl: rich rows for the same files.
        rows = [
            _index_row(self.sha_a[:12], f"{PRIVATE_DIR}/IMG_a.jpg",
                       f"{PRIVATE_HOME}/.media-ark/image/2026/06/20260629_182431_{self.sha_a[:10]}.jpg",
                       self.sha_a, "image", "processed",
                       "2026-06-29T18:24:31Z",
                       thumbnail="_thumbnails/image/2026/06/a.jpg",
                       ocr_text="sunset over the harbor"),
            _index_row(self.sha_a[:12], f"{PRIVATE_DIR}/IMG_a_copy.jpg",
                       f"{PRIVATE_HOME}/.media-ark/image/2026/06/20260629_182431_{self.sha_a[:10]}.jpg",
                       self.sha_a, "image", "duplicate",
                       "2026-06-29T18:24:31Z"),
            _index_row(self.sha_b[:12], f"{PRIVATE_DIR}/IMG_b.jpg",
                       f"{PRIVATE_HOME}/.media-ark/image/2026/07/20260704_120000_{self.sha_b[:10]}.jpg",
                       self.sha_b, "image", "processed",
                       "2026-07-04T12:00:00Z",
                       thumbnail="_thumbnails/image/2026/07/b.jpg",
                       ocr_text="harbor ferry at noon"),
            _index_row(self.sha_c[:12], f"{PRIVATE_DIR}/VID_c.mp4",
                       f"{PRIVATE_HOME}/.media-ark/video/2026/08/20260801_090000_{self.sha_c[:10]}.mp4",
                       self.sha_c, "video", "processed",
                       "2026-08-01T09:00:00Z"),
            _index_row(self.sha_d[:12], f"{PRIVATE_DIR}/DOC_d.pdf",
                       f"{PRIVATE_HOME}/.media-ark/document/2026/08/20260802_100000_{self.sha_d[:10]}.pdf",
                       self.sha_d, "document", "processed",
                       "2026-08-02T10:00:00Z", ocr_text="letter text"),
        ]
        with (self.out_root / "index.jsonl").open("w", encoding="utf-8") as fp:
            for row in rows:
                fp.write(json.dumps(row) + "\n")

        self.manifest_path = self.out_root / "manifest.json"
        self.index_path = self.out_root / "index.jsonl"
        self.aggregate_out = self.root / "reports"
        self.docs_out = self.root / "docs" / "photos-universe-aggregate.md"

    def _evidence_file(self, name: str, date: str) -> None:
        path = self.evidence / name
        path.write_bytes(b"fake media bytes " + name.encode())
        stamp = datetime.fromisoformat(date + "T12:00:00+00:00").timestamp()
        os.utime(path, (stamp, stamp))

    def _run(self, extra_args=None):
        args = [
            "--private-evidence-dir", str(self.evidence),
            "--manifest", str(self.manifest_path),
            "--index", str(self.index_path),
            "--aggregate-out", str(self.aggregate_out),
            "--docs-out", str(self.docs_out),
        ] + (extra_args or [])
        return pu.main(args)

    def _aggregate(self):
        self._run()
        return json.loads(
            (self.aggregate_out / "photos-universe-aggregate.json")
            .read_text(encoding="utf-8"))

    def _all_emitted_text(self) -> str:
        self._run()
        chunks = []
        for name in ("photos-universe-aggregate.json",
                     "portvs-candidates.json"):
            chunks.append((self.aggregate_out / name).read_text(encoding="utf-8"))
        chunks.append(self.docs_out.read_text(encoding="utf-8"))
        return "\n".join(chunks)


class TestRedact(unittest.TestCase):
    def test_strips_full_sha256_and_home_paths(self) -> None:
        digest = _sha(b"secret-content")
        text = (
            f"hash {digest} path {PRIVATE_HOME}/Photos/x.jpg "
            f"home /home/anthony/y.png tilde ~/z.jpg kept words"
        )
        redacted = pu.redact(text)
        self.assertNotIn(digest, redacted)
        self.assertNotIn(PRIVATE_HOME, redacted)
        self.assertNotIn("/home/anthony", redacted)
        self.assertNotIn("~/z.jpg", redacted)
        self.assertIn("kept words", redacted)
        self.assertIn("[redacted-sha256]", redacted)
        self.assertIn("[redacted-path]", redacted)

    def test_leaves_short_hex_alone(self) -> None:
        # A 12-hex record-id-shaped token is not a full fingerprint.
        self.assertEqual(pu.redact("token abc123def456 ok"), "token abc123def456 ok")


class TestAggregate(PhotosUniverseFixture):
    def test_inventory_counts(self) -> None:
        agg = self._aggregate()
        inv = agg["inventory"]
        # 5 records: A, A-duplicate, B, C, D.
        self.assertEqual(inv["total"], 5)
        self.assertEqual(inv["processed_atoms"], 5)
        self.assertEqual(inv["by_media_type"],
                         {"document": 1, "image": 3, "video": 1})
        self.assertEqual(inv["by_year_month"],
                         {"2026-06": 2, "2026-07": 1, "2026-08": 2})
        self.assertEqual(inv["private_evidence_files"]["total"], 3)
        self.assertEqual(
            inv["private_evidence_files"]["by_media_type"],
            {"image": 2, "video": 1})
        self.assertEqual(
            inv["private_evidence_files"]["by_year_month"],
            {"2026-06": 1, "2026-07": 1, "2026-08": 1})

    def test_duplicate_groups(self) -> None:
        agg = self._aggregate()
        groups = agg["duplicates"]["groups"]
        self.assertEqual(len(groups), 1)
        self.assertEqual(groups[0]["size"], 2)
        self.assertTrue(groups[0]["group_id"].startswith("dup-"))
        self.assertEqual(agg["duplicates"]["total_duplicate_records"], 2)
        # Stable across rebuilds.
        agg2 = self._aggregate()
        self.assertEqual(agg2["duplicates"]["groups"], groups)

    def test_candidates_only_b_qualifies(self) -> None:
        # A is in a duplicate group; C has no thumbnail/OCR; D is a document.
        agg = self._aggregate()
        self.assertEqual(agg["triptych_candidates"]["count"], 1)
        self.assertEqual(agg["triptych_candidates"]["predicates"],
                         list(pu.DEFAULT_PREDICATES))
        payload = json.loads(
            (self.aggregate_out / "portvs-candidates.json")
            .read_text(encoding="utf-8"))
        self.assertEqual(len(payload["candidates"]), 1)
        candidate = payload["candidates"][0]
        self.assertTrue(candidate["candidate_id"].startswith("cand-"))
        self.assertEqual(candidate["candidate_id"],
                         pu.stable_candidate_id(
                             self.sha_b[:12], "processed",
                             pu._file_key(f"{PRIVATE_DIR}/IMG_b.jpg")))
        self.assertEqual(candidate["predicates"], list(pu.DEFAULT_PREDICATES))

    def test_no_hashes_or_paths_in_any_emitted_text(self) -> None:
        emitted = self._all_emitted_text()
        for digest in (self.sha_a, self.sha_b, self.sha_c, self.sha_d):
            self.assertNotIn(digest, emitted)
            # Record ids are fingerprint prefixes: never published raw.
            self.assertNotIn(digest[:12], emitted)
        self.assertNotIn(PRIVATE_HOME, emitted)
        self.assertNotIn(PRIVATE_DIR, emitted)
        self.assertNotIn("/Users/", emitted)

    def test_blockers_include_owner_gates(self) -> None:
        agg = self._aggregate()
        predicates = [b["predicate"] for b in agg["blockers"]]
        for gate in ("owner-gate-media-deletion", "owner-gate-photos-mutation",
                     "owner-gate-bulk-dedupe",
                     "owner-gate-raw-path-hash-publication",
                     "portvs-handoff-out-of-scope"):
            self.assertIn(gate, predicates)
        # Nothing is missing in this fixture: no missing-input blockers.
        self.assertNotIn("private-evidence-dir-missing", predicates)
        self.assertNotIn("media-ark-manifest-missing", predicates)
        self.assertNotIn("media-ark-index-missing", predicates)

    def test_markdown_receipt_is_generated_and_clean(self) -> None:
        self._run()
        text = self.docs_out.read_text(encoding="utf-8")
        self.assertIn("GENERATED", text)
        self.assertIn("Processed atoms: **5**", text)
        self.assertIn("Duplicate groups: **1**", text)
        self.assertIn("Candidates: **1**", text)
        self.assertNotIn(self.sha_a, text)
        self.assertNotIn(PRIVATE_HOME, text)


class TestPrivateDirReadOnly(PhotosUniverseFixture):
    def _snapshot(self):
        snap = {}
        for dirpath, _dirnames, filenames in os.walk(self.evidence):
            for name in filenames:
                path = Path(dirpath) / name
                stat = path.stat()
                snap[str(path.relative_to(self.evidence))] = (
                    stat.st_size, stat.st_mtime_ns)
        return snap

    def test_run_leaves_private_dir_untouched(self) -> None:
        before = self._snapshot()
        self._run()
        after = self._snapshot()
        self.assertEqual(before, after)
        # Nothing was written into the evidence dir either.
        self.assertEqual(sorted(p.name for p in self.evidence.iterdir()),
                         sorted(before.keys()))

    def test_dry_run_writes_nothing(self) -> None:
        self._run(["--dry-run"])
        self.assertFalse(self.aggregate_out.exists())
        self.assertFalse(self.docs_out.exists())


class TestMissingInputs(unittest.TestCase):
    def test_missing_everything_reports_blockers_and_zero_counts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            out = root / "reports"
            docs = root / "docs.md"
            rc = pu.main([
                "--manifest", str(root / "no-manifest.json"),
                "--index", str(root / "no-index.jsonl"),
                "--aggregate-out", str(out),
                "--docs-out", str(docs),
            ])
            self.assertEqual(rc, 0)
            agg = json.loads(
                (out / "photos-universe-aggregate.json")
                .read_text(encoding="utf-8"))
            self.assertEqual(agg["inventory"]["total"], 0)
            predicates = [b["predicate"] for b in agg["blockers"]]
            for expected in ("private-evidence-dir-not-configured",
                             "media-ark-manifest-missing",
                             "media-ark-index-missing",
                             "no-processed-records"):
                self.assertIn(expected, predicates)

    def test_missing_evidence_dir_reports_blocker(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            out = root / "reports"
            rc = pu.main([
                "--private-evidence-dir", str(root / "absent-evidence"),
                "--manifest", str(root / "no-manifest.json"),
                "--index", str(root / "no-index.jsonl"),
                "--aggregate-out", str(out),
                "--docs-out", str(root / "docs.md"),
            ])
            self.assertEqual(rc, 0)
            agg = json.loads(
                (out / "photos-universe-aggregate.json")
                .read_text(encoding="utf-8"))
            predicates = [b["predicate"] for b in agg["blockers"]]
            self.assertIn("private-evidence-dir-missing", predicates)
            self.assertNotIn("private-evidence-dir-not-configured", predicates)

    def test_unknown_predicate_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            config = root / "config.json"
            config.write_text(json.dumps({
                "photos-universe": {
                    "candidate_predicates": ["image", "bogus-predicate"],
                },
            }), encoding="utf-8")
            with self.assertRaises(SystemExit):
                pu.main(["--config", str(config),
                         "--manifest", str(root / "m.json"),
                         "--index", str(root / "i.jsonl"),
                         "--aggregate-out", str(root / "reports"),
                         "--docs-out", str(root / "docs.md")])


class TestCli(PhotosUniverseFixture):
    def test_json_report_prints_valid_json(self) -> None:
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = self._run(["--json-report", "--dry-run"])
        self.assertEqual(rc, 0)
        payload = json.loads(buf.getvalue())
        self.assertEqual(payload["inventory"]["total"], 5)

    def test_help_exits_zero(self) -> None:
        with self.assertRaises(SystemExit) as ctx:
            pu.main(["--help"])
        self.assertEqual(ctx.exception.code, 0)

    def test_sample_banner(self) -> None:
        self._run(["--sample"])
        text = self.docs_out.read_text(encoding="utf-8")
        self.assertIn("Sample receipt", text)
        self.assertIn("test fixture", text)

    def test_config_section_is_read(self) -> None:
        config = self.root / "config.json"
        config.write_text(json.dumps({
            "photos-universe": {
                "private_evidence_dir": str(self.evidence),
                "aggregate_out": str(self.aggregate_out),
                "candidate_predicates": ["image"],
            },
        }), encoding="utf-8")
        rc = pu.main([
            "--config", str(config),
            "--manifest", str(self.manifest_path),
            "--index", str(self.index_path),
            "--docs-out", str(self.docs_out),
        ])
        self.assertEqual(rc, 0)
        agg = json.loads(
            (self.aggregate_out / "photos-universe-aggregate.json")
            .read_text(encoding="utf-8"))
        # With only the image predicate, A, A-dup and B all qualify.
        self.assertEqual(agg["triptych_candidates"]["count"], 3)
        self.assertEqual(agg["triptych_candidates"]["predicates"], ["image"])

    def test_example_config_loads_and_has_photos_universe_section(self) -> None:
        repo_root = Path(__file__).resolve().parents[1]
        example = repo_root / ".config" / "process-captures.example.json"
        self.assertTrue(example.exists())
        config = json.loads(example.read_text(encoding="utf-8"))
        section = config.get("photos-universe")
        self.assertIsInstance(section, dict)
        self.assertIn("private_evidence_dir", section)
        self.assertIn("aggregate_out", section)
        self.assertIn("candidate_predicates", section)
        # The pipeline's own config loader must still accept the file.
        from src.media_ark import process_captures as pc
        loaded = pc.load_config_file(str(example))
        self.assertEqual(loaded["photos-universe"], section)


class TestIndexFileRespected(unittest.TestCase):
    """Regression: --index must read the file it names (PR #63 review).

    Before the fix, collect_records passed only index_path.parent to
    load_index_records, which always opened <out>/index.jsonl -- so a
    --index naming snapshot.jsonl silently read the wrong file (or
    nothing) while index_present still reported true.
    """

    def test_named_index_file_is_read_not_index_jsonl(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            out_root = root / "out"
            out_root.mkdir()
            (out_root / "manifest.json").write_text(
                json.dumps({"processed": {}, "duplicates": {}}),
                encoding="utf-8")
            sha_decoy = _sha(b"decoy-content")
            sha_named = _sha(b"named-content")
            # Decoy index.jsonl: a qualifying image row for another file.
            (out_root / "index.jsonl").write_text(
                json.dumps(_index_row(
                    sha_decoy[:12], f"{PRIVATE_DIR}/IMG_decoy.jpg",
                    f"{PRIVATE_HOME}/x.jpg", sha_decoy, "image",
                    "processed", "2026-06-29T18:24:31Z",
                    thumbnail="t.jpg", ocr_text="decoy")) + "\n",
                encoding="utf-8")
            # The file --index actually names: one qualifying image row.
            (out_root / "snapshot.jsonl").write_text(
                json.dumps(_index_row(
                    sha_named[:12], f"{PRIVATE_DIR}/IMG_named.jpg",
                    f"{PRIVATE_HOME}/y.jpg", sha_named, "image",
                    "processed", "2026-07-04T12:00:00Z",
                    thumbnail="t.jpg", ocr_text="named")) + "\n",
                encoding="utf-8")
            reports = root / "reports"
            rc = pu.main([
                "--manifest", str(out_root / "manifest.json"),
                "--index", str(out_root / "snapshot.jsonl"),
                "--aggregate-out", str(reports),
                "--docs-out", str(root / "docs.md"),
            ])
            self.assertEqual(rc, 0)
            agg = json.loads(
                (reports / "photos-universe-aggregate.json")
                .read_text(encoding="utf-8"))
            # Only the named file's row was read (the decoy would make 2).
            self.assertEqual(agg["inventory"]["total"], 1)
            payload = json.loads(
                (reports / "portvs-candidates.json")
                .read_text(encoding="utf-8"))
            self.assertEqual(len(payload["candidates"]), 1)
            self.assertEqual(
                payload["candidates"][0]["candidate_id"],
                pu.stable_candidate_id(
                    sha_named[:12], "processed",
                    pu._file_key(f"{PRIVATE_DIR}/IMG_named.jpg")))


class TestOutputPathGuard(PhotosUniverseFixture):
    """Regression: outputs must never land inside the private evidence dir
    (PR #63 review). _write_text replaces any existing file at the path,
    so an unguarded --docs-out inside the evidence dir would overwrite
    private evidence, contradicting the read-only guarantee.
    """

    def _base_args(self):
        return [
            "--private-evidence-dir", str(self.evidence),
            "--manifest", str(self.manifest_path),
            "--index", str(self.index_path),
        ]

    def test_docs_out_inside_evidence_dir_rejected(self) -> None:
        target = self.evidence / "receipt.md"
        with self.assertRaises(SystemExit):
            pu.main(self._base_args() + [
                "--aggregate-out", str(self.aggregate_out),
                "--docs-out", str(target),
            ])
        self.assertFalse(target.exists())
        self.assertEqual(sorted(p.name for p in self.evidence.iterdir()),
                         ["IMG_20260629_182431.jpg",
                          "IMG_20260704_120000.png",
                          "VID_20260801_090000.mp4"])

    def test_aggregate_out_inside_evidence_dir_rejected(self) -> None:
        target = self.evidence / "reports"
        with self.assertRaises(SystemExit):
            pu.main(self._base_args() + [
                "--aggregate-out", str(target),
                "--docs-out", str(self.docs_out),
            ])
        self.assertFalse(target.exists())

    def test_aggregate_out_equal_to_evidence_dir_rejected(self) -> None:
        with self.assertRaises(SystemExit):
            pu.main(self._base_args() + [
                "--aggregate-out", str(self.evidence),
                "--docs-out", str(self.docs_out),
            ])


class TestPerFileCandidateTokens(PhotosUniverseFixture):
    """Regression: duplicate files must get distinct candidate tokens
    (PR #63 review). Before the fix the token covered only record id +
    status, which a canonical file and its duplicate share -- so with
    predicates omitting not-duplicate (e.g. ["image"]) the hand-off
    listed two indistinguishable entries for one token.
    """

    def test_duplicate_files_get_distinct_tokens(self) -> None:
        config = self.root / "config.json"
        config.write_text(json.dumps({
            "photos-universe": {
                "private_evidence_dir": str(self.evidence),
                "aggregate_out": str(self.aggregate_out),
                "candidate_predicates": ["image"],
            },
        }), encoding="utf-8")
        rc = pu.main([
            "--config", str(config),
            "--manifest", str(self.manifest_path),
            "--index", str(self.index_path),
            "--docs-out", str(self.docs_out),
        ])
        self.assertEqual(rc, 0)
        payload = json.loads(
            (self.aggregate_out / "portvs-candidates.json")
            .read_text(encoding="utf-8"))
        # A, A-duplicate and B all qualify under ["image"].
        self.assertEqual(len(payload["candidates"]), 3)
        ids = [c["candidate_id"] for c in payload["candidates"]]
        self.assertEqual(len(set(ids)), 3)
        self.assertEqual(set(ids), {
            pu.stable_candidate_id(
                self.sha_a[:12], "processed",
                pu._file_key(f"{PRIVATE_DIR}/IMG_a.jpg")),
            pu.stable_candidate_id(
                self.sha_a[:12], "duplicate",
                pu._file_key(f"{PRIVATE_DIR}/IMG_a_copy.jpg")),
            pu.stable_candidate_id(
                self.sha_b[:12], "processed",
                pu._file_key(f"{PRIVATE_DIR}/IMG_b.jpg")),
        })


class TestDerivedInputPaths(unittest.TestCase):
    """Regression: --manifest/--index default to the configured pipeline
    out directory (PR #63 review). The example config sets the
    pipeline's out to .capture-automation, but the generator kept
    looking in .media-ark/ -- so the documented --config invocation
    produced an empty receipt with missing-input blockers.
    """

    def _one_record_inputs(self, pipe_out: Path) -> None:
        sha = _sha(b"derived-content")
        manifest = {"processed": {
            f"{PRIVATE_DIR}/IMG_x.jpg": _manifest_entry(
                f"{PRIVATE_HOME}/x.jpg", sha, "processed",
                processed_at="2026-07-04T12:05:00Z"),
        }, "duplicates": {}}
        (pipe_out / "manifest.json").write_text(
            json.dumps(manifest), encoding="utf-8")
        (pipe_out / "index.jsonl").write_text(
            json.dumps(_index_row(
                sha[:12], f"{PRIVATE_DIR}/IMG_x.jpg",
                f"{PRIVATE_HOME}/x.jpg", sha, "image", "processed",
                "2026-07-04T12:00:00Z",
                thumbnail="t.jpg", ocr_text="derived")) + "\n",
            encoding="utf-8")

    def test_config_out_supplies_manifest_and_index(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pipe_out = root / ".capture-automation"
            pipe_out.mkdir()
            self._one_record_inputs(pipe_out)
            reports = root / "reports"
            config = root / "config.json"
            config.write_text(json.dumps({
                "out": str(pipe_out),
                "photos-universe": {"aggregate_out": str(reports)},
            }), encoding="utf-8")
            rc = pu.main([
                "--config", str(config),
                "--docs-out", str(root / "docs.md"),
            ])
            self.assertEqual(rc, 0)
            agg = json.loads(
                (reports / "photos-universe-aggregate.json")
                .read_text(encoding="utf-8"))
            self.assertEqual(agg["inventory"]["total"], 1)
            predicates = [b["predicate"] for b in agg["blockers"]]
            self.assertNotIn("media-ark-manifest-missing", predicates)
            self.assertNotIn("media-ark-index-missing", predicates)
            # The index row is rich (thumbnail + OCR): the record qualifies.
            self.assertEqual(agg["triptych_candidates"]["count"], 1)

    def test_explicit_cli_index_overrides_derived_path(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pipe_out = root / ".capture-automation"
            pipe_out.mkdir()
            self._one_record_inputs(pipe_out)
            reports = root / "reports"
            config = root / "config.json"
            config.write_text(json.dumps({
                "out": str(pipe_out),
                "photos-universe": {"aggregate_out": str(reports)},
            }), encoding="utf-8")
            rc = pu.main([
                "--config", str(config),
                "--index", str(root / "no-such-index.jsonl"),
                "--docs-out", str(root / "docs.md"),
            ])
            self.assertEqual(rc, 0)
            agg = json.loads(
                (reports / "photos-universe-aggregate.json")
                .read_text(encoding="utf-8"))
            # Manifest still found (derived); the derived index was NOT
            # read -- the record is manifest-only, so no candidate.
            self.assertEqual(agg["inventory"]["total"], 1)
            self.assertEqual(agg["triptych_candidates"]["count"], 0)
            predicates = [b["predicate"] for b in agg["blockers"]]
            self.assertIn("media-ark-index-missing", predicates)
            self.assertNotIn("media-ark-manifest-missing", predicates)


if __name__ == "__main__":
    unittest.main()
