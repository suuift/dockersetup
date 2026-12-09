"""Source comments and strings must not point at docs files that do not exist."""
import os
import re

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def test_every_docs_path_named_in_the_source_exists():
    missing = []
    for base, dirs, files in os.walk(os.path.join(ROOT, "src")):
        dirs[:] = [d for d in dirs if d != "__pycache__"]
        for name in files:
            if not name.endswith(".py"):
                continue
            path = os.path.join(base, name)
            with open(path, encoding="utf-8", errors="ignore") as f:
                for ref in re.findall(r"\bdocs/[A-Za-z0-9_./-]+\.md\b", f.read()):
                    if not os.path.exists(os.path.join(ROOT, ref)):
                        missing.append(f"{os.path.relpath(path, ROOT)}: {ref}")
    assert not missing, missing
