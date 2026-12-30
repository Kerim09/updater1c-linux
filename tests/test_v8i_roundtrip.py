"""Integration with the GTK parser, using only private synthetic v8i files."""
import codecs
import copy
import errno
from pathlib import Path
import stat
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "gtk_port"))
sys.path.insert(0, str(ROOT))
from updater1c_gtk import MainWindow
import u1c_ibases_bidirectional as sync


class Profile:
    """Use actual parser methods without creating a window or scheduling startup."""
    def __init__(self, path):
        self.settings = {"one_c_ibases_path": str(path)}
        self.bases = []
        self.config = {"settings": self.settings, "bases": self.bases}
        self.config_path = path.parent / "config.json"

    def __getattr__(self, name):
        if name.startswith(("v8i_", "parse_ibases_", "read_ibases_", "normalize_imported_")):
            return getattr(MainWindow, name).__get__(self)
        raise AttributeError(name)

    def save_config_safe(self):
        return True

    def _load_bases_tree(self):
        pass

    def _append_log(self, message):
        pass


class V8iRoundTrip(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.directory = Path(work.name)
        self.db = self.directory / "База А"
        self.db.mkdir()
        self.path = self.directory / "ibases.v8i"
        self.window = Profile(self.path)
        self.path.write_bytes(self.fixture())
        self.path.chmod(0o640)

    def fixture(self, profiles=1):
        lines = ["; Заголовок"]
        for index in range(1, profiles + 1):
            lines.extend([
                "[Общая]",
                f'Connect=File="{self.db}";Usr="profile{index}";',
                f"ID=00000000-0000-4000-8000-{index:012d}",
                "Folder=/Тест/Данные",
                f"OrderInList={index * 100}",
                "Version=8.5.*",
                "App=Auto",
                "; keep this comment",
                'Extension="X=""a"";b"',
            ])
        # Deliberately no final newline and no separator before each section.
        return codecs.BOM_UTF8 + "\r\n".join(lines).encode()

    def imported(self, count=1):
        self.path.write_bytes(self.fixture(count))
        sync._reconcile_from_v8i(self.window, automatic=True)
        return copy.deepcopy(self.window.bases)

    def test_noop_preserves_bom_spacing_and_final_newline(self):
        doc = sync._read_document(self.path)
        self.assertFalse(sync._write_document(self.path, doc))
        self.assertEqual(self.path.read_bytes(), self.fixture())

    def test_rename_preserves_two_same_name_profiles_and_order(self):
        before = self.imported(2)
        self.assertEqual(len(before), 2)
        after = copy.deepcopy(before)
        after[0]["name"] = "Первый"
        sync._sync_delta(self.window, before, after)
        expected = self.fixture(2).replace("[Общая]".encode(), "[Первый]".encode(), 1)
        self.assertEqual(self.path.read_bytes(), expected)
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o640)

    def test_delete_uses_id_even_when_all_connection_fields_match(self):
        raw = self.fixture(2).replace(b"profile2", b"profile1")
        self.path.write_bytes(raw)
        sync._reconcile_from_v8i(self.window, automatic=True)
        before = copy.deepcopy(self.window.bases)
        self.assertEqual(len(before), 2)
        sync._sync_delta(self.window, before, [copy.deepcopy(before[0])])
        sections = sync._read_document(self.path)["sections"]
        self.assertEqual(len(sections), 1)
        self.assertEqual(sync._section_values(sections[0])["id"],
                         "00000000-0000-4000-8000-000000000001")

    def test_change_connection_preserves_id_comments_and_extension(self):
        before = self.imported()
        moved = self.directory / "База Б"
        moved.mkdir()
        after = [dict(before[0], connect=str(moved))]
        sync._sync_delta(self.window, before, after)
        expected = self.fixture().replace(str(self.db).encode(), str(moved).encode())
        self.assertEqual(self.path.read_bytes(), expected)

    def test_version_round_trip_and_external_independent_change(self):
        before = self.imported()
        self.assertEqual(before[0]["platform_version"], "8.5.*")
        external = self.fixture().replace("[Общая]".encode(), "[Новое имя]".encode())
        self.path.write_bytes(external)
        after = [dict(before[0], platform_version="8.3.*")]
        sync._sync_delta(self.window, before, after)
        self.assertEqual(self.path.read_bytes(), external.replace(b"8.5.*", b"8.3.*"))
        self.window.bases = after
        sync._reconcile_from_v8i(self.window, automatic=True)
        self.assertEqual(self.window.bases[0]["name"], "Новое имя")

    def test_same_field_conflict_keeps_external_change(self):
        before = self.imported()
        external = self.fixture().replace("[Общая]".encode(), "[Внешняя]".encode())
        self.path.write_bytes(external)
        with self.assertRaises((ValueError, RuntimeError, OSError)):
            sync._sync_delta(self.window, before, [dict(before[0], name="Локальная")])
        self.assertEqual(self.path.read_bytes(), external)

    def test_missing_ids_and_case_distinct_paths(self):
        a = dict(name="Общая", kind="file", connect=str(self.db), user="a")
        b = dict(a, user="b")
        c = dict(a, connect=str(self.db).lower())
        self.assertNotEqual(sync._sync_key(a), sync._sync_key(c))
        self.assertNotEqual(sync._sync_key(a), sync._sync_key(b))

    def test_stale_document_must_not_overwrite_newer_file(self):
        document = sync._read_document(self.path)
        external = self.fixture(2)
        self.path.write_bytes(external)
        document["sections"][0]["lines"].append("Feature=changed")
        with self.assertRaises((ValueError, RuntimeError, OSError)):
            sync._write_document(self.path, document)
        self.assertEqual(self.path.read_bytes(), external)

    def test_invalid_utf8_after_bom_is_not_rewritten(self):
        invalid = self.fixture() + b"\xff"
        self.path.write_bytes(invalid)
        with self.assertRaises((ValueError, RuntimeError, OSError)):
            sync._write_document(self.path, sync._read_document(self.path))
        self.assertEqual(self.path.read_bytes(), invalid)

    def test_failed_replace_leaves_no_backup_or_staging_files(self):
        expected = set(self.directory.iterdir())
        for error in (errno.ENOSPC, errno.EACCES):
            with self.subTest(error=error):
                doc = sync._read_document(self.path)
                doc["sections"][0]["lines"].append("Feature=changed")
                with patch("os.replace", side_effect=OSError(error, "synthetic")):
                    with self.assertRaises(OSError):
                        sync._write_document(self.path, doc)
                self.assertEqual(self.path.read_bytes(), self.fixture())
                self.assertEqual(set(self.directory.iterdir()), expected)
