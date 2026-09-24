import ast
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
GTK = ROOT / "gtk_port" / "updater1c_gtk.py"


class PlatformResolverRelease1218Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text = GTK.read_text(encoding="utf-8")
        cls.tree = ast.parse(cls.text)

    def top_function(self, name):
        found = [
            node for node in self.tree.body
            if isinstance(node, ast.FunctionDef) and node.name == name
        ]
        self.assertEqual(len(found), 1, name)
        return found[0]

    def class_method(self, class_name, method_name):
        cls = next(
            node for node in self.tree.body
            if isinstance(node, ast.ClassDef) and node.name == class_name
        )
        found = [
            node for node in cls.body
            if isinstance(node, ast.FunctionDef)
            and node.name == method_name
        ]
        self.assertEqual(len(found), 1, f"{class_name}.{method_name}")
        return found[0]

    def source_of(self, node):
        return ast.get_source_segment(self.text, node) or ""

    def test_platform_root_and_resolver_exist(self):
        for name in (
            "platform_root_from_settings",
            "find_platform_version_dirs",
            "platform_rule_matches",
            "resolve_platform_version",
            "resolve_platform_executable",
        ):
            self.top_function(name)

    def test_base_selector_uses_resolver_not_legacy_selected_platform(self):
        src = self.source_of(
            self.top_function("select_platform_exe_for_base")
        )
        self.assertIn("resolve_platform_executable", src)
        self.assertNotIn('settings.get("selected_platform")', src)
        self.assertNotIn("find_1cestart(", src)

    def test_settings_use_platform_root(self):
        src = self.source_of(
            self.class_method("MainWindow", "_build_settings_tab")
        )
        self.assertIn("Каталог установки платформ 1С:", src)
        self.assertNotIn("Платформа для запуска:", src)

        form = self.source_of(
            self.class_method("MainWindow", "_form_tab")
        )
        self.assertIn('"platform_root"', form)

    def test_web_resolver_has_no_obsolete_hardcoded_version(self):
        src = self.source_of(
            self.class_method("MainWindow", "resolve_web_1c_executable")
        )
        self.assertNotIn("8.3.27.1786", src)
        self.assertIn("resolve_platform_executable", src)

    def test_platform_picker_is_scrollable_and_large(self):
        src = self.source_of(
            self.class_method("PlatformVersionSelectDialog", "__init__")
        )
        self.assertIn("Gtk.ScrolledWindow", src)
        self.assertIn("set_default_size(860, 520)", src)
        self.assertIn("resolve_platform_version", src)


if __name__ == "__main__":
    unittest.main()
