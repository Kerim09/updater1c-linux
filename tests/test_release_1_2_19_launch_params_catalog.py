from pathlib import Path
import ast
import unittest

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "gtk_port" / "updater1c_gtk.py"


class LaunchParamsCatalogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text = SOURCE.read_text(encoding="utf-8")
        cls.tree = ast.parse(cls.text)

    def test_catalog_exists_and_has_expected_sections(self):
        self.assertIn("LAUNCH_PARAM_CATALOG", self.text)
        for section in ("Интерфейс", "Обновление", "Сеанс", "Аутентификация", "Локализация", "Отладка"):
            self.assertIn(section, self.text)

    def test_important_existing_presets_are_preserved(self):
        for value in ("/DisableStartupDialogs", "/DisableStartupMessages", "-NoTruncate", "-Dynamic+", "-Dynamic-", "/C "):
            self.assertIn(value, self.text)

    def test_dialog_supports_catalog_selection_and_manual_text(self):
        self.assertIn('self.catalog.connect("row-activated", self.on_catalog_activated)', self.text)
        self.assertIn("def on_add_selected", self.text)
        self.assertIn("def append_param", self.text)
        self.assertIn("def get_text", self.text)

    def test_launch_path_still_uses_shlex_split(self):
        self.assertIn("args.extend(shlex.split(launch_params))", self.text)


if __name__ == "__main__":
    unittest.main()
