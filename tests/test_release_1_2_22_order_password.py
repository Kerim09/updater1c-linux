import ast
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "gtk_port" / "updater1c_gtk.py"


class Release122Regression(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text = SOURCE.read_text(encoding="utf-8")
        cls.tree = ast.parse(cls.text)

    def method(self, name):
        found = [
            node for node in ast.walk(self.tree)
            if isinstance(node, ast.FunctionDef) and node.name == name
        ]
        self.assertEqual(
            len(found),
            1,
            f"{name}: expected one method, got {len(found)}",
        )
        return ast.get_source_segment(self.text, found[0]) or ""

    def test_main_fix_markers_exist(self):
        for marker in (
            "UPDATER1C_FIX_1_2_22_ORDER_PASSWORD",
            "UPDATER1C_FIX_1_2_22_PASSWORD_CLEAR",
            "UPDATER1C_FIX_1_2_22_PASSWORD_APPLY",
            "UPDATER1C_FIX_1_2_22_ORDER_SAVE",
            "UPDATER1C_FIX_1_2_22_ORDER_MOVE",
            "UPDATER1C_FIX_1_2_22_CREDENTIALS_PAIR",
        ):
            self.assertIn(marker, self.text)

    def test_order_save_persists_primary_model(self):
        src = self.method("save_bases_order_from_tree")
        self.assertIn("new_bases = self.collect_bases_from_tree()", src)
        self.assertIn("self.bases = new_bases", src)
        self.assertIn('self.config["bases"] = self.bases', src)
        self.assertIn("self.save_config_safe()", src)

    def test_move_up_saves_order(self):
        src = self.method("on_move_selected_base_up")
        self.assertIn("model.swap(", src)
        self.assertIn("self.save_bases_order_from_tree()", src)

    def test_move_down_saves_order(self):
        src = self.method("on_move_selected_base_down")
        self.assertIn("model.swap(", src)
        self.assertIn("self.save_bases_order_from_tree()", src)

    def test_password_can_be_deleted(self):
        src = self.method("clear_base_password")
        self.assertIn("keyring.delete_password", src)
        self.assertIn('base["password"] = ""', src)
        self.assertIn('base["password_saved"] = False', src)
        self.assertIn('base["password_secret_id"] = ""', src)

    def test_properties_dialog_can_clear_password(self):
        src = self.method("on_edit_base")
        self.assertIn("_u1c_password_changed", src)
        self.assertIn("self.set_base_password(base, new_password)", src)
        self.assertIn("self.clear_base_password(base)", src)

    def test_top_credentials_update_all_user_aliases(self):
        self.assertIn('base["user"] = user', self.text)
        self.assertIn('base["login"] = user', self.text)
        self.assertIn('base["username"] = user', self.text)

    def test_top_credentials_use_secret_service_path(self):
        self.assertIn("self.set_base_password(base, password)", self.text)
        self.assertIn("self.clear_base_password(base)", self.text)

    def test_old_plaintext_top_password_save_is_gone(self):
        self.assertNotIn(
            'self.bases[self.current_base_index]["password"] = '
            'self.base_password.get_text()',
            self.text,
        )

    def test_no_direct_save_json_in_credentials_pair_block(self):
        marker = "UPDATER1C_FIX_1_2_22_CREDENTIALS_PAIR"
        start = self.text.index(marker)
        fragment = self.text[start:start + 1200]
        self.assertNotIn("save_json(self.config_path, self.config)", fragment)
        self.assertIn("self.save_config_safe()", fragment)


if __name__ == "__main__":
    unittest.main()
