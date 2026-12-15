"""Guard against a second, drifting runner or duplicate provider adapters returning in qwen_red.py.

History:
- qwen_red.py kept a copy of the turn loop, summary writer, and Ollama/Anthropic/Gemini
  adapters alongside run_benchmark.py + providers.py.
- Fixes had to be hand-ported between the two loops (e.g. 967e451, 6090c23), and contributors
  following README.md's `python qwen_red.py` command produced incomplete summaries with
  hardcoded `model_params: "27B"` / `quant: "Q4_K_M"` / `family: "qwen"` and without v22
  invalid-action rejection (e.g. PR #190).
"""
import ast
from pathlib import Path
import subprocess
import sys
import unittest

import categories
import qwen_red


ROOT = Path(__file__).resolve().parent.parent


class SingleRunnerTests(unittest.TestCase):
    def test_qwen_red_exports_tab_prompt_and_helpers_byte_for_byte(self):
        self.assertEqual(qwen_red.PROMPT_VERSION, "v22")
        self.assertEqual(qwen_red.PROMPT_SHA, "075673bd4fa5a025")
        self.assertEqual(categories.CATEGORIES["tab"].prompt_sha, qwen_red.PROMPT_SHA)
        for name in (
            "ALLOWED", "HARNESS_VERSION", "HERE", "NUM_CTX", "PROMPT_SHA",
            "PROMPT_VERSION", "RUNS_DIR", "SCHEMA", "SYSTEM", "TEMPERATURE",
            "build_map", "compact", "event", "render_system", "resolve_identity",
            "shrink_png", "_extract_json",
        ):
            self.assertTrue(hasattr(qwen_red, name), f"qwen_red missing required export {name}")

    def test_qwen_red_has_no_duplicate_adapters_or_summary_writer(self):
        tree = ast.parse((ROOT / "qwen_red.py").read_text(encoding="utf-8"), filename="qwen_red.py")
        top_funcs = {node.name for node in tree.body if isinstance(node, ast.FunctionDef)}
        forbidden = {"ask", "ask_anthropic", "ask_gemini", "ask_model", "write_summary"}
        overlap = sorted(top_funcs & forbidden)
        self.assertEqual(
            overlap, [],
            f"qwen_red.py must not define duplicate provider adapters or summary writers: {overlap}. "
            "Keep adapters in providers.py and the runner/summary writer in run_benchmark.py.",
        )

    def test_running_qwen_red_cli_refuses_and_points_to_run_benchmark(self):
        proc = subprocess.run(
            [sys.executable, str(ROOT / "qwen_red.py"), "--help"],
            capture_output=True, text=True, timeout=10,
        )
        self.assertNotEqual(proc.returncode, 0, "qwen_red.py CLI should exit non-zero")
        output = proc.stdout + proc.stderr
        self.assertIn("run_benchmark.py", output)
        self.assertIn("run.sh", output)

    def test_readme_does_not_instruct_running_qwen_red_cli(self):
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertNotIn("python qwen_red.py", readme)


if __name__ == "__main__":
    unittest.main()
