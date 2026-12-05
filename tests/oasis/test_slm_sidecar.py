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

    def test_decide_package_action_uses_active_local_endpoint_for_dialogue(self):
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
                "_resolve_active_chat_endpoint",
                return_value=("http://127.0.0.1:1234", {"Content-Type": "application/json"}),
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

    def test_periodic_messages_allow_repeated_remarks(self):
        msgs = slm_sidecar.build_slm_messages(
            card={"name": "Sebile", "personality": "Warm and observant"},
            inline_persona=None,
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


if __name__ == "__main__":
    unittest.main()
