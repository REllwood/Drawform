"""Optional checks with a real Terraform binary.

- DRAWFORM_TERRAFORM=/path/to/terraform runs `terraform fmt -check` on every
  golden output (no downloads needed).
- Adding DRAWFORM_VALIDATE=1 also runs `terraform init` and `terraform validate`
  against the real provider schemas. That downloads the AWS, Google and AzureRM
  providers, so point TF_PLUGIN_CACHE_DIR at a shared cache.
"""

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

GOLDEN = Path(__file__).resolve().parent / "golden"
TERRAFORM = os.environ.get("DRAWFORM_TERRAFORM")


@unittest.skipUnless(TERRAFORM, "set DRAWFORM_TERRAFORM to run Terraform checks")
class TerraformTests(unittest.TestCase):
    def test_fmt(self):
        for case in sorted(p for p in GOLDEN.iterdir() if p.is_dir()):
            with self.subTest(case=case.name):
                r = subprocess.run([TERRAFORM, "fmt", "-check", "-recursive", "-diff", str(case)], capture_output=True, text=True)
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    @unittest.skipUnless(os.environ.get("DRAWFORM_VALIDATE"), "set DRAWFORM_VALIDATE=1 to download providers and validate")
    def test_validate(self):
        for case in sorted(p for p in GOLDEN.iterdir() if p.is_dir()):
            with self.subTest(case=case.name), tempfile.TemporaryDirectory() as tmp:
                work = Path(tmp) / case.name
                shutil.copytree(case, work)
                init = subprocess.run([TERRAFORM, "init", "-backend=false", "-input=false", "-no-color"], cwd=work, capture_output=True, text=True)
                self.assertEqual(init.returncode, 0, init.stdout + init.stderr)
                val = subprocess.run([TERRAFORM, "validate", "-no-color"], cwd=work, capture_output=True, text=True)
                self.assertEqual(val.returncode, 0, val.stdout + val.stderr)


if __name__ == "__main__":
    unittest.main()
