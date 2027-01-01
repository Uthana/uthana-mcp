import unittest
from pathlib import PurePosixPath
from unittest.mock import patch

import docs_scope


class ScopeTests(unittest.TestCase):
    def test_documentation_fields(self) -> None:
        for module, before, after in (
            ("server", '# comment\nasync def f():\n "one"\n return 1', 'async def f():\n """two"""\n return 1'),
            ("api", "class C:\n pass", 'class C:\n "Help"\n pass'),
            ("server", 'Field(gt=0, description="old")', 'Field(gt=0, description="new")'),
            ("capabilities", '_op(summary="a", limits=["one"])', '_op(summary="b", limits=["one", "two"])'),
        ):
            with self.subTest(module=module, before=before):
                path = PurePosixPath(f"{module}.py")
                self.assertEqual(
                    docs_scope.normalized(before.encode(), path), docs_scope.normalized(after.encode(), path)
                )

    def test_behavior_and_directives(self) -> None:
        for module, before, after in (
            ("server", 'Field(gt=0, description="a")', 'Field(gt=1, description="b")'),
            ("server", 'Field(description="a")', 'Field(description=f"{x}")'),
            ("server", 'send(description="a")', 'send(description="b")'),
            ("api", 'Field(description="a")', 'Field(description="b")'),
            ("capabilities", '_op(limits=["old"])', "_op(limits=[call()])"),
            ("capabilities", '_op(tools=["old"])', '_op(tools=["new"])'),
            ("server", 'def f(): return "a"', 'def f(): return "b"'),
            ("server", "x = 1", "x = 1  # noqa"),
            ("api", "import os  # noqa", "# noqa\nimport os"),
            ("api", "import os  # explanation", "import os  # explanation # noqa: F401"),
            ("server", "x = 1", "x = 1  # type: ignore"),
        ):
            with self.subTest(module=module, before=before):
                path = PurePosixPath(f"{module}.py")
                self.assertNotEqual(
                    docs_scope.normalized(before.encode(), path), docs_scope.normalized(after.encode(), path)
                )

    def test_whole_diff_must_qualify(self) -> None:
        header = b":100644 100644 a b M\0"
        workflow = header + b"src/uthana_mcp/WORKFLOW.md\0"
        server = header + b"src/uthana_mcp/server.py\0"
        with patch.object(docs_scope, "git", side_effect=[workflow + server, b"# old", b"# new"]):
            self.assertTrue(docs_scope.docs_only("base", "head"))
        for diff in (
            b"",
            workflow + header + b"uv.lock\0",
            workflow + header + b".github/workflows/verify.yml\0",
            workflow + header + b"src/uthana_mcp/nested/server.py\0",
            workflow.replace(b"100644", b"100755"),
            workflow.replace(b" b M", b" b A"),
            header + b"tests/test_api.py\0",
        ):
            with self.subTest(diff=diff), patch.object(docs_scope, "git", return_value=diff):
                self.assertFalse(docs_scope.docs_only("base", "head"))
