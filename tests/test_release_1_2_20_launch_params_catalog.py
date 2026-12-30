from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "gtk_port" / "updater1c_gtk.py"

class LaunchParamsCatalog120Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text = SOURCE.read_text(encoding="utf-8")

    def test_layout_is_catalog_first(self):
        self.assertIn("box = _dialog_area(self, 980, 760)", self.text)
        self.assertIn("height = min(height, max(240, bounds.height - 96))", self.text)
        self.assertIn("dialog.set_default_size(width, height)", self.text)
        self.assertIn("catalog_sw.set_min_content_height(440)", self.text)
        self.assertIn("sw.set_min_content_height(72)", self.text)

    def test_catalog_has_modes_and_large_set(self):
        self.assertIn('(\"DESIGNER\", \"РИБ\", \"Отвязать узел РИБ от главного узла\", \"/ResetMasterNode\")', self.text)
        for key in ("/DumpIB ", "/RestoreIB ", "/IBRestoreIntegrity", "/IBCheckAndRepair", "/DumpCfg ", "/LoadCfg ", "/UpdateDBCfg", "/CheckModules", "/RunModeManagedApplication", "/WA+", "/WA-"):
            self.assertIn(key, self.text)
        self.assertGreaterEqual(self.text.count('(\"DESIGNER\"'), 20)

    def test_extended_practical_catalog(self):
        for key in (
            "/ClearCache", "/TechnicalSpecialistMode", "/UseHwLicenses+", "/UseHwLicenses-",
            "/AppAutoCheckVersion-",
            "/AppAutoInstallLastVersion-", "/DisableHomePageForms",
            "/DisableSplash", "/DisableUnrecoverableErrorMessage", "/DisplayUserNotificationList",
            "/Z ", "/TestManager", "/TestClient", "-TPort", "-TestClientID", "-TURL=",
            "/UILogRecorder", "/LogUI", "/DisableBackgroundIndexBuild", "/DumpResult ",
            "/ConfigurationRepositoryClearCache",
        ):
            self.assertIn(key, self.text)
        catalog = self.text.split("LAUNCH_PARAM_CATALOG = [", 1)[1].split("\n]", 1)[0]
        # С 1.2.26 стартер не должен отменять проверенный выбор версии и типа.
        for key in ("/AppAutoCheckVersion+", "/AppAutoInstallLastVersion+", "/AppArch", "/AppAutoCheckMode"):
            self.assertNotIn(key, catalog)
        self.assertGreaterEqual(catalog.count('("'), 75)

    def test_four_catalog_columns(self):
        self.assertIn('Gtk.ListStore(str, str, str, str)', self.text)
        self.assertIn('(\"Режим\", \"Раздел\", \"Параметр\", \"Ключ\")', self.text)
        self.assertIn('self.append_param(model[it][3])', self.text)

if __name__ == "__main__":
    unittest.main()
