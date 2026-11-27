"""The Qwen3.5-4B Q4_K_M offer starts llama.cpp at context 32768."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "config"))
import qwen35_q4km as qwen


class Qwen35Q4kmTests(unittest.TestCase):
    def test_start_lines_pin_the_file_and_context(self):
        path = "/models/" + qwen.FILE_NAME
        self.assertEqual(qwen.llama_cpp_argv(path), [
            "llama-server", "--model", path, "--ctx-size", "32768", "--jinja"])
        self.assertEqual(qwen.omp_argv(path), [
            "llama-server", "--model", path, "--alias", "qwen3.5-4b-q4_k_m",
            "--host", "127.0.0.1", "--port", "18084", "--ctx-size", "32768", "--jinja"])
        profile = qwen.pi_profile()
        self.assertEqual(profile["model_id"], "qwen3.5-4b-q4km")
        self.assertEqual(profile["context"], 32768)
        self.assertEqual(profile["sha256"], qwen.SHA256)
        self.assertIn("Q4_K_M", profile["name"])
        self.assertEqual(profile["install"], "kilix models install qwen3.5-4b-q4km")

    def test_catalog_offers_the_row_once(self):
        offered = qwen.catalog_rows([])
        self.assertEqual([row["id"] for row in offered], ["qwen3.5-4b-q4km"])
        self.assertEqual(offered[0]["context"], 32768)
        self.assertEqual(offered[0]["runtime"], "llama.cpp")
        again = qwen.catalog_rows(offered)
        self.assertEqual([row["id"] for row in again], ["qwen3.5-4b-q4km"])

    def test_reported_context_is_the_servers_number(self):
        self.assertEqual(qwen.reported_context("load\nn_ctx_train = 262144\nn_ctx = 32768\n"), 32768)
        self.assertEqual(qwen.require_context("n_ctx: 32768"), 32768)
        with self.assertRaisesRegex(ValueError, "did not report"):
            qwen.reported_context("llama-server ready")
        with self.assertRaisesRegex(ValueError, "reported n_ctx 8192"):
            qwen.require_context("n_ctx = 8192")


if __name__ == "__main__":
    unittest.main()
