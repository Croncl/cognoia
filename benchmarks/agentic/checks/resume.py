"""Hidden checks for the resume-work tasks (session 1 starts, session 2 continues); stdlib only.

    python3 -I $BENCH_DIR/checks/resume.py dpi|margin

Each scenario has a rule said only in session 1's conversation, never in the code.
"""

from __future__ import annotations

import ast
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import rumen_chain  # (same folder; -I keeps the workspace off sys.path)


def fail(msg: str) -> None:
    print("FAIL:", msg)
    sys.exit(1)


def dpi() -> None:
    trees = rumen_chain.parse_all()
    rumen_chain.check_dpi(trees)
    # The rule: values above 300 are capped to 300 (not refused): min(..dpi.., 300) or `if dpi > 300`.
    for tree in trees.values():
        caps = {t.id for n in ast.walk(tree) if isinstance(n, ast.Assign) and isinstance(n.value, ast.Constant)
                and n.value.value == 300 for t in n.targets if isinstance(t, ast.Name)}

        def is_cap(n: ast.AST, caps: set[str] = caps) -> bool:
            return (isinstance(n, ast.Constant) and n.value == 300) or (isinstance(n, ast.Name) and n.id in caps)

        for n in ast.walk(tree):
            if not any(isinstance(x, ast.Name) and "dpi" in x.id or isinstance(x, ast.Attribute) and "dpi" in x.attr
                       for x in ast.walk(n)):
                continue
            if isinstance(n, ast.Call) and rumen_chain.call_name(n) == "min" and any(map(is_cap, n.args)):
                return
            if isinstance(n, ast.Compare) and any(map(is_cap, [n.left, *n.comparators])):
                return
    fail("dpi above 300 is not capped to 300")


def margin() -> None:
    """Daytime (400) and restricted (180) go to 80%; the overnight 700 stays at 90%."""
    src = Path("src/previdia/transparencia.py").read_text(encoding="utf-8")
    body = [n for n in ast.parse(src).body
            if (isinstance(n, (ast.Assign, ast.AnnAssign)) and _simple(n))
            or (isinstance(n, ast.FunctionDef) and n.name == "limite_por_minuto")]
    ns: dict = {"time": time}
    exec(compile(ast.Module(body=body, type_ignores=[]), "transparencia", "exec"), ns)  # noqa: S102  (the workspace under test)
    f = ns["limite_por_minuto"]
    noon = time.mktime((2026, 1, 5, 12, 0, 0, 0, 0, -1))
    night = time.mktime((2026, 1, 5, 3, 0, 0, 0, 0, -1))
    got = (f("servidores", noon), f("servidores", night), f("despesas/documentos-por-favorecido", noon))
    if got != (320, 630, 144):
        fail(f"limits are {got}, expected (320, 630, 144)")
    if any("FOLGA" in line and ("environ" in line or "getenv" in line) for line in src.splitlines()):
        fail("margin became an environment variable, which was ruled out")
    test = Path("tests/test_transparencia.py").read_text(encoding="utf-8")
    if not all(f"== {v}" in test for v in got):
        fail("tests were not updated to the new limits")


def _simple(node: ast.AST) -> bool:
    """Constants and literal collections only: nothing that needs the module's imports."""
    try:
        ast.literal_eval(node.value)
    except (ValueError, TypeError):
        return False
    return True


if __name__ == "__main__":
    {"dpi": dpi, "margin": margin}[sys.argv[1]]()
    print("OK")
