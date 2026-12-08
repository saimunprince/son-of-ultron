"""EVOLUTION_PLAN direction 16 (dependency mapping): repo_map names what a module imports and what imports it, read from
the source, lazy imports inside functions too."""

from pathlib import Path

from syrax import selfedit

ROOT = Path(selfedit.REPO_ROOT)


def test_the_graph_reads_top_level_and_lazy_imports():
    g = selfedit.import_graph(ROOT)
    assert "journal" in g["capmatrix"] or "journal" in g["core"]
    assert "presence" in g["core"]  # imported inside a function in core.py
    assert "selfedit" in g["journal"]  # the recovery of a cut apply_patch, lazily
    assert all(not m.startswith("test_") for m in g)


def test_imported_by_and_the_rendered_map(tmp_path):
    g = selfedit.import_graph(ROOT)
    assert "core" in selfedit.imported_by(g, "presence")
    text = selfedit.render_map(ROOT, "presence")
    assert "imports (from the source" in text and "presence: imports" in text and "imported by" in text


def test_a_tiny_tree(tmp_path):
    d = tmp_path / "backend" / "syrax"
    d.mkdir(parents=True)
    (d / "a.py").write_text("from syrax import b\n\ndef f():\n    import syrax.c\n")
    (d / "b.py").write_text("from syrax.c import X\n")
    (d / "c.py").write_text("import os\n")
    (d / "test_a.py").write_text("from syrax import a\n")
    g = selfedit.import_graph(tmp_path)
    assert g == {"a": ["b", "c"], "b": ["c"], "c": []}
    assert selfedit.imported_by(g, "c") == ["a", "b"]
