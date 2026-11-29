from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from cryptography.fernet import Fernet

from backend.core.models import AccountProfile, TaskItemResult
from backend.core.registry import ModuleRegistry
from backend.core.storage import SQLitePlatformStore
from backend.modules.mihoyo.adapter import module as mihoyo_module


class PlatformCoreTests(unittest.TestCase):
    def test_registry_and_mihoyo_module_manifest(self) -> None:
        registry = ModuleRegistry()
        registry.register(mihoyo_module)

        manifest = registry.get("mihoyo").get_manifest()
        self.assertEqual(manifest.display_name, "米游社")
        self.assertEqual(registry.get("mihoyo").list_tasks()[0].task_id, "mihoyo.game_checkin")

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
