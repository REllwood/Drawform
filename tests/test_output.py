"""Writing into a folder that may already hold work: nothing a person changed is ever lost."""

import json
import tempfile
import unittest
from pathlib import Path

from test_shared_rules import convert, line, shape

EDIT = "\n# changed by hand\n"


class OutputTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def names(self):
        return {p.relative_to(self.root).as_posix() for p in self.root.rglob("*") if p.is_file()}

    def test_writing_again_replaces_its_own_files_and_removes_stale_ones(self):
        convert([shape("q", "queue", "Jobs"), shape("b", "bucket", "Files"), shape("f", "function", "Old worker")]).write(self.root)
        self.assertIn("messaging.tf", self.names())
        (self.root / "backend.tf").write_text("# mine")
        (self.root / "terraform.tfstate").write_text("{}")
        r = convert([shape("b", "bucket", "Files")])
        r.write(self.root)
        self.assertEqual(self.names(), {*r.files(), ".drawform.json", "backend.tf", "terraform.tfstate"})
        self.assertFalse((self.root / "functions").exists())
        self.assertEqual((self.root / "backend.tf").read_text(), "# mine")

    def test_one_cloud_becoming_two_leaves_no_second_copy(self):
        convert([shape("b", "bucket", "Files")]).write(self.root)
        convert([shape("b", "bucket", "Files"), shape("g", "bucket", "Copies", "gcp")]).write(self.root)
        self.assertFalse(list(self.root.glob("*.tf")))
        self.assertTrue((self.root / "aws" / "data.tf").exists())

    def test_edited_terraform_stops_the_write_before_anything_changes(self):
        convert([shape("q", "queue", "Jobs"), shape("b", "bucket", "Files")]).write(self.root)
        for name in ("data.tf", "messaging.tf"):  # One would be replaced, the other removed.
            (self.root / name).write_text((self.root / name).read_text() + EDIT)
        before = {n: (self.root / n).read_bytes() for n in self.names()}
        r = convert([shape("b", "bucket", "Other files")])
        with self.assertRaises(FileExistsError) as caught:
            r.write(self.root)
        self.assertIn("data.tf", str(caught.exception))
        self.assertIn("messaging.tf", str(caught.exception))
        self.assertEqual({n: (self.root / n).read_bytes() for n in self.names()}, before)
        r.write(self.root, force=True)
        self.assertNotIn("changed by hand", (self.root / "data.tf").read_text())
        self.assertNotIn("messaging.tf", self.names())

    def test_files_drawform_did_not_write_are_not_replaced(self):
        (self.root / "network.tf").write_text("# a network somebody else made")
        with self.assertRaises(FileExistsError):
            convert([shape("v", "vpc", "Net")]).write(self.root)
        self.assertEqual(self.names(), {"network.tf"})

    def test_function_code_is_never_replaced(self):
        def diagram(label="Worker"):
            return convert([shape("f", "function", label), shape("q", "queue", "Jobs")], [line("f", "q")])
        diagram().write(self.root)
        code = next(p for p in (self.root / "functions").rglob("*") if p.is_file())
        code.write_text("my own code")
        for force in (False, True):
            r = diagram()
            r.write(self.root, force=force)
            self.assertEqual(code.read_text(), "my own code")
            self.assertEqual(r.kept, [code])
        r = diagram("Renamed worker")
        r.write(self.root)
        self.assertEqual(code.read_text(), "my own code", "still there when the shape is renamed")

    def test_line_endings_changed_by_git_are_not_an_edit(self):
        convert([shape("b", "bucket", "Files")]).write(self.root)
        for p in self.root.glob("*.tf"):
            p.write_bytes(p.read_bytes().replace(b"\n", b"\r\n"))
        convert([shape("b", "bucket", "Other")]).write(self.root)

    def test_a_manifest_cannot_reach_outside_the_folder(self):
        import hashlib

        outside = self.root / "outside.txt"
        outside.write_text("keep")
        out = self.root / "out"
        out.mkdir()
        sha = hashlib.sha256(b"keep").hexdigest()
        for content in (json.dumps({"files": {"../outside.txt": sha, str(outside): sha}}), "not json", "[1]", '{"files": [1]}', '{"files": {"a.tf": 5}}'):
            (out / ".drawform.json").write_text(content)
            convert([shape("b", "bucket", "Files")]).write(out)
            self.assertEqual(outside.read_text(), "keep")


if __name__ == "__main__":
    unittest.main()
