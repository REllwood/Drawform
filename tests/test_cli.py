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

    def test_mistyped_options_are_explained(self):
        shop = str(EXAMPLES / "aws-shop.csv")
        for args in (["--region", "eu-west-2"], ["--region", "ibm=x"], ["--region", "aws="], ["--provider-version", "aws"], ["--page", "No such page"],
                     ["--name-prefix", "Not Valid"], ["--min-confidence", "60"], ["--min-confidence", "nan"]):
            with self.subTest(args=args), tempfile.TemporaryDirectory() as tmp:
                code, _, err = run("convert", shop, "-o", tmp, *args)
                self.assertEqual(code, 2)
                self.assertRegex(err, r"^drawform: .")
                self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_choosing_a_page(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "two.csv"
            path.write_text("Id,Name,Shape Library,Page ID,Contained By,Group,Line Source,Line Destination,Source Arrow,Destination Arrow,Status,Text Area 1,Comments\n"
                            "1,Document,,,,,,,,,Draft,Two pages,\n2,Page,,,,,,,,,,Now,\n3,Page,,,,,,,,,,Later,\n"
                            "4,Amazon S3,AWS Architecture 2021,2,,,,,,,,Files,\n5,Amazon SQS,AWS Architecture 2021,3,,,,,,,,Jobs,\n", encoding="utf-8")
            _, both, _ = run("analyse", str(path))
            self.assertIn("several-pages", both)
            for page, here, gone in (("Now", "Files", "Jobs"), ("2", "Jobs", "Files")):
                _, out, _ = run("analyse", str(path), "--page", page)
                self.assertIn(here, out)
                self.assertNotIn(gone, out)

    def test_edited_files_need_force(self):
        shop = str(EXAMPLES / "aws-shop.csv")
        with tempfile.TemporaryDirectory() as tmp:
            run("convert", shop, "-o", tmp)
            main_tf = Path(tmp) / "network.tf"
            main_tf.write_text("# mine")
            code, _, err = run("convert", shop, "-o", tmp)
            self.assertEqual((code, main_tf.read_text()), (2, "# mine"))
            self.assertIn("--force", err)
            handler = next(p for p in Path(tmp).glob("functions/*/*"))
            handler.write_text("my code")
            code, out, _ = run("convert", shop, "-o", tmp, "--force")
            self.assertEqual((code, handler.read_text()), (0, "my code"))
            self.assertNotEqual(main_tf.read_text(), "# mine")
            self.assertIn("Kept your code", out)

    def test_hostile_input_never_shows_a_traceback(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "in"
            for content in (b"", b"[" * 200_000, b"\xff\xfe\x00", b"PK\x03\x04 broken", b"{}", b"null", b'{"pages": 5}', b'{"pages": [{"items": {"shapes": "x"}}]}', b"Id,Name\n1", b"\x00" * 100):
                path.write_bytes(content)
                with self.subTest(content=content[:20]):
                    code, _, err = run("convert", str(path), "-o", str(Path(tmp) / "out"))
                    self.assertIn(code, (1, 2))
                    self.assertIn("drawform:", err)
            code, _, err = run("convert", str(Path(tmp) / "missing.csv"))
            self.assertEqual(code, 2)
            self.assertIn("missing.csv", err)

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
