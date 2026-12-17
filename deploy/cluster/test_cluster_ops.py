"""Offline tests, using a simulated Mongo dump. No running database or deployment required."""
import argparse
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, mock

from deploy.cluster import compare_load, snapshot


class ClusterOpsTests(TestCase):
    def test_isolated_stage_and_corrupt_archive_rejection(self):
        with TemporaryDirectory() as td:
            root = Path(td)
            args = argparse.Namespace(directory=root/"backup", writers_stopped=False,
                                      database="movo", mongo_config=root/"config")
            args.mongo_config.write_text("test config")
            for key in snapshot.SOURCES:
                source = root/key
                source.mkdir()
                (source/"sample").write_text(key)
                setattr(args, key, source)
            with self.assertRaises(ValueError):
                snapshot.backup(args)
            args.writers_stopped = True

            def dump(cmd, *, check):
                self.assertTrue(check)
                self.assertIn("--db=movo", cmd)
                (args.directory/"mongo.archive.gz").write_bytes(b"dump")

            with mock.patch.object(snapshot.subprocess, "run", side_effect=dump):
                snapshot.backup(args)
            snapshot.stage(args.directory, root/"stage")
            for key in snapshot.SOURCES:
                self.assertEqual((root/"stage"/key/"sample").read_text(), key)
            with self.assertRaises(FileExistsError):
                snapshot.stage(args.directory, root/"stage")
            (args.directory/"mongo.archive.gz").write_bytes(b"changed")
            with self.assertRaises(ValueError):
                snapshot.stage(args.directory, root/"corrupt")
            self.assertFalse((root/"corrupt").exists())

    def test_incomplete_dump_cannot_be_restored(self):
        with TemporaryDirectory() as td:
            with self.assertRaises(FileNotFoundError):
                snapshot.verify(Path(td))

    def setUp(self):
        self.samples = [
            {"group": group, "request_id": f"{kind}{i}", "kind": kind, "status": "ok",
             "queue_ms": 10, "ttft_ms": 100, "mongo_reads": 4, "model_limits": 0, "violations": 0}
            for group in compare_load.GROUPS for kind in compare_load.KINDS
            for i in range(2 if group == "dual" else 1)
        ]
        self.thresholds = dict(seconds=60, min_completion=.99, max_latency_ratio=1.1, min_throughput_ratio=1.2)

    def test_capacity_and_invariant(self):
        result = compare_load.compare(self.samples, **self.thresholds)
        self.assertEqual(result["issues"], [])
        self.assertEqual(result["groups"]["dual"]["total"]["completed_per_min"], 8)
        self.samples[-1]["violations"] = 1
        self.assertIn("transition: invariant violation", compare_load.compare(self.samples, **self.thresholds)["issues"])

    def test_missing_samples_limits_and_duplicate_requests(self):
        self.samples[0]["status"] = "rejected"
        issues = compare_load.compare(self.samples[:-4], **self.thresholds)["issues"]
        self.assertIn("single/short: insufficient completion", issues)
        self.assertIn("transition: no samples", issues)
        with self.assertRaises(ValueError):
            compare_load.compare(self.samples + self.samples, **self.thresholds)
