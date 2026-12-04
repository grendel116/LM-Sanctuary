"""Tests for Oasis BehaviorPackage SLM Sidecar (:8082) & Public Card Compiler."""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "packages"))

from flask import Flask
from oasis.routes.oasis import oasis_bp
from oasis import slm_sidecar


class OasisSlmPackagesTests(unittest.TestCase):
    def setUp(self) -> None:
        slm_sidecar.clear_actor_turns()

    def test_public_card_and_theme_load_without_kdbx_vault(self) -> None:
        card, theme = slm_sidecar.load_public_card_and_theme("sebile", user_name="Visitor")
        self.assertEqual(card["name"], "Sebile")
        self.assertTrue(len(card["description"]) > 20)
        self.assertEqual(theme["primary_accent"], "#A855F7")
        self.assertIn("Visitor", card["first_mes"])

    def test_offline_fallback_uses_card_greeting_on_talk_open_and_silent_periodic(self) -> None:
        with mock.patch.object(slm_sidecar, "_resolve_active_chat_endpoint", return_value=(None, {})):
            open_res = slm_sidecar.decide_package_action(
                {
                    "actor_id": "sebile_01",
                    "card_id": "sebile",
                    "package_id": "sanctuary:pkg_sebile_dialogue",
                    "goal_directive": "Greet Visitor.",
                    "allowed_actions": ["stay", "sit_lounge", "wade_in_pool"],
                    "trigger": "talk_open",
                }
            )
            self.assertTrue(open_res["ok"])
            self.assertEqual(open_res["source"], "card_fallback")
            self.assertTrue(len(open_res["speech"]) > 5)
            self.assertNotIn("narration", open_res)
            self.assertNotIn("*", open_res["speech"])
            self.assertEqual(open_res["action"], "stay")

            per_res = slm_sidecar.decide_package_action(
                {
                    "actor_id": "sebile_01",
                    "card_id": "sebile",
                    "package_id": "sanctuary:pkg_sebile_poolside_sandbox",
                    "goal_directive": "Relax.",
                    "allowed_actions": ["stay", "sit_lounge"],
                    "trigger": "periodic",
                }
            )
            self.assertEqual(per_res["source"], "offline_silent")
            self.assertEqual(per_res["speech"], "")

    def test_online_slm_enforces_allowed_actions_and_ram_history(self) -> None:
        fake_resp = mock.MagicMock()
        fake_resp.raise_for_status.return_value = None
        fake_resp.json.return_value = {
            "choices": [
                {
                    "message": {
                        "content": json.dumps(
                            {
                                "action": "sit_lounge",
                                "speech": "*smiles warmly* Come sit with me on the lounge.",
                            }
                        )
                    }
                }
            ]
        }
        with mock.patch.object(slm_sidecar, "check_slm_health", return_value=True):
            with mock.patch.object(slm_sidecar._HTTP, "post", return_value=fake_resp) as post_mock:
                res = slm_sidecar.decide_package_action(
                    {
                        "actor_id": "sebile_01",
                        "card_id": "sebile",
                        "package_id": "sanctuary:pkg_sebile_dialogue",
                        "goal_directive": "Respond warmly.",
                        "allowed_actions": ["stay", "sit_lounge", "warm_at_brazier"],
                        "perception": {"actor_temp_k": 309.6, "visitor_dist_m": 1.8},
                        "player_message": "Want to sit on the couch?",
                        "trigger": "player_chat",
                    }
                )
        self.assertEqual(res["source"], "slm")
        self.assertEqual(res["action"], "sit_lounge")
        self.assertEqual(res["speech"], "Come sit with me on the lounge.")
        self.assertNotIn("narration", res)
        self.assertEqual(res["theme"]["primary_accent"], "#A855F7")
        sent_payload = post_mock.call_args.kwargs["json"]
        self.assertEqual(sent_payload["chat_template_kwargs"], {"enable_thinking": False})
        self.assertEqual(len(slm_sidecar._ACTOR_TURNS["sebile_01"]), 2)

    def test_flask_slm_status_and_decide_routes(self) -> None:
        app = Flask(__name__)
        app.register_blueprint(oasis_bp)
        client = app.test_client()

        with mock.patch.object(slm_sidecar, "check_slm_health", return_value=False):
            st = client.get("/api/oasis/slm/status")
            self.assertEqual(st.status_code, 200)
            sdata = st.get_json()
            self.assertTrue(sdata["ok"])
            self.assertEqual(sdata["port"], 8082)
            self.assertTrue(any(m["id"] == "Qwen3-4B-Q4_K_M.gguf" for m in sdata["curated_downloads"]))

            dec = client.post(
                "/api/oasis/slm/decide",
                json={
                    "actor_id": "sebile_01",
                    "card_id": "sebile",
                    "package_id": "sanctuary:pkg_sebile_dialogue",
                    "goal_directive": "Greet Visitor.",
                    "allowed_actions": ["stay", "sit_lounge"],
                    "trigger": "talk_open",
                },
            )
            self.assertEqual(dec.status_code, 200)
            self.assertEqual(dec.get_json()["speaker"], "Sebile")

    def test_ensure_slm_sidecar_started_async_downloads_or_boots(self) -> None:
        with mock.patch.object(slm_sidecar, "check_slm_health", return_value=False):
            with mock.patch.object(slm_sidecar, "SERVER_EXE", __file__):
                with mock.patch.object(slm_sidecar, "list_available_slm_models", return_value=[]):
                    with mock.patch.object(
                        slm_sidecar, "start_slm_download", return_value={"downloading": True}
                    ) as dl_mock:
                        res = slm_sidecar.ensure_slm_sidecar_started_async()
                        self.assertEqual(res["auto_action"], "downloading_default")
                        dl_mock.assert_called_once_with(
                            slm_sidecar.DEFAULT_AUTO_SLM_MODEL_ID,
                            auto_start_when_done=True,
                        )

                with mock.patch.object(
                    slm_sidecar,
                    "list_available_slm_models",
                    return_value=[{"name": "Qwen3-4B-Q4_K_M.gguf", "path": "C:/slm/q.gguf", "size_mb": 2500.0}],
                ):
                    with mock.patch.object(
                        slm_sidecar, "start_slm_sidecar", return_value={"online": True}
                    ) as start_mock:
                        res = slm_sidecar.ensure_slm_sidecar_started_async()
                        self.assertEqual(res["auto_action"], "starting")
                        import time

                        deadline = time.monotonic() + 2.0
                        while slm_sidecar._SLM_STARTING and time.monotonic() < deadline:
                            time.sleep(0.02)
                        start_mock.assert_called_once()

    def test_sync_ingame_turn_posts_to_active_program_chat_and_respects_vault_lock(self) -> None:
        import sanctuary.state as st
        from shell.vault.social_vault import VaultLockedError

        fake_runner = mock.MagicMock()
        appended: list[tuple] = []

        async def _fake_append(session_id, role, text, **kwargs):
            appended.append((session_id, role, text, kwargs))
            return True

        fake_runner.append_message_to_session.side_effect = _fake_append

        with mock.patch.object(st, "runner", fake_runner):
            with mock.patch.object(st, "broadcast_status"):
                with mock.patch("sanctuary.runners.program.get_active_program", return_value="sebile"):
                    with mock.patch("sanctuary.runners.program.get_active_session", return_value="chat_123"):
                        res = slm_sidecar.sync_ingame_turn_to_active_chat(
                            card_id="sebile",
                            speaker_name="Sebile",
                            player_message="Come sit by the pool.",
                            speech="I'd love to.",
                        )
                        self.assertEqual(res, {"chat_synced": True, "session_id": "chat_123"})
                        self.assertEqual(len(appended), 2)
                        self.assertEqual(appended[0][1], "user")
                        self.assertEqual(appended[0][2], "Come sit by the pool.")
                        self.assertEqual(appended[1][1], "program")
                        self.assertEqual(appended[1][2], "I'd love to.")

                        # Different program in Sanctuary -> do not cross-post
                        appended.clear()
                        res_other = slm_sidecar.sync_ingame_turn_to_active_chat(
                            card_id="other_npc",
                            speaker_name="Other",
                            player_message="Hi",
                            speech="Hello",
                        )
                        self.assertEqual(res_other, {"chat_synced": False})
                        self.assertEqual(appended, [])

                        # Locked KeePassXC vault -> fail closed
                        fake_runner._ensure_first_message.side_effect = VaultLockedError("locked")
                        res_locked = slm_sidecar.sync_ingame_turn_to_active_chat(
                            card_id="sebile",
                            speaker_name="Sebile",
                            player_message="Hello",
                            speech="Hi",
                        )
                        self.assertEqual(res_locked, {"chat_synced": False, "vault_locked": True})


if __name__ == "__main__":
    unittest.main()
