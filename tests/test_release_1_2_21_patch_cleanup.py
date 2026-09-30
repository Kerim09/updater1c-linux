import ast
import unittest
from pathlib import Path

SOURCE = Path(__file__).resolve().parents[1] / "gtk_port" / "updater1c_gtk.py"

def load_static_method(name):
    tree = ast.parse(SOURCE.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == name:
            module = ast.Module(body=[node], type_ignores=[])
            ast.fix_missing_locations(module)
            ns = {}
            exec(compile(module, str(SOURCE), "exec"), ns, ns)
            return ns[name]
    raise AssertionError(f"method {name} not found")

class PatchCleanupReleaseTests(unittest.TestCase):
    def test_only_ef_prefix_is_patch(self):
        f = load_static_method("is_ef_patch_name")
        self.assertTrue(f("EF_188"))
        self.assertTrue(f("ef_00_00866293"))
        self.assertTrue(f(" EF_3899_2 "))
        self.assertFalse(f("Акцизы"))
        self.assertFalse(f("СчфНаАванс"))
        self.assertFalse(f("ПоискМарокФорма"))
        self.assertFalse(f("CleverenceIntegrationExtension"))
        self.assertFalse(f("CEF_188"))
        self.assertFalse(f("Patch_EF_188"))
        self.assertFalse(f(""))

    def test_dumpdbcfglist_real_format(self):
        parse = load_static_method("parse_extension_names_from_dumpdbcfglist")
        is_patch = load_static_method("is_ef_patch_name")
        data = """
EF_202
EF_188
EF_3855
EF_3812
EF_3843
EF_70145546
EF_3846
EF_00_00866293
EF_00_00864124
EF_3899_2
EF_00_00895763
EF_00_00898410
Акцизы
СчфНаАванс
ПоискМарокФорма
CleverenceIntegrationExtension
CleverenceMainExtension
CleverenceSSLExtension
"""
        items = parse(data)
        patches = [x for x in items if is_patch(x)]
        ordinary = [x for x in items if not is_patch(x)]
        self.assertEqual(len(patches), 12)
        self.assertIn("EF_188", patches)
        self.assertEqual(
            ordinary,
            [
                "Акцизы",
                "СчфНаАванс",
                "ПоискМарокФорма",
                "CleverenceIntegrationExtension",
                "CleverenceMainExtension",
                "CleverenceSSLExtension",
            ],
        )

    def test_cleanup_is_called_before_updatecfg(self):
        text = SOURCE.read_text(encoding="utf-8")
        call = "self.remove_ef_patches_before_release(log, base, rel, vals)"
        update = '"/UpdateCfg", str(cfu)'
        self.assertIn(call, text)
        self.assertIn(update, text)
        self.assertLess(text.index(call), text.index(update))

    def test_delete_is_single_extension_not_all_extensions(self):
        text = SOURCE.read_text(encoding="utf-8")
        start = text.index("def remove_ef_patches_before_release")
        end = text.find("\n    def ", start + 10)
        if end < 0:
            end = len(text)
        body = text[start:end]
        self.assertIn('"/DeleteCfg"', body)
        self.assertIn('"-Extension", patch_name', body)
        self.assertNotIn('"-AllExtensions"', body)

if __name__ == "__main__":
    unittest.main()
