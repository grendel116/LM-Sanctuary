"""Automatic transmission controller for Sanctuary gear-shifting (zero regex)."""

from __future__ import annotations

from dataclasses import dataclass

_ASSISTANT_TOOL_SKILLS = frozenset({
    "web_browsing",
    "portrait_generation",
    "quest_system",
    "log_journaling",
    "music_discovery",
    "feed_tuning",
    "oasis-embodiment",
})
_STORY_TOOL_SKILLS = frozenset({
    "portrait_generation",
    "log_journaling",
})

TURN_SEMANTIC_POLES: dict[str, tuple[str, ...]] = {
    "coding_intent": (
        "Edit this file in the repository, fix the bug in the codebase, and run the unit tests.",
        "Inspect the project directory, search for where this component is implemented, and refactor it.",
        "Add a new feature to the frontend or backend code and verify it builds.",
        "Add documentation, a link, or a new section to README.md or update a local project file.",
        "Edit this Oasis Form, plugin YAML, animation track, WGSL shader, or Rust engine crate and compile world.opak.",
        "Can you take a look at the code and see where that logic is handled?",
        "Let's go with Option 2 and implement that change in the code.",
    ),
    "webpage_followup": (
        "Look at the webpage please.",
        "Read the page and tell me what the documentation says.",
        "Check the link I just shared and analyze the site.",
    ),
    "urgency_or_correction": (
        "That is wrong, it did not work and you are making mistakes!",
        "Look at the webpage please, you did not read it or answer my question.",
        "Stop guessing and making things up, that is incorrect.",
        "I need this fixed ASAP, production is down and this is an urgent emergency.",
        "Why won't you use your tools properly? This is frustrating and broken.",
    ),
    "complex_topic": (
        "Can you compare the distributed system architecture trade-offs and concurrency model here?",
        "Analyze the root cause of this bug, evaluate the algorithm complexity, and design a fix.",
        "Provide an in-depth dialectical and materialist synthesis of the economic and theoretical structure.",
    ),
    "accuracy_or_research": (
        "Please fact check and verify the exact technical details from the documentation.",
        "Explain in detail how this works and summarize the key facts accurately.",
    ),
    "casual": (
        "Hey, how was your evening? How are you feeling tonight?",
        "Good morning! I just made some coffee and wanted to chat for a bit.",
        "What do you think of this? Haha that is pretty funny.",
    ),
}


_LOCAL_FILE_EXTENSIONS = frozenset({
    "py", "js", "mjs", "cjs", "ts", "tsx", "jsx", "rs", "wgsl", "glsl",
    "md", "markdown", "txt", "rst", "json", "jsonc", "yaml", "yml", "toml",
    "ini", "cfg", "conf", "env", "html", "htm", "css", "scss", "xml", "svg",
    "sql", "sh", "bash", "zsh", "ps1", "bat", "cmd", "c", "cc", "cpp", "h",
    "hpp", "go", "java", "kt", "rb", "php", "lua", "oesl", "oesm", "oesp",
    "lock", "csv",
})
_PATH_TRIM_CHARS = "\"'`()[]{}<>,;?!"
_CODING_ACTION_PHRASES = (
    "coding harness",
    "coding worked",
    "local coding",
    "openhands",
    "the harness",
    "git status",
    "git diff",
    "git add",
    "git commit",
    "git push",
    "commit this",
    "commit the",
    "push to",
    "push it",
    "run tests",
    "run the tests",
    "run pytest",
    "run npm",
    "fix the code",
    "fix this bug",
    "edit the code",
    "edit this file",
    "update the file",
    "inspect the code",
    "check the repository",
    "check the repo",
    "implement this",
    "implement the change",
    "make this change",
)


def has_explicit_coding_action(utterance: str) -> bool:
    """Detect imperative coding actions that must not bypass OpenHands."""
    low = " ".join(str(utterance or "").casefold().split())
    if any(phrase in low for phrase in _CODING_ACTION_PHRASES):
        return True
    first = low.split(" ", 1)[0] if low else ""
    return first in {
        "add",
        "build",
        "change",
        "check",
        "compile",
        "create",
        "edit",
        "fix",
        "inspect",
        "remove",
        "rename",
        "replace",
        "restore",
        "test",
        "update",
    }


def has_explicit_local_path(utterance: str) -> bool:
    """Return True when the utterance names an explicit local file or directory path (zero regex)."""
    text = str(utterance or "").strip()
    if not text:
        return False
    for raw_tok in text.split():
        tok = raw_tok.strip(_PATH_TRIM_CHARS)
        if not tok:
            continue
        low = tok.lower()
        if "://" in low:
            if low.startswith("file://") and len(tok) > 7:
                return True
            continue
        if low.startswith("www."):
            continue
        # Windows drive path: C:\... or C:/...
        if len(tok) >= 3 and tok[0].isalpha() and tok[1] == ":" and tok[2] in ("\\", "/"):
            return True
        # Relative dot-slash path: ./foo, ../bar, .\foo
        if tok.startswith(("./", "../", ".\\", "..\\")) and len(tok) > 2:
            return True
        # Slash-separated path or bare filename with a known code/doc/config extension
        if "\\" in tok or "/" in tok:
            norm = tok.replace("\\", "/")
            if norm.startswith("/") and norm.count("/") < 2:
                # Ignore single-segment slash commands like /plan or /help
                continue
            parts = [p for p in norm.split("/") if p]
            if not parts:
                continue
            # Skip bare domain/path strings like example.com/docs/readme.md
            first = parts[0]
            if "." in first and not first.startswith("."):
                continue
            base = parts[-1]
        else:
            base = tok
        if "." in base:
            stem, _, ext = base.rpartition(".")
            if stem and ext.lower() in _LOCAL_FILE_EXTENSIONS and any(ch.isalnum() for ch in stem):
                return True
    return False


def score_utterance_pedals(utterance: str) -> dict[str, float]:
    """Score an utterance against cached semantic pole exemplars using local CPU embeddings."""
    clean = " ".join(str(utterance or "").split())[:600]
    if not clean:
        return {}
    try:
        import numpy as np
        from sanctuary.utils.semantic_scorer import _encode_texts

        pole_names = list(TURN_SEMANTIC_POLES.keys())
        pole_texts: list[str] = []
        pole_counts: list[int] = []
        for name in pole_names:
            exemplars = TURN_SEMANTIC_POLES[name]
            pole_counts.append(len(exemplars))
            pole_texts.extend(exemplars)

        vecs = _encode_texts([*pole_texts, clean])
        if not vecs or len(vecs) != len(pole_texts) + 1:
            return {}
        q_vec = vecs[-1]
        scores: dict[str, float] = {}
        cursor = 0
        for name, count in zip(pole_names, pole_counts):
            scores[name] = max(float(np.dot(q_vec, vecs[cursor + i])) for i in range(count))
            cursor += count
        return scores
    except Exception:
        return {}


@dataclass(frozen=True)
class ShiftDecision:
    """Computed model gear, engaged OpenHands tool band, phase, and turn directive."""

    gear: str  # "local" | "fast" | "deep" | "vision"
    tool_band: str = "none"  # "none" | "assistant" | "coding"
    phase: str = "idle"  # "idle" | "planning" | "coding" | "cruising"
    reason: str = ""
    write_disengaged: bool = False
    directive: str = ""
    engine_load: float = 0.0


class TransmissionController:
    """Monitors prompt throttle and token load to select model gear (`local|fast|deep|vision`) and OpenHands `tool_band`."""

    def __init__(
        self,
        *,
        utterance: str = "",
        is_plan_turn: bool = False,
        is_proceed_turn: bool = False,
        active_story_mode: bool = False,
        prior_tool_error: bool = False,
        prior_coding_turn: bool = False,
        has_active_research: bool = False,
        has_active_plan: bool = False,
        has_oasis_attachment: bool = False,
        routing_policy: str = "auto",
        matched_skills: tuple[str, ...] | list[str] = (),
        is_continuation: bool = False,
    ) -> None:
        self.utterance = (utterance or "").strip()
        self.is_plan_turn = bool(is_plan_turn)
        self.is_proceed_turn = bool(is_proceed_turn)
        self.active_story_mode = bool(active_story_mode)
        self.prior_tool_error = bool(prior_tool_error)
        self.prior_coding_turn = bool(prior_coding_turn)
        self.has_active_research = bool(has_active_research)
        self.has_active_plan = bool(has_active_plan)
        self.has_oasis_attachment = bool(has_oasis_attachment)
        self.routing_policy = (routing_policy or "auto").strip().lower()
        self.matched_skills = tuple(str(s).strip() for s in (matched_skills or ()) if str(s).strip())
        self.is_continuation = bool(is_continuation)

        self.coding_engaged = False
        self.assistant_engaged = any(
            s in (_STORY_TOOL_SKILLS if self.active_story_mode else _ASSISTANT_TOOL_SKILLS)
            for s in self.matched_skills
        )
        self.web_engaged = bool(has_active_research)
        self.kickdown = bool(prior_tool_error)
        self.throttle_tier: str | None = None
        self.throttle_reason: str = ""

        self._assess_initial_throttle()
        if not self.active_story_mode and "auto_programming" in self.matched_skills:
            self.coding_engaged = True

    def _assess_initial_throttle(self) -> None:
        if self.active_story_mode:
            return
        if self.is_continuation and self.prior_coding_turn:
            self.coding_engaged = True
            self.throttle_tier = "deep"
            self.throttle_reason = "coding_continuation"
            return
        if self.prior_tool_error:
            self.throttle_tier = "deep"
            self.throttle_reason = "prior_tool_error_followup"
            self.kickdown = True
            if (
                self.prior_coding_turn
                or self.is_plan_turn
                or self.is_proceed_turn
                or self.has_active_plan
                or self.has_oasis_attachment
                or has_explicit_local_path(self.utterance)
                or (self.utterance and score_utterance_pedals(self.utterance).get("coding_intent", 0.0) >= 0.48)
            ):
                self.coding_engaged = True
            return

        has_local_path = has_explicit_local_path(self.utterance)
        has_coding_action = has_explicit_coding_action(self.utterance)
        if (
            self.is_plan_turn
            or self.is_proceed_turn
            or self.has_active_plan
            or self.has_oasis_attachment
            or has_local_path
            or has_coding_action
            or "```" in self.utterance
            or "Traceback (most recent call last)" in self.utterance
        ):
            self.throttle_tier = "deep"
            self.throttle_reason = (
                "oasis_form_work"
                if self.has_oasis_attachment
                else ("explicit_file_path" if has_local_path else "complex_topic")
            )
            if (
                self.is_plan_turn
                or self.is_proceed_turn
                or self.has_active_plan
                or self.has_oasis_attachment
                or has_local_path
                or has_coding_action
            ):
                self.coding_engaged = True
            return

        if self.utterance:
            scores = score_utterance_pedals(self.utterance)
            casual_score = scores.get("casual", 0.0)
            coding_score = scores.get("coding_intent", 0.0)
            candidates = (
                ("coding_intent", "deep", coding_score),
                ("urgency_or_correction", "deep", scores.get("urgency_or_correction", 0.0)),
                ("complex_topic", "deep", scores.get("complex_topic", 0.0)),
                ("accuracy_or_research", "fast", scores.get("accuracy_or_research", 0.0)),
            )
            best_reason, best_tier, best_score = max(candidates, key=lambda item: item[2])
            if best_score >= 0.48 and (best_score - casual_score) >= 0.08:
                self.throttle_tier = best_tier
                self.throttle_reason = best_reason
                if best_reason == "coding_intent" or (
                    self.prior_coding_turn and best_reason in ("urgency_or_correction", "complex_topic")
                ):
                    self.coding_engaged = True
                    self.throttle_tier = "deep"
                elif best_reason == "urgency_or_correction":
                    self.kickdown = True
                return

            # Borderline calibration via Metis (/v1/systemone) when Green/Auto /v1 is active
            if 0.28 <= best_score < 0.48 and self.routing_policy in ("auto", "eco_flash"):
                calibrated = self._calibrate_borderline_with_metis(best_reason, best_tier, best_score, casual_score)
                if calibrated:
                    return

            if best_score >= 0.42 and (best_score - casual_score) >= 0.08:
                self.throttle_tier = best_tier
                self.throttle_reason = best_reason
                if best_reason == "coding_intent" or (
                    self.prior_coding_turn and best_reason in ("urgency_or_correction", "complex_topic")
                ):
                    self.coding_engaged = True
                    self.throttle_tier = "deep"
                elif best_reason == "urgency_or_correction":
                    self.kickdown = True
                return
            if self.prior_coding_turn:
                is_casual_pivot = casual_score >= 0.48 and (casual_score - coding_score) >= 0.25
                if not is_casual_pivot:
                    self.throttle_tier = "deep"
                    self.throttle_reason = "coding_followup"
                    self.coding_engaged = True
                    return

        if self.has_active_research:
            self.throttle_tier = "fast"
            self.throttle_reason = "accuracy_or_research"

    def _calibrate_borderline_with_metis(
        self,
        best_reason: str,
        best_tier: str,
        best_score: float,
        casual_score: float,
    ) -> bool:
        """Query Metis `/v1/systemone` on ambiguous local pedal scores (`0.28 <= score < 0.48`)."""
        try:
            from sanctuary.core import v1_client

            if not v1_client.is_v1_enabled(require_coop_extensions=False):
                return False
            if not v1_client.supports_systemone():
                return False
            dec = v1_client.systemone_decide(
                state=(
                    f"prior_coding={self.prior_coding_turn} local_best={best_reason}:{best_score:.2f} "
                    f"casual={casual_score:.2f}\nuser_message: {self.utterance[:500]}"
                ),
                questions={
                    "engage_coding": {
                        "type": "noul",
                        "instructions": "Does this request require inspecting, editing, or testing repository source code?",
                        "criteria": {"true": "repository coding task", "false": "conversation or general question"},
                    },
                    "tier": {
                        "type": "choice",
                        "instructions": "Which reasoning tier fits this user message?",
                        "criteria": {
                            "local": "casual chat or simple reply",
                            "fast": "quick lookup or straightforward question",
                            "deep": "complex technical reasoning or architecture",
                        },
                    },
                },
                sensitive=False,
                timeout=2.5,
            )
            if not isinstance(dec, dict):
                return False
            coding_q = dec.get("engage_coding")
            p_coding = float(coding_q.get("true", 0.0)) if isinstance(coding_q, dict) else 0.0
            tier_q = dec.get("tier")
            chosen_tier = ""
            if isinstance(tier_q, dict):
                chosen_tier = max(("local", "fast", "deep"), key=lambda k: float(tier_q.get(k, 0.0)))
            if p_coding >= 0.65:
                self.coding_engaged = True
                self.throttle_tier = "deep"
                self.throttle_reason = "metis_coding_intent"
                return True
            if chosen_tier in ("fast", "deep"):
                self.throttle_tier = chosen_tier
                self.throttle_reason = f"metis_{chosen_tier}"
                return True
            if chosen_tier == "local":
                self.throttle_tier = None
                self.throttle_reason = "metis_local"
                return True
        except Exception:
            return False
        return False

    def shift(
        self,
        *,
        iteration: int = 1,
        estimated_tokens: int,
        local_budget: int,
        has_vision_attachment: bool,
        cloud_available: bool,
        vault_locked: bool = False,
    ) -> ShiftDecision:
        budget = max(1024, int(local_budget or 4096))
        engine_load = round(estimated_tokens / float(budget), 3)

        if self.active_story_mode:
            return ShiftDecision(
                gear="local",
                tool_band="assistant",
                phase="idle",
                reason="story_mode",
                engine_load=engine_load,
            )

        tool_band = "coding"

        force_local = (self.routing_policy == "local_only") or (not cloud_available and not vault_locked)

        coding_operation = bool(
            self.is_plan_turn
            or self.is_proceed_turn
            or self.has_active_plan
            or self.coding_engaged
            or has_explicit_coding_action(self.utterance)
        )
        if coding_operation:
            if force_local:
                gear = "local"
                reason = "local_only" if self.routing_policy == "local_only" else "cloud_unavailable_local"
            elif self.is_plan_turn:
                gear = "deep"
                reason = "plan_architect"
            elif (self.is_proceed_turn or self.has_active_plan) and not self.prior_tool_error:
                gear = "fast"
                reason = "plan_executor"
            elif self.routing_policy == "eco_flash":
                gear = "deep"
                reason = "eco_flash_diagnose"
            else:
                gear = "deep"
                reason = "kickdown" if self.prior_tool_error else "coding_architect"
            return ShiftDecision(
                gear=gear,
                tool_band="coding",
                phase="planning" if self.is_plan_turn else "coding",
                reason=reason,
                write_disengaged=self.is_plan_turn,
                engine_load=engine_load,
            )

        if force_local:
            return ShiftDecision(
                gear="local",
                tool_band=tool_band,
                phase="idle",
                reason="local_only_or_cloud_unavailable",
                engine_load=engine_load,
            )

        if has_vision_attachment and iteration == 1:
            return ShiftDecision(
                gear="vision",
                tool_band=tool_band,
                phase="idle",
                reason="vision_attachment",
                engine_load=engine_load,
            )

        if self.kickdown:
            return ShiftDecision(
                gear="deep",
                tool_band=tool_band,
                phase="cruising",
                reason="kickdown",
                directive=(
                    "# HIGH-PRECISION ESCALATION DIRECTIVE\n"
                    "The user is signaling urgency, frustration, or correcting an earlier mistake. "
                    "Drop any prior erroneous assumptions immediately—verify facts directly from retrieved tool outputs "
                    "and deliver a clear, accurate, concrete answer in character."
                ),
                engine_load=engine_load,
            )

        if engine_load >= 0.70 or self.throttle_tier == "deep":
            return ShiftDecision(
                gear="deep",
                tool_band=tool_band,
                phase="cruising",
                reason="high_load_or_complex" if engine_load >= 0.70 else (self.throttle_reason or "complex_topic"),
                directive=(
                    "# DEPTH & ACCURACY DIRECTIVE\n"
                    "This turn involves a complex topic or requires verified factual accuracy. "
                    "Ground your response in concrete evidence, technical specifics, and retrieved tool outputs."
                ),
                engine_load=engine_load,
            )

        if self.throttle_tier == "fast" or self.web_engaged or (tool_band == "assistant" and self.routing_policy != "local_only"):
            return ShiftDecision(
                gear="fast",
                tool_band=tool_band,
                phase="cruising",
                reason=self.throttle_reason or ("assistant_tools" if tool_band == "assistant" else "web_research"),
                engine_load=engine_load,
            )

        return ShiftDecision(
            gear="local",
            tool_band=tool_band,
            phase="idle",
            reason="casual_local",
            engine_load=engine_load,
        )
