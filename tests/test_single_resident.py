from __future__ import annotations

import json
import multiprocessing
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests.test_sqlite_faiss_consistency_regression import common

import memory_service


def _resident_process(config_path: str, entered, release, derived_touched) -> None:
    common.CONFIG_PATH = Path(config_path)

    def mark_derived_touch(*args, **kwargs):
        derived_touched.set()

    def hold_initial_snapshot(folder):
        entered.set()
        release.wait(10)
        return {}

    def stop_after_initial_snapshot(seconds):
        raise KeyboardInterrupt

    with (
        mock.patch.object(memory_service, "ensure_schema", side_effect=mark_derived_touch),
        mock.patch.object(memory_service, "snapshot", side_effect=hold_initial_snapshot),
        mock.patch.object(memory_service, "successful_source_versions", return_value={}),
        mock.patch.object(memory_service, "ingest_file", side_effect=mark_derived_touch),
        mock.patch.object(memory_service, "rebuild_faiss", side_effect=mark_derived_touch),
        mock.patch.object(memory_service.time, "sleep", side_effect=stop_after_initial_snapshot),
    ):
        memory_service.resident(False)


class SingleResidentRegressionTest(unittest.TestCase):
    def test_second_process_cannot_enter_resident_mode_concurrently(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            temp = Path(temporary_directory)
            config_path = temp / "config.json"
            config_path.write_text(
                json.dumps(
                    {
                        "conversation_dir": str(temp / "conversations"),
                        "db_path": str(temp / "data" / "memory.db"),
                        "faiss_index_path": str(temp / "index" / "memory.faiss"),
                        "faiss_ids_path": str(temp / "index" / "chunk_ids.json"),
                        "lmstudio_embeddings_url": "http://127.0.0.1:1/unused",
                        "embedding_model": "deterministic-test-stub",
                        "poll_seconds": 1,
                        "chunk_chars": 1800,
                        "chunk_overlap": 200,
                        "hybrid_semantic_weight": 0.7,
                        "hybrid_keyword_weight": 0.3,
                        "default_top_k": 8,
                    }
                ),
                encoding="utf-8",
            )

            context = multiprocessing.get_context("spawn")
            first_entered, second_entered = context.Event(), context.Event()
            release_first, release_second = context.Event(), context.Event()
            first_touched, second_touched = context.Event(), context.Event()
            first = context.Process(
                target=_resident_process,
                args=(str(config_path), first_entered, release_first, first_touched),
            )
            second = context.Process(
                target=_resident_process,
                args=(str(config_path), second_entered, release_second, second_touched),
            )
            try:
                first.start()
                self.assertTrue(first_entered.wait(5), "first resident did not enter")
                second.start()
                second_was_permitted = second_entered.wait(2)
            finally:
                release_first.set()
                release_second.set()
                first.join(5)
                second.join(5)
                if first.is_alive(): first.terminate(); first.join(5)
                if second.is_alive(): second.terminate(); second.join(5)

            third_entered, release_third, third_touched = (
                context.Event(), context.Event(), context.Event())
            third = context.Process(
                target=_resident_process,
                args=(str(config_path), third_entered, release_third, third_touched),
            )
            try:
                third.start()
                ownership_reacquired = third_entered.wait(5)
            finally:
                release_third.set()
                third.join(5)
                if third.is_alive(): third.terminate(); third.join(5)

            self.assertTrue(first_touched.is_set())
            self.assertFalse(
                second_was_permitted,
                "a second independent process entered resident mode while the first owned it",
            )
            self.assertFalse(
                second_touched.is_set(),
                "the rejected second resident touched schema, ingestion, or index work",
            )
            self.assertTrue(ownership_reacquired, "ownership remained stale after clean release")
            self.assertTrue(third_touched.is_set())
            self.assertEqual(first.exitcode, 0)
            self.assertEqual(second.exitcode, 0)
            self.assertEqual(third.exitcode, 0)
            self.assertFalse((temp / "data" / "memory.db").exists())
            self.assertFalse((temp / "index" / "memory.faiss").exists())

    def test_resident_lock_is_released_after_exception(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            temp = Path(temporary_directory)
            config_path = temp / "config.json"
            config_path.write_text(
                json.dumps(
                    {
                        "conversation_dir": str(temp / "conversations"),
                        "db_path": str(temp / "data" / "memory.db"),
                        "faiss_index_path": str(temp / "index" / "memory.faiss"),
                        "faiss_ids_path": str(temp / "index" / "chunk_ids.json"),
                        "lmstudio_embeddings_url": "http://127.0.0.1:1/unused",
                        "embedding_model": "deterministic-test-stub",
                        "poll_seconds": 1,
                        "chunk_chars": 1800,
                        "chunk_overlap": 200,
                        "hybrid_semantic_weight": 0.7,
                        "hybrid_keyword_weight": 0.3,
                        "default_top_k": 8,
                    }
                ),
                encoding="utf-8",
            )
            original_config_path = common.CONFIG_PATH
            common.CONFIG_PATH = config_path
            try:
                with (
                    mock.patch.object(memory_service, "ensure_schema"),
                    mock.patch.object(memory_service, "successful_source_versions", return_value={}),
                    mock.patch.object(
                        memory_service, "snapshot",
                        side_effect=RuntimeError("deliberate resident exception"),
                    ),
                ):
                    with self.assertRaisesRegex(RuntimeError, "deliberate resident exception"):
                        memory_service.resident(False)

                reacquired = memory_service.acquire_resident_lock()
                self.assertIsNotNone(reacquired, "resident lock remained held after exception")
                memory_service.release_resident_lock(reacquired)
            finally:
                common.CONFIG_PATH = original_config_path


if __name__ == "__main__":
    unittest.main()
