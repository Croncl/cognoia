from cognoia.ast_engine.extract import extract_code_source


def test_same_named_symbols_on_one_line_get_unique_ids() -> None:
    # Regression: several same-named functions on one line used to collide on
    # `name@line` and crash indexing with UNIQUE constraint failed: code_nodes.id.
    src = "const r = { f: x => x.a, g: { f: x => x.b }, h: { f: x => x.c } }\n"
    ex = extract_code_source(branch="main", rel_path="a.js", language="javascript", source_text=src)
    same = [n.id for n in ex.nodes if n.name == "f"]
    assert len(same) == 3
    ids = [n.id for n in ex.nodes]
    assert len(ids) == len(set(ids))
