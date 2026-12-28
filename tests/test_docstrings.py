"""Every public class, method and function of the e2a package has a description, so an editor shows help (E2A-080)."""
import ast
from pathlib import Path

import e2a


def undescribed(node, where):
    for item in node.body:
        if isinstance(item, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and not item.name.startswith('_'):
            if not (ast.get_docstring(item) or '').strip():
                yield f'{where}.{item.name} (line {item.lineno})'
            if isinstance(item, ast.ClassDef):
                yield from undescribed(item, f'{where}.{item.name}')


def test_every_public_name_has_a_docstring():
    files = sorted(Path(e2a.__file__).parent.glob('*.py'))
    missing = [name for path in files for name in undescribed(ast.parse(path.read_text(encoding='utf-8')), path.stem)]
    assert len(files) > 30 and missing == [], 'write what it does, from the code: ' + ', '.join(missing)


def test_the_check_finds_a_missing_description():
    source = 'class A:\n    "a"\n    def b(self): pass\n    def _c(self): pass\n'
    assert list(undescribed(ast.parse(source), 'm')) == ['m.A.b (line 3)']
