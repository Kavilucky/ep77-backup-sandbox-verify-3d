"""Проверки логики без Docker и хранилища: команды подменяются."""
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import verify_backup as v

CFG = {"REQUIRED_TABLES": "clients,orders", "FRESH_TABLE": "orders", "FRESH_COLUMN": "created_at", "BACKUP_PASS": "test-only"}


class FakeDocker:
    def __init__(self, rows="12", age="3.5", tables="t", restore=0):
        self.rows, self.age, self.tables, self.restore, self.calls = rows, age, tables, restore, []

    def __call__(self, args, **kw):
        self.calls.append(args)
        if args[0] == "openssl":
            Path(args[args.index("-out") + 1]).write_bytes(b"dump")
        if "pg_restore" in args:
            return self.restore, "", "повреждение" if self.restore else ""
        sql = args[-1]
        if "to_regclass" in sql:
            return 0, self.tables, ""
        if "count(*)" in sql:
            return 0, self.rows, ""
        if "EXTRACT" in sql:
            return 0, self.age, ""
        return 0, "", ""


class VerifyTest(unittest.TestCase):
    def go(self, **kw):
        fake = FakeDocker(**kw)
        with tempfile.TemporaryDirectory() as src:
            Path(src, "shop_2026-01-01.dump.enc").write_bytes(b"x")
            code, text = v.verify(dict(CFG, BACKUP_SOURCE=src), runner=fake, sleep=lambda s: None)
        return code, text, fake

    def test_passes(self):
        code, text, fake = self.go()
        self.assertEqual(code, 0, text)
        start = next(c for c in fake.calls if c[:2] == ["docker", "run"])
        self.assertEqual(start[start.index("--network") + 1], "none")
        self.assertEqual(fake.calls[-1][:3], ["docker", "rm", "-f"])

    def test_broken_dump_fails_and_cleans_up(self):
        code, text, fake = self.go(restore=1)
        self.assertEqual(code, 1, text)
        self.assertEqual(fake.calls[-1][:3], ["docker", "rm", "-f"])

    def test_empty_tables_fail(self):
        self.assertEqual(self.go(rows="0")[0], 1)

    def test_stale_data_fails(self):
        self.assertEqual(self.go(age="90")[0], 1)

    def test_no_rows_fail(self):
        self.assertEqual(self.go(age="")[0], 1)

    def test_missing_table_fails(self):
        self.assertEqual(self.go(tables="f")[0], 1)

    def test_empty_storage_is_reported(self):
        with tempfile.TemporaryDirectory() as src:
            code, text = v.verify(dict(CFG, BACKUP_SOURCE=src), runner=FakeDocker())
        self.assertEqual(code, 2)
        self.assertIn("ПРОВАЛ", text)

    def test_bad_identifier_rejected(self):
        with self.assertRaises(v.CheckError):
            v.parse_checks(dict(CFG, REQUIRED_TABLES="orders; DROP TABLE x"))

    def test_latest_file(self):
        self.assertEqual(v.latest_name(["a_01.dump.enc", "a_03.dump.enc", "z.txt"]), "a_03.dump.enc")

    @unittest.skipUnless(shutil.which("openssl"), "нет openssl")
    def test_real_openssl_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            plain, enc = Path(tmp, "a.src"), Path(tmp, "a.dump.enc")
            plain.write_bytes(b"real dump bytes")
            subprocess.run(["openssl", "enc", "-aes-256-cbc", "-pbkdf2", "-iter", "200000", "-salt", "-pass", "pass:test-only",
                            "-in", str(plain), "-out", str(enc)], check=True, capture_output=True)
            self.assertEqual(v.decrypt(CFG, enc, v.run).read_bytes(), b"real dump bytes")


if __name__ == "__main__":
    unittest.main()
