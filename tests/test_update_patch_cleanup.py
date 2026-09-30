import ast
from pathlib import Path

SOURCE = Path(__file__).resolve().parents[1] / "gtk_port" / "updater1c_gtk.py"


def load_static_method(name):
    tree = ast.parse(SOURCE.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == name:
            node.decorator_list = []
            module = ast.Module(body=[node], type_ignores=[])
            ast.fix_missing_locations(module)
            ns = {}
            exec(compile(module, str(SOURCE), "exec"), ns, ns)
            return ns[name]
    raise AssertionError(f"method {name} not found")


def test_is_ef_patch_name_only_by_prefix():
    f = load_static_method("is_ef_patch_name")
    assert f("EF_188")
    assert f("ef_00_12345")
    assert f(" Ef_Test ")
    assert not f("MyExtension")
    assert not f("CEF_188")
    assert not f("Patch_EF_188")
    assert not f("")


def test_parse_extension_names_keeps_normal_extensions():
    f = load_static_method("parse_extension_names_from_dumpdbcfglist")
    text = """
EF_188
UshiAddRoznica
MyCompany
Custom.Tools
"""
    assert f(text) == ["EF_188", "UshiAddRoznica", "MyCompany", "Custom.Tools"]


def test_parse_extension_names_accepts_key_value_format():
    f = load_static_method("parse_extension_names_from_dumpdbcfglist")
    text = """
Extension: EF_188
Имя=UshiAddRoznica
"""
    values = f(text)
    assert "EF_188" in values
    assert "UshiAddRoznica" in values
