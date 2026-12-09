"""Camera feeds page: listing, safe read-only serving with byte ranges, sign-in required."""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings
from django.urls import reverse

BYTES = bytes(range(256)) * 8  # 2048 bytes, enough to test ranges


class FeedsTests(TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "media"
        files = [
            "clips/normal-traffic.camera-west.v0.mp4",
            "clips/normal-traffic.camera-east.v0.mp4",
            "clips/normal-traffic.camera-west.v0.labels.json",
            "simulated-feeds/simulated/car-breakdown.camera-west.v0.mp4",
            "simulated-feeds/phase05-two-camera/signal-queue.camera-east.v0.mp4",
            "other/secret.mp4",
        ]
        for name in files:
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(BYTES)
        (Path(self.tmp.name) / "outside.mp4").write_bytes(b"outside")
        self.override = override_settings(FEEDS_ROOT=self.root)
        self.override.enable()
        self.addCleanup(self.override.disable)
        self.user = get_user_model().objects.create_user("feeds-viewer", password="test-only")
        self.client.force_login(self.user)

    def test_page_lists_mp4_files_grouped_by_folder(self):
        response = self.client.get(reverse("junction-feeds"))
        self.assertEqual(response.status_code, 200)
        folders = [g["folder"] for g in response.context["groups"]]
        self.assertEqual(folders, ["clips", "simulated-feeds/phase05-two-camera", "simulated-feeds/simulated"])
        self.assertEqual(response.context["feed_count"], 4)
        self.assertContains(response, 'data-testid="feed-video"', count=4)
        self.assertContains(response, "01 Normal conditions")
        self.assertContains(response, "/junction/feeds/media/clips/normal-traffic.camera-west.v0.mp4")
        self.assertNotContains(response, "labels.json")
        self.assertNotContains(response, "secret.mp4")
        self.assertContains(response, 'data-testid="nav-junction-feeds-link"')
        self.assertRegex(response.content.decode(), r'data-testid="nav-junction-feeds-link"\s+aria-current="page"')

    def test_empty_state_when_no_folder_exists(self):
        with override_settings(FEEDS_ROOT=Path(self.tmp.name) / "nothing"):
            response = self.client.get(reverse("junction-feeds"))
        self.assertContains(response, 'data-testid="feeds-empty"')

    def test_pages_require_sign_in_like_other_junction_pages(self):
        anonymous = Client()
        response = anonymous.get("/junction/feeds")
        self.assertRedirects(response, "/login/?next=%2Fjunction%2Ffeeds", fetch_redirect_response=False)
        response = anonymous.get("/junction/feeds/media/clips/normal-traffic.camera-west.v0.mp4")
        self.assertEqual(response.status_code, 302)

    def test_serves_whole_file_with_range_support(self):
        url = "/junction/feeds/media/clips/normal-traffic.camera-west.v0.mp4"
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "video/mp4")
        self.assertEqual(response["Accept-Ranges"], "bytes")
        self.assertEqual(b"".join(response.streaming_content), BYTES)
        ranged = self.client.get(url, HTTP_RANGE="bytes=10-19")
        self.assertEqual(ranged.status_code, 206)
        self.assertEqual(ranged["Content-Range"], f"bytes 10-19/{len(BYTES)}")
        self.assertEqual(b"".join(ranged.streaming_content), BYTES[10:20])
        tail = self.client.get(url, HTTP_RANGE="bytes=-5")
        self.assertEqual(b"".join(tail.streaming_content), BYTES[-5:])
        open_end = self.client.get(url, HTTP_RANGE="bytes=2040-")
        self.assertEqual(b"".join(open_end.streaming_content), BYTES[2040:])
        self.assertEqual(self.client.get(url, HTTP_RANGE="bytes=5000-").status_code, 416)
        self.assertEqual(self.client.get(url, HTTP_RANGE="bytes=abc").status_code, 416)

    def test_nested_simulated_feed_is_served(self):
        response = self.client.get("/junction/feeds/media/simulated-feeds/simulated/car-breakdown.camera-west.v0.mp4")
        self.assertEqual(response.status_code, 200)
        response.close()

    def test_path_traversal_and_other_files_are_not_found(self):
        bad = [
            "clips/../../outside.mp4",
            "clips/%2e%2e/%2e%2e/outside.mp4",
            "clips/..%2f..%2foutside.mp4",
            "simulated-feeds/../clips/normal-traffic.camera-west.v0.mp4",
            "other/secret.mp4",
            "clips/normal-traffic.camera-west.v0.labels.json",
            "clips/missing.mp4",
            "clips//normal-traffic.camera-west.v0.mp4",
            "clips\\normal-traffic.camera-west.v0.mp4",
            "clips/./normal-traffic.camera-west.v0.mp4",
            "C:/Windows/win.mp4",
            "clips",
            "clips/",
        ]
        for path in bad:
            with self.subTest(path=path):
                self.assertEqual(self.client.get("/junction/feeds/media/" + path).status_code, 404)

    def test_symlink_leaving_the_folder_is_refused(self):
        link = self.root / "clips" / "escape.mp4"
        try:
            os.symlink(Path(self.tmp.name) / "outside.mp4", link)
        except (OSError, NotImplementedError):
            self.skipTest("symlinks are not available here")
        self.assertEqual(self.client.get("/junction/feeds/media/clips/escape.mp4").status_code, 404)

    def test_only_get_and_head(self):
        response = self.client.post("/junction/feeds/media/clips/normal-traffic.camera-west.v0.mp4")
        self.assertIn(response.status_code, (403, 405))
