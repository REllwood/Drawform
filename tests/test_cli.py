import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from drawform.cli import main

EXAMPLES = Path(__file__).resolve().parent.parent / "examples"


def run(*args):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = main(list(args))
    return code, out.getvalue(), err.getvalue()


class CliTests(unittest.TestCase):
    def test_convert_writes_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, out, _ = run("convert", str(EXAMPLES / "aws-shop.csv"), "-o", tmp)
            self.assertEqual(code, 0)
            self.assertIn("Clouds: aws", out)
            self.assertTrue((Path(tmp) / "versions.tf").exists())
            self.assertTrue((Path(tmp) / "drawform-report.json").exists())

    def test_analyse_json(self):
        code, out, _ = run("analyse", str(EXAMPLES / "gcp-orders.json"), "--json")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["clouds"], ["gcp"])

    def test_region_and_prefix_options(self):
        with tempfile.TemporaryDirectory() as tmp:
            run("convert", str(EXAMPLES / "aws-shop.csv"), "-o", tmp, "--region", "aws=eu-west-2", "--name-prefix", "shop", "--report", "none")
            variables = (Path(tmp) / "variables.tf").read_text()
            self.assertIn('"eu-west-2"', variables)
            self.assertIn('"shop"', variables)

    def test_bad_input(self):
        with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False) as fh:
            fh.write("not a diagram")
        code, _, err = run("convert", fh.name, "-o", tempfile.gettempdir())
        self.assertEqual(code, 2)
        self.assertIn("drawform:", err)

    def test_fetch_without_token(self):
        import os

        saved = os.environ.pop("LUCID_API_KEY", None)
        try:
            code, _, err = run("fetch", "8e7b19ec-27ff-40e3-beb8-03f51b1661b2")
        finally:
            if saved is not None:
                os.environ["LUCID_API_KEY"] = saved
        self.assertEqual(code, 2)
        self.assertIn("LUCID_API_KEY", err)


if __name__ == "__main__":
    unittest.main()
