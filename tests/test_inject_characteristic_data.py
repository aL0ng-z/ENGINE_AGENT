"""Tests for the safe characteristic-data injection maintenance CLI."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import inject_characteristic_data as injector

CSV_CONTENT = """BackPressure(Pa),MassFlow(kg/s),PressureRatio,Efficiency
5000,1.25001,1.42,0.81
6000,1.20001,1.45,0.83
7000,1.10001,1.48,0.80
"""


class InjectCharacteristicDataTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary_directory.cleanup)
        self.sandbox = Path(self.temporary_directory.name)
        self.project_root = self.sandbox / "repo"
        self.sessions_root = self.project_root / "sessions"
        self.input_root = (
            self.project_root / "geometry_generate" / "characteristic_results" / "task_test"
        )
        self.scheme_dir = self.input_root / "scheme2_v1"
        self.sessions_root.mkdir(parents=True)
        self.scheme_dir.mkdir(parents=True)

        self.session_path = self.sessions_root / "session_test.json"
        self.original_document = {
            "current_state": {
                "characteristic_results": {},
                "performance_comparison": {"scheme2_v1": {"evaluation": {"ok": True}}},
            },
            "_save_time": "old",
        }
        self.session_path.write_text(
            json.dumps(self.original_document, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        self.csv_path = self.scheme_dir / "characteristic_2_100pct.csv"
        self.csv_path.write_text(CSV_CONTENT, encoding="utf-8")

    def inject(self, *, apply: bool = False) -> injector.InjectionSummary:
        return injector.inject_characteristic_data(
            project_root=self.project_root,
            session_path=Path("sessions") / self.session_path.name,
            input_dir=self.input_root.relative_to(self.project_root),
            task_id="task_test",
            schemes=[injector.SchemeVersion(2, 1)],
            apply=apply,
        )

    def test_dry_run_is_default_and_does_not_write_or_backup(self) -> None:
        original_bytes = self.session_path.read_bytes()

        summary = self.inject()

        self.assertFalse(summary.applied)
        self.assertIsNone(summary.backup_path)
        self.assertEqual(summary.scheme_keys, ("scheme2_v1",))
        self.assertEqual(self.session_path.read_bytes(), original_bytes)
        self.assertEqual(list(self.sessions_root.glob("*.bak")), [])

        parsed = injector.build_parser().parse_args(
            [
                "--session",
                str(self.session_path),
                "--input",
                str(self.input_root),
                "--task",
                "task_test",
                "--scheme",
                "2:1",
            ]
        )
        self.assertFalse(parsed.apply)

    def test_apply_creates_exact_backup_and_atomically_updates_json(self) -> None:
        original_bytes = self.session_path.read_bytes()

        summary = self.inject(apply=True)

        self.assertTrue(summary.applied)
        self.assertIsNotNone(summary.backup_path)
        assert summary.backup_path is not None
        self.assertEqual(summary.backup_path.read_bytes(), original_bytes)
        updated = json.loads(self.session_path.read_text(encoding="utf-8"))
        result = updated["current_state"]["characteristic_results"]["scheme2_v1"]
        self.assertEqual(result["task_id"], "task_test")
        self.assertEqual(result["speed_results"]["1.0"]["num_points"], 3)
        comparison = updated["current_state"]["performance_comparison"]["scheme2_v1"]
        self.assertEqual(comparison["evaluation"], {"ok": True})
        self.assertEqual(comparison["characteristic"]["status"], "success")
        self.assertNotEqual(updated["_save_time"], "old")
        self.assertEqual(list(self.sessions_root.glob("*.tmp")), [])

    def test_session_outside_allowed_root_is_rejected(self) -> None:
        outside_session = self.sandbox / "outside.json"
        outside_session.write_text(
            json.dumps({"current_state": {}}),
            encoding="utf-8",
        )

        with self.assertRaisesRegex(injector.ValidationError, "outside allowed root"):
            injector.inject_characteristic_data(
                project_root=self.project_root,
                session_path=outside_session,
                input_dir=self.input_root,
                task_id="task_test",
                schemes=[injector.SchemeVersion(2, 1)],
            )

    def test_canonical_var_layout_is_accepted_before_legacy_layout(self) -> None:
        data_root = self.project_root / "runtime"
        session_path = data_root / "sessions" / "canonical.json"
        input_root = data_root / "geometry_generate" / "characteristic_results" / "task_test"
        scheme_dir = input_root / "scheme2_v1"
        session_path.parent.mkdir(parents=True)
        scheme_dir.mkdir(parents=True)
        session_path.write_text(
            json.dumps(self.original_document, ensure_ascii=False),
            encoding="utf-8",
        )
        (scheme_dir / self.csv_path.name).write_text(CSV_CONTENT, encoding="utf-8")

        with patch.dict("os.environ", {"ENGINE_AGENT_DATA_DIR": str(data_root)}, clear=False):
            summary = injector.inject_characteristic_data(
                project_root=self.project_root,
                session_path=session_path,
                input_dir=input_root,
                task_id="task_test",
                schemes=[injector.SchemeVersion(2, 1)],
            )

        self.assertFalse(summary.applied)
        self.assertEqual(summary.scheme_keys, ("scheme2_v1",))

    @unittest.skipUnless(os.name == "nt", "Windows path alias behavior")
    def test_windows_short_and_long_root_aliases_share_one_containment_boundary(
        self,
    ) -> None:
        short_path = Path("C:/Users/RUNNER~1/AppData/Local/Temp/repo/sessions/a.json")
        long_root = Path("C:/Users/runneradmin/AppData/Local/Temp/repo/sessions")

        with patch.object(injector.os.path, "samefile", return_value=True):
            relative = injector._relative_to_existing_root(short_path, long_root)

        self.assertEqual(relative, Path("a.json"))

    def test_invalid_session_structure_is_rejected_without_changes(self) -> None:
        self.session_path.write_text(
            json.dumps({"current_state": []}),
            encoding="utf-8",
        )
        original_bytes = self.session_path.read_bytes()

        with self.assertRaisesRegex(injector.ValidationError, "current_state object"):
            self.inject(apply=True)

        self.assertEqual(self.session_path.read_bytes(), original_bytes)
        self.assertEqual(list(self.sessions_root.glob("*.bak")), [])

    def test_bad_csv_aborts_the_whole_injection(self) -> None:
        self.csv_path.write_text(
            "BackPressure(Pa),MassFlow(kg/s),PressureRatio,Efficiency\n" "6000,nan,1.4,0.8\n",
            encoding="utf-8",
        )
        original_bytes = self.session_path.read_bytes()

        with self.assertRaisesRegex(injector.ValidationError, "non-finite"):
            self.inject(apply=True)

        self.assertEqual(self.session_path.read_bytes(), original_bytes)
        self.assertEqual(list(self.sessions_root.glob("*.bak")), [])

    def test_duplicate_scheme_arguments_are_rejected(self) -> None:
        with self.assertRaisesRegex(injector.ValidationError, "duplicate"):
            injector.inject_characteristic_data(
                project_root=self.project_root,
                session_path=self.session_path,
                input_dir=self.input_root,
                task_id="task_test",
                schemes=[injector.SchemeVersion(2, 1), injector.SchemeVersion(2, 1)],
            )

    def test_symbolic_link_session_is_rejected_when_supported(self) -> None:
        link_path = self.sessions_root / "linked.json"
        try:
            link_path.symlink_to(self.session_path)
        except OSError:
            self.skipTest("symbolic links are unavailable in this environment")

        with self.assertRaisesRegex(injector.ValidationError, "symbolic link"):
            injector.inject_characteristic_data(
                project_root=self.project_root,
                session_path=link_path,
                input_dir=self.input_root,
                task_id="task_test",
                schemes=[injector.SchemeVersion(2, 1)],
            )


if __name__ == "__main__":
    unittest.main()
