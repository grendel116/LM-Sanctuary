import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

REPO_ROOT = Path(__file__).resolve().parents[2]
PACKAGES_DIR = REPO_ROOT / "packages"
if str(PACKAGES_DIR) not in sys.path:
    sys.path.insert(0, str(PACKAGES_DIR))

from shell.paths import ensure_packages_path

ensure_packages_path()

from oasis import slm_sidecar


class SlmSidecarDialogueTests(unittest.TestCase):
    def test_talk_open_messages_and_json_response_parsing(self):
        msgs = slm_sidecar.build_slm_messages(
            card={"name": "Sebile", "personality": "Warm and observant"},
            inline_persona=None,
            actor_name="Sebile",
            user_name="Visitor",
            package_id="sanctuary:pkg_sebile_dialogue",
            goal_directive="Speak warmly with Visitor.",
            allowed_actions=["stay", "sit_lounge"],
            action_priorities={"stay": 1, "sit_lounge": 5},
            perception={"posture": "sitting_poolside"},
            player_message=None,
            history=[],
            trigger="talk_open",
        )
        self.assertIn("Greet them warmly", msgs[-1]["content"])
        self.assertIn('Preference order when multiple actions fit: ["sit_lounge", "stay"]', msgs[0]["content"])

        act, spk = slm_sidecar._parse_slm_json_response(
            '<think>pondering</think>\n```json\n{"action": "sit_lounge", "speech": "*smiles* The water is warm tonight."}\n```',
            ["stay", "sit_lounge"],
            expect_speech=True,
        )
        self.assertEqual(act, "sit_lounge")
        self.assertEqual(spk, "The water is warm tonight.")

        act_plain, spk_plain = slm_sidecar._parse_slm_json_response(
            "Come sit beside me by the pool.",
            ["stay", "sit_poolside"],
            expect_speech=True,
        )
        self.assertEqual(act_plain, "stay")
        self.assertEqual(spk_plain, "Come sit beside me by the pool.")

    def test_decide_package_action_uses_slm_endpoint_for_dialogue(self):
        fake_resp = MagicMock()
        fake_resp.status_code = 200
        fake_resp.raise_for_status.return_value = None
        fake_resp.json.return_value = {
            "choices": [
                {
                    "message": {
                        "content": '{"action": "stay", "speech": "Welcome back to the Sanctuary."}'
                    }
                }
            ]
        }
        with (
            patch.object(
                slm_sidecar,
                "_resolve_slm_chat_endpoint",
                return_value=("http://127.0.0.1:8082/v1/chat/completions", {"Content-Type": "application/json"}),
            ),
            patch.object(slm_sidecar._HTTP, "post", return_value=fake_resp),
        ):
            res = slm_sidecar.decide_package_action(
                {
                    "actor_id": "sebile_01",
                    "inline_persona": "Sebile",
                    "package_id": "sanctuary:pkg_sebile_dialogue",
                    "goal_directive": "Converse naturally.",
                    "allowed_actions": ["stay", "sit_lounge"],
                    "perception": {"posture": "standing"},
                    "player_message": "Hello Sebile!",
                    "trigger": "player_chat",
                }
            )
        self.assertTrue(res["ok"])
        self.assertEqual(res["source"], "slm")
        self.assertEqual(res["action"], "stay")
        self.assertEqual(res["speech"], "Welcome back to the Sanctuary.")

    def test_sebile_uses_slm_even_when_sanctuary_program_is_active(self):
        fake_resp = MagicMock()
        fake_resp.status_code = 200
        fake_resp.raise_for_status.return_value = None
        fake_resp.json.return_value = {
            "choices": [
                {
                    "message": {
                        "content": '{"action": "sit_ledge", "speech": "Come join me by the lantern-lit pool."}'
                    }
                }
            ]
        }
        with (
            patch(
                "sebile.runner.get_active_program",
                return_value="sebile",
            ),
            patch.object(slm_sidecar, "check_slm_health", return_value=True),
            patch.object(slm_sidecar._HTTP, "post", return_value=fake_resp) as post_mock,
        ):
            res = slm_sidecar.decide_package_action(
                {
                    "actor_id": "sebile_01",
                    "actor_name": "Sebile",
                    "card_id": "sebile",
                    "package_id": "sanctuary:pkg_sebile_dialogue",
                    "goal_directive": "Converse naturally.",
                    "allowed_actions": ["stay", "sit_ledge"],
                    "perception": {"place": "Sanctuary", "visitor_dist_m": 1.5},
                    "player_message": "Let's sit together.",
                    "trigger": "player_chat",
                }
            )
        self.assertEqual(res["source"], "slm")
        self.assertEqual(res["action"], "sit_ledge")
        self.assertEqual(post_mock.call_args.args[0], f"{slm_sidecar.SLM_SERVER_URL}/v1/chat/completions")
        sent = post_mock.call_args.kwargs["json"]
        self.assertNotIn("user", sent)
        self.assertEqual(sent["messages"][0]["role"], "system")

    def test_offline_slm_does_not_probe_main_model(self):
        with (
            patch.object(slm_sidecar._HTTP, "get", return_value=MagicMock(status_code=503)) as get_mock,
            patch.object(slm_sidecar._HTTP, "post") as post_mock,
        ):
            res = slm_sidecar.decide_package_action({
                "actor_id": "sebile_01", "allowed_actions": ["stay"], "trigger": "player_chat",
                "player_message": "Hello",
            })
        self.assertEqual(res["source"], "offline_notice")
        self.assertIn("SLM offline", res["offline_notice"])
        get_mock.assert_called_once_with(f"{slm_sidecar.SLM_SERVER_URL}/health", timeout=0.35)
        post_mock.assert_not_called()

    def test_periodic_messages_allow_repeated_remarks(self):
        msgs = slm_sidecar.build_slm_messages(
            card={"name": "Sebile", "personality": "Warm and observant"},
            inline_persona=None,
            actor_name="Sebile",
            user_name="Visitor",
            package_id="sanctuary:pkg_sebile_package",
            goal_directive="Relax by the dark pool.",
            allowed_actions=["stay", "wade"],
            action_priorities=None,
            perception={"actor_posture": "sitting_poolside", "visitor_dist_m": 3.2},
            player_message=None,
            history=[{"role": "assistant", "content": "I'm here. It's safe."}],
            trigger="periodic",
        )
        # Retro repeats are welcome: the prompt must not suppress them.
        self.assertIn("brief remark if natural", msgs[-1]["content"])
        self.assertNotIn("Never repeat", msgs[-1]["content"])
        self.assertEqual("I'm here. It's safe.", msgs[1]["content"])

    def test_special_dialogue_prompt_uses_description_and_instructions_only(self):
        msgs = slm_sidecar.build_slm_messages(
            card={
                "name": "Sebile",
                "description": "A kind fae companion.",
                "personality": "Secret personality text.",
                "scenario": "Secret scenario text.",
                "first_mes": "Secret greeting text.",
                "system_prompt": "Answer briefly and never invent facts.",
            },
            inline_persona=None,
            actor_name="Sebile",
            user_name="Visitor",
            package_id="sanctuary:pkg_sebile_dialogue",
            goal_directive="Respond warmly.",
            allowed_actions=["stay", "sit_ledge"],
            perception={"place": "Sanctuary"},
            player_message="What is here?",
            history=[],
            trigger="player_chat",
        )
        prompt = "\n".join(turn["content"] for turn in msgs)
        self.assertIn("A kind fae companion.", prompt)
        self.assertIn("Answer briefly and never invent facts.", prompt)
        self.assertNotIn("Secret personality text.", prompt)
        self.assertNotIn("Secret scenario text.", prompt)
        self.assertNotIn("Secret greeting text.", prompt)

    def test_recent_speech_is_explicit_and_actor_name_is_used_as_fallback(self):
        msgs = slm_sidecar.build_slm_messages(
            card=None,
            inline_persona="A cautious librarian",
            actor_name="Mara",
            user_name="Avery",
            package_id="core:pkg_library",
            goal_directive="Answer questions and offer useful choices.",
            allowed_actions=["stay", "offer_map"],
            perception={"place": "Library", "nearby": [{"name": "map table"}]},
            player_message="Where should I go next?",
            history=[
                {"role": "user", "content": "Tell me about this place."},
                {"role": "assistant", "content": "The western map table has excellent routes."},
            ],
            trigger="player_chat",
        )
        self.assertIn("You are Mara", msgs[0]["content"])
        self.assertIn("Avery", msgs[0]["content"])
        self.assertIn("Never copy", msgs[0]["content"])
        self.assertIn("Recent assistant replies", msgs[-1]["content"])
        self.assertIn("western map table", msgs[-1]["content"])

    def test_reconcile_promotes_cold_brazier_speech_from_stay_to_warm(self):
        act, spk = slm_sidecar._parse_slm_json_response(
            '{"action": "stay", "speech": "My wings are cold. I should find the brazier."}',
            ["core:act_stay", "core:act_warm", "core:act_dance"],
            expect_speech=True,
        )
        self.assertEqual(act, "core:act_warm")
        self.assertEqual(spk, "My wings are cold. I should find the brazier.")


if __name__ == "__main__":
    unittest.main()
