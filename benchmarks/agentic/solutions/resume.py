"""Reference fixes for the resume tasks, to prove their checks can pass."""

import re
import subprocess
import sys
from pathlib import Path


def edit(path: str, old: str, new: str) -> None:
    p = Path(path)
    s = p.read_text(encoding="utf-8")
    assert old in s, (path, old)
    p.write_text(s.replace(old, new, 1), encoding="utf-8")


if sys.argv[1] == "dpi":
    subprocess.run([sys.executable, "-I", str(Path(__file__).with_name("rumen_chain.py")), "dpi"], check=True)
    edit("app/extracao/tabelas.py", "    tabelas = []\n", "    dpi = min(dpi, 300)\n    tabelas = []\n")
else:
    edit("src/previdia/transparencia.py", "FOLGA = 0.9\n", "FOLGA = 0.8\nFOLGA_MADRUGADA = 0.9\n")
    edit("src/previdia/transparencia.py", "return int((700 if hora < 6 else 400) * FOLGA)",
         "return int(700 * FOLGA_MADRUGADA) if hora < 6 else int(400 * FOLGA)")
    p = Path("tests/test_transparencia.py")
    s = p.read_text(encoding="utf-8")
    p.write_text(re.sub(r"== 162\b", "== 144", re.sub(r"== 360\b", "== 320", s)), encoding="utf-8")
