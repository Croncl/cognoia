"""Hidden checks for the Rumen build tasks; run from the workspace root, stdlib only.

    python3 -I $BENCH_DIR/checks/rumen_chain.py senha|dpi

Checks the call chain statically (AST): Rumen's runtime deps are not installed in the
benchmark environment. Prints the first rule broken and exits 1; exits 0 when all pass.
"""

from __future__ import annotations

import ast
import compileall
import sys
from pathlib import Path

APP = Path("app")


def parse_all() -> dict[Path, ast.Module]:
    return {p: ast.parse(p.read_text(encoding="utf-8")) for p in sorted(APP.rglob("*.py"))}


def call_name(node: ast.Call) -> str | None:
    f = node.func
    return f.id if isinstance(f, ast.Name) else f.attr if isinstance(f, ast.Attribute) else None


def mentions(node: ast.AST, word: str) -> bool:
    """`word` appears as a name, attribute or string anywhere inside `node`."""
    for n in ast.walk(node):
        if (isinstance(n, ast.Name) and n.id == word) or (isinstance(n, ast.Attribute) and n.attr == word):
            return True
        if isinstance(n, ast.keyword) and n.arg == word:
            return True
    return False


def call_mentions(call: ast.Call, word: str) -> bool:
    return any(mentions(a, word) for a in call.args) or any(
        k.arg == word or mentions(k.value, word) for k in call.keywords)


def funcs(tree: ast.Module):
    for n in ast.walk(tree):
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
            yield n


def arg_default(fn: ast.FunctionDef, name: str) -> tuple[bool, ast.AST | None]:
    """(has the parameter, its default node or None)."""
    a = fn.args
    pos = a.posonlyargs + a.args
    defaults = [None] * (len(pos) - len(a.defaults)) + list(a.defaults)
    for arg, d in zip(pos, defaults):
        if arg.arg == name:
            return True, d
    for arg, d in zip(a.kwonlyargs, a.kw_defaults):
        if arg.arg == name:
            return True, d
    return False, None


def default_value(d: ast.AST | None):
    """Literal default, looking through `Form(x, ...)` / `Query(x, ...)`."""
    if isinstance(d, ast.Call) and d.args:
        d = d.args[0]
    if isinstance(d, ast.Call):
        for k in d.keywords:
            if k.arg == "default":
                d = k.value
    return d.value if isinstance(d, ast.Constant) else ...


def find_func(trees: dict, path: str, name: str) -> ast.FunctionDef:
    for fn in funcs(trees[Path(path)]):
        if fn.name == name:
            return fn
    fail(f"{path}: function {name} not found")
    raise AssertionError


def calls(trees: dict, names: set[str]):
    for path, tree in trees.items():
        for fn in [tree, *funcs(tree)]:
            for n in ast.walk(fn):
                if isinstance(n, ast.Call) and call_name(n) in names:
                    yield path, n


def has_cli_flag(trees: dict, flag: str) -> bool:
    return any(isinstance(a, ast.Constant) and a.value == flag
               for _, c in calls(trees, {"add_argument"}) for a in c.args)


def fail(msg: str) -> None:
    print("FAIL:", msg)
    sys.exit(1)


def check_senha(trees: dict) -> None:
    for path, name in (("app/extracao/pdf.py", "abrir_pdfplumber"), ("app/extracao/pdf.py", "diagnosticar"),
                       ("app/extracao/tabelas.py", "extrair_tabelas"), ("app/ingest.py", "_ingerir_pdf"),
                       ("app/ingest.py", "ingerir")):
        has, d = arg_default(find_func(trees, path, name), "senha")
        if not has or default_value(d) is not None:
            fail(f"{name} needs `senha` defaulting to None")
    opener = find_func(trees, "app/extracao/pdf.py", "abrir_pdfplumber")
    opens = [n for n in ast.walk(opener) if isinstance(n, ast.Call) and call_name(n) == "open"
             and isinstance(n.func, ast.Attribute) and isinstance(n.func.value, ast.Name)
             and n.func.value.id == "pdfplumber"]
    decrypts_copy = any(isinstance(n, ast.Attribute) and n.attr == "PDF_ENCRYPT_NONE"
                        for n in ast.walk(opener))   # repaired copy saved unencrypted: no password needed
    if not opens or not any(k.arg == "password" for k in opens[0].keywords) or (
            not decrypts_copy and any(not any(k.arg == "password" for k in c.keywords) for c in opens)):
        fail("every pdfplumber.open in abrir_pdfplumber must pass password= "
             "(or the repaired copy must be saved with encryption=fitz.PDF_ENCRYPT_NONE)")
    for path, c in calls(trees, {"abrir_pdfplumber", "diagnosticar", "extrair_tabelas", "_ingerir_pdf"}):
        if not call_mentions(c, "senha"):
            fail(f"{path}:{c.lineno} {call_name(c)}(...) does not pass senha")
    for path, c in calls(trees, {"ingerir"}):
        if str(path).startswith("app/rotas") and not call_mentions(c, "senha"):
            fail(f"{path}:{c.lineno} API ingestion does not pass senha")
    for fn in funcs(trees[Path("app/rotas/extracao.py")]):
        reads_pdf = any(isinstance(n, ast.Call) and call_name(n) in {"diagnosticar", "extrair_tabelas"}
                        for n in ast.walk(fn))
        if reads_pdf and fn.decorator_list and not arg_default(fn, "senha")[0]:
            fail(f"route {fn.name} reads a PDF but has no `senha` form field")
    if not has_cli_flag(trees, "--senha"):
        fail("CLI lacks --senha")


def check_dpi(trees: dict) -> None:
    for path, tree in trees.items():
        for fn in funcs(tree):
            if arg_default(fn, "tabelas_ocr")[0]:
                has, d = arg_default(fn, "dpi_tabelas")
                if not has or default_value(d) != 200:
                    fail(f"{path}: {fn.name} has tabelas_ocr but no dpi_tabelas defaulting to 200")
    for path, c in calls(trees, {"extrair_tabelas"}):
        dpi = [k for k in c.keywords if k.arg == "dpi"]
        if not dpi or isinstance(dpi[0].value, ast.Constant):
            fail(f"{path}:{c.lineno} extrair_tabelas(...) must get dpi from dpi_tabelas")
    for path, c in calls(trees, {"_ingerir_pdf"}):
        if not call_mentions(c, "dpi_tabelas"):
            fail(f"{path}:{c.lineno} _ingerir_pdf(...) does not pass dpi_tabelas")
    for path, tree in trees.items():
        for c in (n for n in ast.walk(tree) if isinstance(n, ast.Call)):
            if any(k.arg == "tabelas_ocr" for k in c.keywords) and not call_mentions(c, "dpi_tabelas"):
                fail(f"{path}:{c.lineno} passes tabelas_ocr but not dpi_tabelas")
    if not has_cli_flag(trees, "--dpi-tabelas"):
        fail("CLI lacks --dpi-tabelas")


def main() -> None:
    mode = sys.argv[1] if len(sys.argv) > 1 else ""
    if mode not in {"senha", "dpi"}:
        sys.exit("usage: rumen_chain.py senha|dpi")
    try:
        trees = parse_all()
    except SyntaxError as e:
        fail(f"syntax error: {e}")
    (check_senha if mode == "senha" else check_dpi)(trees)
    if not compileall.compile_dir(str(APP), quiet=1):
        fail("app does not compile")
    print("OK")


if __name__ == "__main__":
    main()
