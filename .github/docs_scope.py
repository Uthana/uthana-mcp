"""Select a single package check only for reviewed forms of documentation edits."""

import ast
import io
import re
import subprocess
import sys
import tokenize
from pathlib import PurePosixPath

PACKAGE = PurePosixPath("src/uthana_mcp")
DIRECTIVE = re.compile(r"coding[:=]|#\s*(?:!|type:|noqa|pragma:|fmt:|isort:|ruff:|flake8:|pylint:|pyright:|ci:)", re.I)


def literal(node: ast.AST) -> bool:
    return isinstance(node, ast.Constant) and isinstance(node.value, str)


def normalized(source: bytes, path: PurePosixPath) -> tuple[str, list[tuple[int, str]]]:
    text = source.decode("utf-8")
    directives = [
        (token.start[0], token.string)
        for token in tokenize.generate_tokens(io.StringIO(text).readline)
        if token.type == tokenize.COMMENT and DIRECTIVE.search(token.string)
    ]
    tree = ast.parse(text, type_comments=True)
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            if ast.get_docstring(node, clean=False) is not None:
                node.body.pop(0)
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Name):
            continue
        for arg in node.keywords:
            if path.name == "server.py" and node.func.id == "Field" and arg.arg == "description" and literal(arg.value):
                arg.value = ast.Constant("")
            if path.name == "capabilities.py" and node.func.id == "_op":
                if arg.arg == "summary" and literal(arg.value):
                    arg.value = ast.Constant("")
                if arg.arg == "limits" and isinstance(arg.value, ast.List) and all(map(literal, arg.value.elts)):
                    arg.value.elts.clear()
    return ast.dump(tree), directives


def git(*args: str) -> bytes:
    return subprocess.check_output(["git", *args], timeout=30)


def docs_only(base: str, head: str) -> bool:
    diff = git("diff", "--raw", "--no-abbrev", "--no-renames", "-z", base, head, "--")
    if not diff:
        return False
    entries = iter(diff.decode("utf-8").removesuffix("\0").split("\0"))
    for header in entries:
        old_mode, new_mode, old, new, status = header.split()
        path = PurePosixPath(next(entries, ""))
        if (old_mode, new_mode, status) != (":100644", "100644", "M"):
            return False
        if path == PACKAGE / "WORKFLOW.md" or (path.suffix == ".md" and str(path.parent) in {".", "docs"}):
            continue
        # New subpackages need separate review before their metadata can be normalized.
        if path.parent != PACKAGE or path.suffix != ".py":
            return False
        if normalized(git("cat-file", "blob", old), path) != normalized(git("cat-file", "blob", new), path):
            return False
    return True


if __name__ == "__main__":
    try:
        focused = docs_only(sys.argv[1], sys.argv[2])
    except (OSError, ValueError, SyntaxError, RecursionError, tokenize.TokenError, subprocess.SubprocessError):
        focused = False
    print("docs=true" if focused else "docs=false")
