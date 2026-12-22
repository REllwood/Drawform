import unittest

from drawform import hcl
from drawform.hcl import Block, Expr


class EscapingTests(unittest.TestCase):
    def test_template_sequences_are_escaped(self):
        self.assertEqual(hcl.quote('${file("/etc/passwd")}'), '"$${file(\\"/etc/passwd\\")}"')
        self.assertEqual(hcl.quote("%{ if true }"), '"%%{ if true }"')

    def test_quotes_backslashes_and_control_characters(self):
        self.assertEqual(hcl.quote('a"b\\c'), '"a\\"b\\\\c"')
        self.assertEqual(hcl.quote("line1\nline2\ttab\r"), '"line1\\nline2\\ttab\\r"')
        self.assertEqual(hcl.quote("bell\x07"), '"bell"')

    def test_lone_dollar_and_percent_are_kept(self):
        self.assertEqual(hcl.quote("cost $5 or 10%"), '"cost $5 or 10%"')

    def test_a_line_break_cannot_end_a_name_early(self):
        out = hcl.render([Block("locals").set("m", {"name\n": 1, "x\n}\nresource": 2})])
        self.assertIn('"name\\n"', out)
        self.assertEqual(out.count("\n"), 6)

    def test_template_interpolates_only_exprs(self):
        t = hcl.template(Expr("var.name_prefix"), "-${evil}")
        self.assertEqual(t.text, '"${var.name_prefix}-$${evil}"')


class RenderTests(unittest.TestCase):
    def test_alignment_matches_terraform_fmt(self):
        b = Block("resource", ["aws_vpc", "main"])
        b.set("cidr_block", "10.0.0.0/16")
        b.set("enable_dns_support", True)
        b.set("tags", {"Name": "main"})
        out = hcl.render([b])
        self.assertEqual(
            out,
            'resource "aws_vpc" "main" {\n'
            '  cidr_block         = "10.0.0.0/16"\n'
            "  enable_dns_support = true\n"
            "  tags = {\n"
            '    Name = "main"\n'
            "  }\n"
            "}\n",
        )

    def test_nested_blocks_are_separated(self):
        b = Block("resource", ["x", "y"])
        b.set("a", 1)
        b.block("inner").set("b", 2)
        self.assertIn("  a = 1\n\n  inner {\n    b = 2\n  }\n", hcl.render([b]))

    def test_set_replaces_in_place(self):
        b = Block("resource", ["x", "y"])
        b.set("a", 1).set("b", 2).set("a", 3)
        self.assertEqual([(i.name, i.value) for i in b.body], [("a", 3), ("b", 2)])

    def test_none_is_skipped(self):
        b = Block("resource", ["x", "y"]).set("a", None)
        self.assertEqual(b.body, [])

    def test_long_lists_break_lines(self):
        b = Block("locals")
        b.set("items", ["a" * 30, "b" * 30, "c" * 30])
        out = hcl.render([b])
        self.assertIn('  items = [\n    "' + "a" * 30 + '",\n', out)

    def test_jsonencode_policy(self):
        b = Block("resource", ["aws_iam_role_policy", "p"])
        b.set("policy", hcl.jsonencode({"Version": "2012-10-17", "Statement": [{"Effect": "Allow", "Action": ["s3:GetObject"]}]}))
        out = hcl.render([b])
        self.assertIn("  policy = jsonencode({\n    Version = \"2012-10-17\"\n", out)
        self.assertIn("  })\n", out)

    def test_non_identifier_keys_are_quoted(self):
        b = Block("locals").set("m", {"aws:SourceArn": "x", "200": "ok", "plain": 1})
        out = hcl.render([b])
        self.assertIn('"aws:SourceArn" = "x"', out)
        self.assertIn('"200"', out)


if __name__ == "__main__":
    unittest.main()
