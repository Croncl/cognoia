"""Raw edges are held for the whole run, so they stay compact across processes (ADR-071)."""

import pickle

from cognoia.ast_engine.records import RawEdgeRef


def test_raw_edges_survive_pickling_with_shared_names_and_no_instance_dict() -> None:
    callee = b"kfree".decode()  # built at runtime: not interned by the compiler
    refs = [
        RawEdgeRef("n1", callee, "CALLS", on_object=True, receiver=b"ptr".decode(), src_file="a.c"),
        RawEdgeRef("n2", b"kfree".decode(), "CALLS", bare=True, src_file="b.c"),
    ]
    back = pickle.loads(pickle.dumps(refs))  # what a worker's result goes through

    assert back == refs
    assert back[0].target_name is back[1].target_name
    assert not hasattr(back[0], "__dict__")
