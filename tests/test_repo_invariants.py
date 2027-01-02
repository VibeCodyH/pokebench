"""Repo-wide structural invariants for models.yaml, docker/Dockerfile, and shared schemas.

Catches hand-synced drift that previously required manual backfills or broke container runs:
- docker/Dockerfile missing a harness file tracked in run_benchmark.HARNESS_FILES (e.g. xai_auth.py).
- models.yaml rows with duplicate keys, unknown/misspelled fields, missing display_name
  (caused backfills in 1d289bc and #80), or provider-only options placed on an adapter that
  silently ignores them (e.g. cache_read_cost_per_mtok on an unsupported provider).
- test_providers.py duplicating SCHEMA instead of importing qwen_red.SCHEMA.
"""
import os
from pathlib import Path
import re
import tempfile
import time
import unittest
from unittest.mock import patch

import yaml

import chatgpt_auth
import qwen_red
import run_benchmark
import test_providers
import xai_auth


ROOT = Path(__file__).resolve().parent.parent
TEMPLATE_KEYS = frozenset({"openai-template"})


def _dockerfile_copied_files(dockerfile: Path) -> set[str]:
    """Parse COPY instructions in a Dockerfile, honoring backslash line continuations."""
    joined = re.sub(r"\\\n", " ", dockerfile.read_text(encoding="utf-8"))
    copied: set[str] = set()
    for line in joined.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or not stripped.startswith("COPY "):
            continue
        tokens = [tok for tok in stripped.split()[1:] if not tok.startswith("--")]
        if len(tokens) >= 2:
            copied.update(tokens[:-1])
    return copied


def validate_registry_rows(rows: list[dict]) -> list[str]:
    """Return human-readable invariant violations across a parsed models.yaml list."""
    errors: list[str] = []
    seen_keys: set[str] = set()
    for index, row in enumerate(rows):
        if not isinstance(row, dict):
            errors.append(f"row {index}: expected mapping, got {type(row).__name__}")
            continue
        key = row.get("key")
        if not isinstance(key, str) or not key.strip():
            errors.append(f"row {index}: key must be a nonempty string")
            continue
        if key in seen_keys:
            errors.append(f"{key}: duplicate key in models.yaml")
        seen_keys.add(key)

        unknown = sorted(set(row) - run_benchmark.KNOWN_MODEL_FIELDS)
        if unknown:
            errors.append(f"{key}: unknown models.yaml field(s) {unknown}")

        try:
            model = run_benchmark._normalize_model(row, key)
        except ValueError as exc:
            errors.append(str(exc))
            continue

        provider = model["provider"]

        if key not in TEMPLATE_KEYS:
            display_name = row.get("display_name")
            if not isinstance(display_name, str) or not display_name.strip():
                errors.append(f"{key}: display_name must be a nonempty string")

        for field, allowed in run_benchmark.PROVIDER_ONLY_FIELDS.items():
            if row.get(field) is not None and provider not in allowed:
                errors.append(
                    f"{key}: {field} is ignored by provider {provider!r} "
                    f"(supported only by {sorted(allowed)})"
                )

        has_lp_tokens = row.get("long_prompt_tokens") is not None
        has_lp_mult = row.get("long_prompt_rate_multiplier") is not None
        if has_lp_tokens != has_lp_mult:
            errors.append(
                f"{key}: long_prompt_tokens and long_prompt_rate_multiplier must be set together"
            )
    return errors


class RepoInvariantTests(unittest.TestCase):
    def test_dockerfile_copies_every_harness_file_and_registry(self):
        copied = _dockerfile_copied_files(ROOT / "docker" / "Dockerfile")
        expected = set(run_benchmark.HARNESS_FILES) | {"models.yaml", "stream.html"}
        missing = sorted(expected - copied)
        self.assertEqual(
            missing, [],
            f"docker/Dockerfile is missing runtime/harness file(s): {missing}. "
            "Add them to the COPY /app/ instruction so container runs stay in sync with harness_fingerprint().",
        )

    def test_every_models_yaml_row_passes_schema_and_provider_construction(self):
        rows = yaml.safe_load((ROOT / "models.yaml").read_text(encoding="utf-8"))["models"]
        self.assertEqual(validate_registry_rows(rows), [])

        with tempfile.TemporaryDirectory() as tmp:
            adc = Path(tmp) / "adc.json"
            adc.write_text(
                '{"type":"authorized_user","client_id":"c","client_secret":"s","refresh_token":"r"}',
                encoding="utf-8",
            )
            env = {
                "ANTHROPIC_API_KEY": "k",
                "OPENAI_API_KEY": "k",
                "GEMINI_API_KEY": "k",
                "GOOGLE_API_KEY": "k",
                "GOOGLE_CLOUD_PROJECT": "p",
                "GOOGLE_APPLICATION_CREDENTIALS": str(adc),
                "OPENROUTER_API_KEY": "k",
                "DEEPSEEK_API_KEY": "k",
                "XAI_API_KEY": "k",
                "AZURE_OPENAI_API_KEY": "k",
                "AZURE_OPENAI_ENDPOINT": "https://example.invalid",
                "AZURE_FOUNDRY_API_KEY": "k",
                "AZURE_FOUNDRY_ENDPOINT": "https://example.invalid",
                "AWS_BEARER_TOKEN_BEDROCK": "k",
                "AWS_REGION": "us-east-1",
                "META_API_KEY": "k",
                "JEV_API_KEY": "k",
                "QWENCLOUD_API_KEY": "k",
                "QWENCLOUD_BASE_URL": "https://example.invalid/v1",
                "TENCENT_API_KEY": "k",
                "TENCENT_BASE_URL": "https://example.invalid/v1",
                "OPENCODE_GO_API_KEY": "k",
                "POKEBENCH_CHATGPT_AUTH_DIR": tmp,
                "POKEBENCH_CHATGPT_PROFILE": "test",
                "POKEBENCH_XAI_AUTH_DIR": tmp,
            }
            with patch.dict(os.environ, env, clear=False):
                chatgpt_auth._atomic_json(chatgpt_auth.Credentials().path, {
                    "client_id": "c", "subject": "u", "access_token": "a", "refresh_token": "r",
                    "scopes": [chatgpt_auth.PLAN_SCOPE], "expires_at": time.time() + 3600,
                })
                xai_auth._save({
                    "access_token": "a", "token_type": "Bearer",
                    "refresh_token": "r", "expires_in": 3600,
                })
                for row in rows:
                    if row["key"] in TEMPLATE_KEYS:
                        continue
                    with self.subTest(key=row["key"]):
                        model = run_benchmark._normalize_model(row, row["key"])
                        model["rates_valid_until"] = None
                        run_benchmark.make_provider(model)

    def test_validate_registry_rows_catches_misplaced_options_and_missing_display_name(self):
        bad_rows = [
            {
                "key": "no-display-name",
                "provider": "openai",
                "api_model_id": "gpt-test",
                "family": "gpt",
            },
            {
                "key": "ignored-cache-rate",
                "provider": "openai",
                "api_model_id": "gpt-test",
                "display_name": "GPT Test",
                "family": "gpt",
                "cache_read_cost_per_mtok": 0.25,
            },
            {
                "key": "typo-field",
                "provider": "openai",
                "api_model_id": "gpt-test",
                "display_name": "GPT Test",
                "family": "gpt",
                "max_tokens": 4000,
            },
        ]
        errors = validate_registry_rows(bad_rows)
        self.assertTrue(any("no-display-name: display_name" in e for e in errors), errors)
        self.assertTrue(any("ignored-cache-rate: cache_read_cost_per_mtok" in e for e in errors), errors)
        self.assertTrue(any("typo-field: unknown models.yaml field(s) ['max_tokens']" in e for e in errors), errors)

    def test_test_providers_reuses_qwen_red_schema(self):
        self.assertIs(test_providers.SCHEMA, qwen_red.SCHEMA)


if __name__ == "__main__":
    unittest.main()
