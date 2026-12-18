"""Offline checks for the same queue runner used by GitHub Actions."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import ig_publish
import run_queue


class ReelAIDisclosureTests(unittest.TestCase):
    def run_entry(self, extra, *, error=None):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            queue = root / "queue"
            queue.mkdir()
            data = {
                "id": "test", "type": "reel", "account": "test",
                "status": "pending", "media": ["media/reel.mp4"],
            }
            data.update(extra)
            path = queue / "test.json"
            path.write_text(json.dumps(data))
            account = ig_publish.Account("test", "ig-test", "dummy")
            responses = [
                {"data": [{"quota_usage": 0, "config": {"quota_total": 50}}]},
                {"error": {"message": error}} if error else {"id": "container-test"},
                {"status_code": "FINISHED"},
                {"id": "media-test"},
            ]
            with (
                patch.dict(run_queue.os.environ, {"PAGES_BASE_URL": "https://example.invalid"}),
                patch.object(run_queue, "REPO_DIR", root),
                patch.object(run_queue, "QUEUE_DIR", queue),
                patch.object(run_queue, "_commit_and_push"),
                patch.object(run_queue, "_claim_entry", return_value=True),
                patch.object(run_queue, "_log"),
                patch.object(run_queue.Account, "from_env", return_value=account),
                patch.object(run_queue.requests, "head", return_value=Mock(status_code=200)) as head,
                patch.object(ig_publish.requests, "request", side_effect=[
                    Mock(**{"json.return_value": value}) for value in responses
                ]) as request,
            ):
                run_queue.main()
            return json.loads(path.read_text()), request.call_args_list, head.call_count

    def test_flag_only_on_reel_container_preserving_cover_and_trial(self):
        result, req, _ = self.run_entry({
            "is_ai_generated": True, "caption": "Caption", "cover": "media/cover.jpg",
            "trial": True, "share_to_feed": False,
        })
        self.assertEqual(result["status"], "done")
        self.assertEqual(result["media_id"], "media-test")
        self.assertEqual([c.args for c in req], [
            ("GET", "https://graph.instagram.com/v21.0/ig-test/content_publishing_limit"),
            ("POST", "https://graph.instagram.com/v21.0/ig-test/media"),
            ("GET", "https://graph.instagram.com/v21.0/container-test"),
            ("POST", "https://graph.instagram.com/v21.0/ig-test/media_publish"),
        ])
        params = req[1].kwargs["params"]
        self.assertEqual(params["is_ai_generated"], "true")
        self.assertEqual(params["media_type"], "REELS")
        self.assertEqual(params["caption"], "Caption")
        self.assertEqual(params["cover_url"], "https://example.invalid/media/cover.jpg")
        self.assertEqual(params["share_to_feed"], "false")
        self.assertEqual(json.loads(params["trial_params"]), {"graduation_strategy": "MANUAL"})
        for i in (0, 2, 3):
            self.assertNotIn("is_ai_generated", req[i].kwargs["params"])

    def test_old_and_explicit_false_reels_unchanged(self):
        for extra in ({}, {"is_ai_generated": False}):
            with self.subTest(extra=extra):
                result, req, _ = self.run_entry(extra)
                self.assertEqual(result["status"], "done")
                self.assertTrue(all("/v21.0/" in call.args[1] for call in req))
                self.assertNotIn("is_ai_generated", req[1].kwargs["params"])

    def test_strings_numbers_null_and_other_media_fail_before_media_requests(self):
        for extra in (
            {"is_ai_generated": "false"}, {"is_ai_generated": "true"},
            {"is_ai_generated": 1}, {"is_ai_generated": None},
            {"type": "photo", "is_ai_generated": True},
        ):
            with self.subTest(extra=extra):
                result, req, head = self.run_entry(extra)
                self.assertEqual(result["status"], "failed")
                self.assertIn("is_ai_generated", result["error"])
                self.assertEqual(len(req), 1)  # Normal quota check only.
                self.assertEqual(head, 0)

    def test_container_error_stops_without_unlabeled_fallback(self):
        result, req, _ = self.run_entry(
            {"is_ai_generated": True}, error="AI option rejected"
        )
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["error"], "AI option rejected")
        self.assertEqual(len(req), 2)
        self.assertEqual(req[1].kwargs["params"]["is_ai_generated"], "true")

    def test_draft_is_not_published(self):
        result, req, head = self.run_entry({"is_ai_generated": True, "status": "draft"})
        self.assertEqual(result["status"], "draft")
        self.assertEqual(req, [])
        self.assertEqual(head, 0)


if __name__ == "__main__":
    unittest.main()
