"""GoogleProvider `region`: a Vertex Express key sent to a project's regional/global endpoint.

Oracle (2026-10-13, real calls): gemini-4-argon 404s on the Express default
(aiplatform.googleapis.com/v1/publishers/google/models) and answers 200 on
/v1/projects/<project>/locations/global/publishers/google/models with the same key.
"""
import os
import unittest
from unittest.mock import patch

import providers
import run_benchmark


class GoogleRegionTests(unittest.TestCase):
    def test_express_key_without_region_keeps_the_default_endpoint(self):
        with patch.dict(os.environ, {"GOOGLE_API_KEY": "k"}, clear=True):
            p = providers.GoogleProvider("gemini-3.8-flash")
        self.assertEqual(p.base_url, providers.GoogleProvider.VERTEX_EXPRESS)
        self.assertEqual(p.route, "vertex-express")

    def test_region_moves_the_key_to_the_project_endpoint(self):
        with patch.dict(os.environ, {"GOOGLE_API_KEY": "k", "GOOGLE_CLOUD_PROJECT": "123"}, clear=True):
            p = providers.GoogleProvider("gemini-4-argon", region="global")
        self.assertEqual(p.base_url,
                         "https://aiplatform.googleapis.com/v1/projects/123/locations/global/publishers/google/models")
        self.assertEqual(p.route, "vertex-express")

    def test_region_without_a_project_fails_before_the_run(self):
        with patch.dict(os.environ, {"GOOGLE_API_KEY": "k"}, clear=True):
            with self.assertRaises(ValueError):
                providers.GoogleProvider("gemini-4-argon", region="global")

    def test_the_gemini_4_rows_reach_the_adapter_with_their_region(self):
        # gemini-4-carbon: same oracle, re-measured 2026-11-10 (200 on global, modelVersion gemini-4-carbon).
        for key in ("gemini-4-argon", "gemini-4-carbon"):
            with self.subTest(key=key):
                row = dict(run_benchmark.load_model(key), rates_valid_until=None)
                with patch.dict(os.environ, {"GOOGLE_API_KEY": "k", "GOOGLE_CLOUD_PROJECT": "123"}, clear=True):
                    p = run_benchmark.make_provider(row)
                self.assertIn("/projects/123/locations/global/", p.base_url)
                self.assertTrue(p.base_url.endswith("/publishers/google/models"))

    def test_expired_rates_refuse_to_start(self):
        row = dict(run_benchmark.load_model("gemini-4-argon"), rates_valid_until="2026-01-01")
        with patch.dict(os.environ, {"GOOGLE_API_KEY": "k", "GOOGLE_CLOUD_PROJECT": "123"}, clear=True):
            with self.assertRaises(ValueError):
                run_benchmark.make_provider(row)

    def test_rates_still_in_force_start_normally(self):
        row = dict(run_benchmark.load_model("gemini-4-argon"), rates_valid_until="2999-12-31")
        with patch.dict(os.environ, {"GOOGLE_API_KEY": "k", "GOOGLE_CLOUD_PROJECT": "123"}, clear=True):
            self.assertIsNotNone(run_benchmark.make_provider(row))


if __name__ == "__main__":
    unittest.main()
