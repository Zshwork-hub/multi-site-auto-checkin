from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock, patch

from cryptography.fernet import Fernet

from backend.core.models import AccountProfile, TaskItemResult
from backend.core.registry import ModuleRegistry
from backend.core.settings import PlatformSettings
from backend.core.storage import BEIJING, SQLitePlatformStore, run_history_start
from backend.modules.mihoyo.adapter import module as mihoyo_module


class PlatformCoreTests(unittest.TestCase):
    def test_prune_runs_keeps_seven_beijing_days_for_all_users(self):
        with tempfile.TemporaryDirectory() as directory:
            store = SQLitePlatformStore(Path(directory) / "platform.db", Fernet.generate_key())
            settings = PlatformSettings(store, ModuleRegistry())
            now = datetime.now(BEIJING)
            cutoff = run_history_start(now)
            old_time = cutoff - timedelta(seconds=1)
            for user_id in ("fixture-one", "fixture-two"):
                scoped = store.for_user(user_id)
                binding = scoped.save_manual_cookie("mihoyo", "测试账号", "fixture")
                old = scoped.start_run("mihoyo.game_checkin", "", credential_id=binding)
                kept = scoped.start_run("mihoyo.game_checkin", "", credential_id=binding)
                scoped.finish_run(old, "failed", "已过期", (TaskItemResult("failed", "旧明细"),))
                scoped.finish_run(kept, "failed", "保留", (TaskItemResult("failed", "新明细"),))
                with store._connection() as db:
                    db.executemany("UPDATE runs SET started_at = ? WHERE id = ?", [
                        (old_time.astimezone(timezone.utc).isoformat(), old),
                        (cutoff.astimezone(timezone.utc).isoformat(), kept),
                    ])
                settings.record_missed(user_id, "mihoyo.game_checkin", old_time, now)
                settings.record_missed(user_id, "mihoyo.game_checkin", cutoff, now)

            store.prune_runs(now)

            with store._connection() as db:
                self.assertEqual(db.execute("SELECT count(*) FROM runs").fetchone()[0], 2)
                self.assertEqual(db.execute("SELECT count(*) FROM run_items").fetchone()[0], 2)
                self.assertEqual(db.execute("SELECT count(*) FROM scheduled_runs").fetchone()[0], 2)
            for user_id in ("fixture-one", "fixture-two"):
                runs = store.for_user(user_id).list_runs(failed_only=True)
                self.assertEqual([(run.summary, run.credential_name) for run in runs], [("保留", "测试账号")])

    def test_registry_and_mihoyo_module_manifest(self) -> None:
        registry = ModuleRegistry()
        registry.register(mihoyo_module)

        manifest = registry.get("mihoyo").get_manifest()
        self.assertEqual(manifest.display_name, "米游社")
        self.assertEqual(registry.get("mihoyo").list_tasks()[0].task_id, "mihoyo.game_checkin")

    @patch("backend.modules.mihoyo.adapter.requests.Session")
    @patch("backend.modules.mihoyo.adapter._sign_role", return_value=(True, "今日已签到"))
    def test_mihoyo_detects_and_runs_all_roles_from_an_existing_binding(
        self, sign_role: Mock, session_factory: Mock,
    ) -> None:
        roles = {
            "hk4e_cn": [
                {"game_uid": "100000001", "region": "cn_gf01"},
                {"game_uid": "500000001", "region": "cn_qd01"},
            ],
            "hyg_cn": [{"game_uid": "100000001", "region": "prod_gf_cn"}],
        }
        session = session_factory.return_value.__enter__.return_value

        def role_response(url, *, params, **kwargs):
            response = Mock()
            response.json.return_value = {
                "retcode": 0, "data": {"list": roles.get(params["game_biz"], [])},
            }
            return response

        session.get.side_effect = role_response
        credential = {"credential_id": "existing-binding", "cookie": "fake-cookie"}
        profiles = mihoyo_module.discover_accounts(credential)

        self.assertEqual(
            [(profile.metadata["game_name"], profile.metadata["region_name"]) for profile in profiles],
            [("原神", "天空岛"), ("原神", "世界树"), ("星布谷地", "露卡之心")],
        )
        self.assertEqual(len({profile.account_id for profile in profiles}), 3)
        for profile in profiles:
            self.assertEqual(profile.credential_id, "existing-binding")
            result = mihoyo_module.execute_task("mihoyo.game_checkin", profile, credential)
            self.assertEqual(result.status, "success")
        self.assertEqual([call.args[3].game_biz for call in sign_role.call_args_list], [
            "hk4e_cn", "hk4e_cn", "hyg_cn",
        ])

    def test_manual_cookie_is_encrypted_and_accounts_are_metadata_only(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "platform.db"
            store = SQLitePlatformStore(database, Fernet.generate_key())
            credential_id = store.save_manual_cookie("mihoyo", "测试账号", "cookie-secret")

            self.assertEqual(store.get_credential(credential_id)["cookie"], "cookie-secret")
            profile = AccountProfile(
                account_id="profile-1",
                module_id="mihoyo",
                name="旅行者",
                external_uid="10001",
                credential_id=credential_id,
                metadata={"game": "原神", "game_biz": "hk4e_cn", "region": "cn_gf01"},
            )
            same_uid_other_game = AccountProfile(
                account_id="profile-2",
                module_id="mihoyo",
                name="星穹铁道角色",
                external_uid="10001",
                credential_id=credential_id,
                metadata={"game": "星穹铁道", "game_biz": "hkrpg_cn", "region": "cn_gf01"},
            )
            store.upsert_accounts(credential_id, [profile, same_uid_other_game])
            listed = store.list_accounts("mihoyo")
            self.assertEqual(len(listed), 2)
            self.assertEqual({item.credential_id for item in listed}, {credential_id})
            self.assertTrue(all("cookie-secret" not in item.metadata.values() for item in listed))

            run_id = store.start_run("mihoyo.game_checkin", "profile-1")
            store.finish_run(
                run_id,
                "success",
                "今日已签到",
                (TaskItemResult("success", "今日已签到", "原神", "10001"),),
            )
            run = store.get_run(run_id)
            self.assertEqual(run.status, "success")
            self.assertEqual(run.summary, "今日已签到")

    def test_mihoyo_manual_credential_validation(self) -> None:
        valid, message = mihoyo_module.validate_credential({"cookie": "cookie"})
        self.assertTrue(valid)
        self.assertIn("通过", message)
        invalid, message = mihoyo_module.validate_credential({})
        self.assertFalse(invalid)
        self.assertIn("Cookie", message)


if __name__ == "__main__":
    unittest.main()
