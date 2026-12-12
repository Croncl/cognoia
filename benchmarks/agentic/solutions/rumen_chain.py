"""Reference fixes for the Rumen build tasks (proves checks/rumen_chain.py can pass).

    python3 -I $BENCH_DIR/solutions/rumen_chain.py senha|dpi    # from the workspace root
"""

from __future__ import annotations

import re
import sys
from pathlib import Path


def edit(path: str, old: str, new: str, count: int = 1, regex: bool = False) -> None:
    p = Path(path)
    s = p.read_text(encoding="utf-8")
    found = len(re.findall(old, s)) if regex else s.count(old)
    if found != count:
        sys.exit(f"{path}: expected {count} x {old!r}, found {found}")
    s = re.sub(old, new, s) if regex else s.replace(old, new)
    p.write_text(s, encoding="utf-8")


def dpi() -> None:
    edit("app/extractor.py", '    p.add_argument("--tabelas-ocr", action="store_true",\n',
         '    p.add_argument("--dpi-tabelas", type=int, default=200,\n'
         '                   help="DPI do OCR de tabelas (padrão 200)")\n'
         '    p.add_argument("--tabelas-ocr", action="store_true",\n')
    edit("app/extractor.py", "ocr_fallback=args.tabelas_ocr)",
         "ocr_fallback=args.tabelas_ocr, dpi=args.dpi_tabelas)", count=4)
    edit("app/extractor.py", "tabelas_ocr=args.tabelas_ocr, ocr_figuras",
         "tabelas_ocr=args.tabelas_ocr, dpi_tabelas=args.dpi_tabelas, ocr_figuras")
    edit("app/ingest.py", "formulas=None, estatisticas=None):",
         "formulas=None, estatisticas=None, dpi_tabelas=200):")
    edit("app/ingest.py", "ocr_fallback=tabelas_ocr)", "ocr_fallback=tabelas_ocr, dpi=dpi_tabelas)")
    edit("app/ingest.py", "    tabelas_ocr: bool = False,\n",
         "    tabelas_ocr: bool = False,\n    dpi_tabelas: int = 200,\n")
    edit("app/ingest.py", "coletor, extras)", "coletor, extras, dpi_tabelas=dpi_tabelas)")
    edit("app/rotas/ingestao.py", "    tabelas_ocr: bool = Form(False),\n",
         "    tabelas_ocr: bool = Form(False),\n    dpi_tabelas: int = Form(200, ge=72, le=600),\n")
    edit("app/rotas/ingestao.py", "tabelas_ocr=tabelas_ocr, ocr_figuras",
         "tabelas_ocr=tabelas_ocr, dpi_tabelas=dpi_tabelas, ocr_figuras")
    edit("app/rotas/extracao.py", "    tabelas_ocr: bool = Form(False),\n",
         "    tabelas_ocr: bool = Form(False),\n    dpi_tabelas: int = Form(200, ge=72, le=600),\n", count=2)
    edit("app/rotas/extracao.py", "ocr_fallback=tabelas_ocr)",
         "ocr_fallback=tabelas_ocr, dpi=dpi_tabelas)", count=2)


def senha() -> None:
    pdf = "app/extracao/pdf.py"
    edit(pdf, "def abrir_pdfplumber(pdf_path: str):",
         "def abrir_pdfplumber(pdf_path: str, senha: str | None = None):")
    edit(pdf, "pdfplumber.open(pdf_path)", "pdfplumber.open(pdf_path, password=senha)")
    edit(pdf, "pdfplumber.open(copia)", "pdfplumber.open(copia, password=senha)")
    edit(pdf, "def diagnosticar(pdf_path: str) -> dict:",
         "def diagnosticar(pdf_path: str, senha: str | None = None) -> dict:")
    edit(pdf, "with abrir_pdfplumber(pdf_path) as pdf:", "with abrir_pdfplumber(pdf_path, senha) as pdf:")
    tab = "app/extracao/tabelas.py"
    edit(tab, "dpi: int = 200) -> list:", "dpi: int = 200, senha: str | None = None) -> list:")
    edit(tab, "with abrir_pdfplumber(pdf_path) as pdf:", "with abrir_pdfplumber(pdf_path, senha) as pdf:")
    ing = "app/ingest.py"
    edit(ing, "formulas=None, estatisticas=None):", "formulas=None, estatisticas=None, senha=None):")
    edit(ing, "ext.diagnosticar(caminho)", "ext.diagnosticar(caminho, senha=senha)")
    edit(ing, "ocr_fallback=tabelas_ocr)", "ocr_fallback=tabelas_ocr, senha=senha)")
    edit(ing, "    formulas: bool = False,\n) -> Documento:",
         "    formulas: bool = False,\n    senha: Optional[str] = None,\n) -> Documento:")
    edit(ing, "coletor, extras)", "coletor, extras, senha=senha)")
    edit("app/rotas/ingestao.py", "    tabelas_ocr: bool = Form(False),\n",
         "    tabelas_ocr: bool = Form(False),\n    senha: Optional[str] = Form(None),\n")
    edit("app/rotas/ingestao.py", "tabelas=tabelas, tabelas_ocr=tabelas_ocr,",
         "tabelas=tabelas, tabelas_ocr=tabelas_ocr, senha=senha,")
    rot = "app/rotas/extracao.py"
    edit(rot, r"(async def (?:diagnostico|extract|gerar_html|tabelas)\(\n    arquivo: UploadFile = File\([^\n]*\),\n)",
         r"\1    senha: Optional[str] = Form(None),\n", count=4, regex=True)
    edit(rot, "ext.diagnosticar(str(tmp))", "ext.diagnosticar(str(tmp), senha=senha)", count=3)
    edit(rot, "ocr_fallback=tabelas_ocr)", "ocr_fallback=tabelas_ocr, senha=senha)", count=2)
    cli = "app/extractor.py"
    edit(cli, '    p.add_argument("--tabelas-ocr", action="store_true",\n',
         '    p.add_argument("--senha", default=None, help="Senha de PDF protegido")\n'
         '    p.add_argument("--tabelas-ocr", action="store_true",\n')
    edit(cli, "diagnosticar(args.arquivo)", "diagnosticar(args.arquivo, senha=args.senha)")
    edit(cli, "ocr_fallback=args.tabelas_ocr)", "ocr_fallback=args.tabelas_ocr, senha=args.senha)", count=4)


if __name__ == "__main__":
    {"senha": senha, "dpi": dpi}[sys.argv[1]]()
