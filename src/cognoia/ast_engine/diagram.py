"""The architecture map drawn as a Mermaid flowchart (ADR-093).

`overview` is meant to be read by a person who does not know the project: one box per folder (per
file in a project that lives in one or two folders), with what it is for, how big it is and a
color for its role, and only the arrows that tell the structure. An arrow is left out when the
same dependency already shows through other boxes, unless it is the main one of its box; a project
where everything uses the database would otherwise be a ball of yarn. `per_file` draws every file
and every link.
"""

from __future__ import annotations

import re
import textwrap
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import quote

import networkx as nx

from cognoia.ast_engine.architecture import _group_labels, _layers
from cognoia.git_bridge.diff import open_repository

# role -> icon, fill, border, text. The text color is explicit so that it reads on both the light
# and the dark theme of GitHub and of the editors.
_ROLE_STYLE = {
    "ui": ("🖥️", "#fce7f3", "#db2777", "#500724"),
    "cli": ("⌨️", "#fef3c7", "#d97706", "#451a03"),
    "api": ("🔌", "#ede9fe", "#7c3aed", "#2e1065"),
    "core": ("⚙️", "#dbeafe", "#2563eb", "#172554"),
    "data": ("🗄️", "#dcfce7", "#16a34a", "#052e16"),
    "util": ("🧰", "#f1f5f9", "#64748b", "#0f172a"),
    "config": ("🎛️", "#ffedd5", "#ea580c", "#431407"),
    "test": ("🧪", "#fafafa", "#a3a3a3", "#171717"),
}
_ROLE_NAME = {
    "ui": "interface", "cli": "command line", "api": "API", "core": "core",
    "data": "data", "util": "helpers", "config": "configuration", "test": "tests",
}
_WRAP = 24  # Mermaid breaks lines again past 200 px
_SUMMARY_LINES = 3
_ALONE_LINES = 6
_TOP_FILES = 3
_LABEL_SHARE = 0.25  # only links this heavy, next to the heaviest, get their number written
_MIN_FOLDERS = 3  # with fewer folders that depend on each other, the boxes are files
_MAX_BOXES = 24
_MAX_AGAINST = 4  # links against the flow that are drawn; the others are only counted
_CYCLE_COLOR, _LAYER_COLOR = "#dc2626", "#d97706"


@dataclass
class Box:
    """A folder of the diagram, or a file."""

    path: str
    label: str
    role: str
    summary: str
    files: int
    symbols: int
    top_files: list[str] = field(default_factory=list)


@dataclass
class Overview:
    """What `overview` draws: boxes, the arrows kept, and what was left out."""

    boxes: list[Box]
    arrows: list[tuple[str, str, int]]
    against: list[tuple[str, str, int]]  # they close a cycle, against the main direction
    isolated: list[Box]
    unit: str  # what a box is: 'folder' | 'file'
    dropped: int  # files past _MAX_BOXES, the least linked ones
    hidden: int  # arrows already implied by a longer way
    hidden_against: int


def _text(text: str) -> str:
    return text.replace("&", "&amp;").replace('"', "#quot;").replace("<", "&lt;").replace(">", "&gt;")


def _links(arch: dict[str, Any], home: dict[str, str]) -> Counter[tuple[str, str]]:
    """Weight of the links between boxes (`home`: module -> box), name-only guesses left out."""
    links: Counter[tuple[str, str]] = Counter()
    for e in arch["edges"]:
        a, b = home[e["src"]], home[e["dst"]]
        if a != b and e["class"] != "inferred":
            links[(a, b)] += e["weight"]
    return links


def _file_boxes(arch: dict[str, Any]) -> tuple[list[Box], Counter[tuple[str, str]]]:
    boxes = [
        Box(m["path"], m["label"], m["role"], m["summary"] or "", m["files"], m["symbols"]) for m in arch["modules"]
    ]
    return boxes, _links(arch, {m["id"]: m["path"] for m in arch["modules"]})


def _folder_boxes(arch: dict[str, Any]) -> tuple[list[Box], Counter[tuple[str, str]]]:
    summary_of = {g["path"]: g["summary"] for g in arch["groups"] if g["summary"]}
    path_of_group = {g["id"]: g["path"] for g in arch["groups"]}
    by_file = arch["level"] == "file"
    home = {m["id"]: path_of_group[m["group"]] if by_file else m["path"] for m in arch["modules"]}
    members: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for m in arch["modules"]:
        members[home[m["id"]]].append(m)
    labels = _group_labels(sorted(members))
    boxes = []
    for path, ms in sorted(members.items()):
        inner = any(other != path and other.startswith(path + "/") for other in members)
        ranked = sorted(ms, key=lambda m: (-m["fan_in"], -m["symbols"], m["path"]))
        boxes.append(Box(
            path=path,
            label=labels[path].replace("(raiz)", "(root)") + ("/ (own files)" if inner else ""),
            role=Counter(m["role"] for m in ms).most_common(1)[0][0],
            summary=(summary_of.get(path) if by_file else ms[0]["summary"]) or "",
            files=sum(m["files"] for m in ms),
            symbols=sum(m["symbols"] for m in ms),
            top_files=[m["label"] for m in ranked[:_TOP_FILES]] if by_file else [],
        ))
    return boxes, _links(arch, home)


def build_overview(arch: dict[str, Any]) -> Overview:
    """Choose the arrows: the shortest set that keeps every "depends on", each box's main link
    and the heaviest of those that run against the flow."""
    boxes, links = _folder_boxes(arch)
    unit, dropped = "folder", 0
    if arch["level"] == "file" and len({p for pair in links for p in pair}) < _MIN_FOLDERS:
        boxes, links = _file_boxes(arch)
        unit = "file"
        if len(boxes) > _MAX_BOXES:
            degree: Counter[str] = Counter(p for pair in links for p in pair)
            shown = {b.path for b in sorted(boxes, key=lambda b: (-degree[b.path], -b.symbols, b.path))[:_MAX_BOXES]}
            dropped = len(boxes) - len(shown)
            boxes = [b for b in boxes if b.path in shown]
            links = Counter({pair: w for pair, w in links.items() if shown.issuperset(pair)})
    linked = {p for pair in links for p in pair}
    paths = [b.path for b in boxes if b.path in linked]
    _, upward = _layers(paths, dict(links))
    down = {pair: w for pair, w in links.items() if pair not in upward}
    graph = nx.DiGraph(list(down))
    keep = set(nx.transitive_reduction(graph).edges) if graph else set()
    for p in paths:
        out = [(w, pair) for pair, w in down.items() if pair[0] == p]
        if out:
            keep.add(max(out)[1])
    against = sorted(((a, b, links[(a, b)]) for a, b in upward), key=lambda e: (-e[2], e[0], e[1]))
    return Overview(
        boxes=[b for b in boxes if b.path in linked],
        arrows=sorted(((a, b, down[(a, b)]) for a, b in keep), key=lambda e: (-e[2], e[0], e[1])),
        against=against[:_MAX_AGAINST],
        isolated=[b for b in boxes if b.path not in linked],
        unit=unit,
        dropped=dropped,
        hidden=len(down) - len(keep),
        hidden_against=max(len(against) - _MAX_AGAINST, 0),
    )


def _short(summary: str) -> list[str]:
    """The start of a docstring, wrapped for a box: without ADR numbers, code marks and tails."""
    text = re.sub(r"\s*\(ADR[^)]*(?:\)|$)", "", summary).replace("`", "")
    lines = textwrap.wrap(text, _WRAP)
    if len(lines) > _SUMMARY_LINES:
        lines = lines[:_SUMMARY_LINES]
        lines[-1] = lines[-1].rstrip(" ,;:.") + "…"
    return lines


def _box_line(node: str, box: Box, unit: str) -> str:
    icon = _ROLE_STYLE[box.role][0]
    parts = [f"{icon} <b>{_text(box.label)}</b>", *(_text(line) for line in _short(box.summary))]
    if not box.summary and box.top_files:
        parts += [_text(f) for f in box.top_files]
    size = [f"{box.symbols} symbol{'' if box.symbols == 1 else 's'}"]
    if unit == "folder":
        size.insert(0, f"{box.files} file{'' if box.files == 1 else 's'}")
    parts.append(f"<i>{' · '.join(size)}</i>")
    label = "<br/>".join(parts)
    left, right = ("[(", ")]") if box.role == "data" else ("[", "]")
    return f'{node}{left}"{label}"{right}'


def overview(arch: dict[str, Any], *, link_base: str | None = None) -> str:
    """The project at a glance. With `link_base` (`https://github.com/me/app/tree/main`), each
    box opens its folder."""
    view = build_overview(arch)
    ids = {b.path: f"b{i}" for i, b in enumerate(view.boxes)}
    lines = ["flowchart TD"]
    lines += [f"  {_box_line(ids[b.path], b, view.unit)}" for b in view.boxes]
    if view.isolated:
        names = textwrap.wrap(", ".join(b.label for b in view.isolated), _WRAP)
        names = [*names[:_ALONE_LINES], "…"] if len(names) > _ALONE_LINES else names
        lines.append(f'  alone["<i>No links found:</i><br/>{"<br/>".join(_text(n) for n in names)}"]')
    styles = []
    top = max((w for _, _, w in view.arrows), default=1)
    for n, (a, b, w) in enumerate(view.arrows):
        count = f"|{w}|" if w >= top * _LABEL_SHARE else ""
        lines.append(f"  {ids[a]} -->{count} {ids[b]}")
        styles.append(f"  linkStyle {n} stroke:#64748b,stroke-width:{1.5 + 3.5 * (w / top) ** 0.5:.1f}px")
    # Written from the upper box to the lower one: as an arrow going up, the link would enter
    # Mermaid's own layering and could turn the whole drawing upside down.
    for n, (a, b, w) in enumerate(view.against, start=len(view.arrows)):
        lines.append(f'  {ids[b]} -.-|"↑ {w}"| {ids[a]}')
        styles.append(f"  linkStyle {n} stroke:{_CYCLE_COLOR},stroke-width:1.5px")
    lines += styles
    by_role: dict[str, list[str]] = defaultdict(list)
    for b in view.boxes:
        by_role[b.role].append(ids[b.path])
    for role, nodes in by_role.items():
        _, fill, stroke, color = _ROLE_STYLE[role]
        lines.append(f"  classDef {role} fill:{fill},stroke:{stroke},color:{color},stroke-width:1.5px")
        lines.append(f"  class {','.join(nodes)} {role}")
    if view.isolated:
        lines.append("  classDef alone fill:#f8fafc,stroke:#94a3b8,color:#475569,stroke-dasharray:4 4")
        lines.append("  class alone alone")
    if link_base:
        for b in view.boxes:
            tail = "" if b.path == "." else "/" + quote(b.path)
            lines.append(f'  click {ids[b.path]} "{link_base}{tail}"')
    return "\n".join(lines) + "\n"


def overview_document(arch: dict[str, Any], *, link_base: str | None = None) -> str:
    """Markdown page: the diagram, how to read it and what each box is."""
    view = build_overview(arch)
    roles = [r for r in _ROLE_STYLE if any(b.role == r for b in view.boxes)]
    legend = " · ".join(f"{_ROLE_STYLE[r][0]} {_ROLE_NAME[r]}" for r in roles)
    out = [
        f"# Architecture ({arch['branch']})", "",
        "```mermaid", overview(arch, link_base=link_base).rstrip("\n"), "```", "",
        "**How to read it**", "",
        f"- Each box is a {view.unit}. {legend}.",
        '- An arrow means "uses": the box above depends on the box below. Thicker is more calls, imports and table '
        + "reads; the main ones have the count.",
    ]
    if view.dropped:
        out.append(f"- {view.dropped} files with fewer links are not drawn.")
    if view.hidden:
        links = "direct link is" if view.hidden == 1 else "direct links are"
        out.append(f"- {view.hidden} {links} not drawn, because the arrows already lead there through other boxes.")
    if view.against:
        more = f" {view.hidden_against} smaller ones are not drawn." if view.hidden_against else ""
        out.append(f"- Dashed red with ↑: the box below also uses the box above, which closes a dependency cycle.{more} `cognoia diagram` lists them.")
    out += ["", f"| {view.unit.capitalize()} | What it is for | Files | Symbols |", "|---|---|--:|--:|"]
    for b in [*view.boxes, *view.isolated]:
        what = (b.summary or ", ".join(b.top_files)).replace("|", "\\|")
        out.append(f"| `{b.path}` | {what} | {b.files} | {b.symbols} |")
    return "\n".join(out) + "\n"


def per_file(arch: dict[str, Any]) -> str:
    """Every module in its folder and every link between modules. Cycles are red, layer violations
    orange, table use dotted, entry points outlined in blue."""
    gid = {g["id"]: f"g{i}" for i, g in enumerate(arch["groups"])}
    mid = {m["id"]: f"m{i}" for i, m in enumerate(arch["modules"])}
    by_group: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for m in arch["modules"]:
        by_group[m["group"]].append(m)
    lines = ["flowchart TD"]
    for g in sorted(arch["groups"], key=lambda g: (g["rank"], g["order"])):
        title = g["label"] + (" (cont.)" if g["part"] > 1 else "")
        lines.append(f'  subgraph {gid[g["id"]]}["{_text(title)}"]')
        for m in sorted(by_group[g["id"]], key=lambda m: (m["rank"], m["order"])):
            lines.append(f'    {mid[m["id"]]}["{_text(m["label"])}"]')
        lines.append("  end")
    styles = []
    for n, e in enumerate(e for e in arch["edges"] if e["class"] != "inferred"):
        arrow = "-.->" if e["class"] == "sql" else "-->"
        lines.append(f"  {mid[e['src']]} {arrow}|{e['weight']}| {mid[e['dst']]}")
        if e["cycle"] or e["layer_violation"]:
            styles.append(f"  linkStyle {n} stroke:{_CYCLE_COLOR if e['cycle'] else _LAYER_COLOR},stroke-width:2px")
    lines += styles
    cyclic = sorted({mid[x] for e in arch["edges"] if e["cycle"] for x in (e["src"], e["dst"])})
    entries = [mid[m["id"]] for m in arch["modules"] if m["entry"]]
    lines.append("  classDef entry stroke:#2563eb,stroke-width:3px")
    lines.append(f"  classDef cycle stroke:{_CYCLE_COLOR},stroke-width:2px")
    if entries:
        lines.append(f"  class {','.join(entries)} entry")
    if cyclic:
        lines.append(f"  class {','.join(cyclic)} cycle")
    return "\n".join(lines) + "\n"


_GITHUB_REMOTE = re.compile(r"github\.com[:/]([\w.-]+)/([\w.-]+?)(?:\.git)?/?$")


def github_base(repo_root: Path, branch: str) -> str | None:
    """`https://github.com/<owner>/<repo>/tree/<branch>` when `origin` is on GitHub and the
    project is the root of the repository. Read from the local Git config; nothing is sent."""
    repo = open_repository(repo_root)
    if repo is None or repo.workdir is None or Path(repo.workdir).resolve() != repo_root.resolve():
        return None
    url = next((r.url for r in repo.remotes if r.name == "origin"), None)
    m = _GITHUB_REMOTE.search(url or "")
    return f"https://github.com/{m.group(1)}/{m.group(2)}/tree/{quote(branch)}" if m else None
