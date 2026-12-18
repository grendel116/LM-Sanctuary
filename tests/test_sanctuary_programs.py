"""Unit tests for Part 4: Sebile types, Program overlay/card compiler, Archive stores, and skill resolution."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
PACKAGES_DIR = REPO_ROOT / "packages"
SANCTUARY_DIR = PACKAGES_DIR / "sanctuary"
for p in (str(PACKAGES_DIR), str(SANCTUARY_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

from sanctuary.core import program_config, quest_manager  # noqa: E402
from sanctuary.skills.vectorized_databank.databank import DataBankManager  # noqa: E402
from sanctuary.tools import journals, lorebook  # noqa: E402
from sanctuary.utils.session_data import (  # noqa: E402
    has_session_data,
    read_session_data,
    write_session_data,
)
from sanctuary.variables import settings as vs  # noqa: E402
from sebile import (  # noqa: E402
    ProgramPayload,
    RunResult,
    load_agents_md,
    resolve_program_context,
    resolve_program_skills,
    skill_retriever,
)
from shell import paths as shell_paths  # noqa: E402
from shell.archive import archive_graph, vault_store  # noqa: E402
from shell.archive.adapters import SanctuaryAdapter  # noqa: E402
from shell.vault import social_vault  # noqa: E402
from shell.vault.keepassxc_client import KeePassXCLockedError  # noqa: E402


@pytest.fixture(autouse=True)
def _isolated_sanctuary_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    vault_dir = tmp_path / "vault"
    vault_dir.mkdir(parents=True, exist_ok=True)
    progs_dir = tmp_path / "programs"
    progs_dir.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(social_vault, "DATA_DIR", vault_dir)
    social_vault.clear_cached_vault_key()
    archive_graph.clear()

    monkeypatch.setattr(vs, "PROGRAMS_DIR", str(progs_dir))
    monkeypatch.setattr(shell_paths, "SANCTUARY_PROGRAMS_DIR", progs_dir)
    monkeypatch.setattr(program_config, "PROGRAMS_DIR", str(progs_dir))
    monkeypatch.setattr(program_config, "SANCTUARY_PROGRAMS_DIR", progs_dir)
    monkeypatch.setattr(journals, "PROGRAMS_DIR", str(progs_dir))
    monkeypatch.setattr(quest_manager, "PROGRAMS_DIR", str(progs_dir))
    skill_retriever._skill_cache = None
    skill_retriever._AGENTS_MD_CACHE.clear()

    yield {
        "tmp_path": tmp_path,
        "vault_dir": vault_dir,
        "programs_dir": progs_dir,
    }

    social_vault.clear_cached_vault_key()
    archive_graph.clear()
    skill_retriever._skill_cache = None
    skill_retriever._AGENTS_MD_CACHE.clear()


def test_program_payload_and_run_result_contracts() -> None:
    payload = ProgramPayload(
        id="oasis-modeler",
        name="Oasis Modeler",
        description="3D modeling specialist",
        persona_prompt="Build clean meshes.",
        model_tier="deep",
        allowed_tools=["read_file", "write_file", "read_file"],
        skills=["oasis-modeling", "oasis-engine"],
        max_iterations=20,
        token_budget=32768,
        requires_worktree=True,
    )
    assert payload.allowed_tools == ["read_file", "write_file"]
    roundtrip = ProgramPayload.from_json(payload.to_json())
    assert roundtrip == payload

    result = RunResult(
        status="completed",
        summary="Updated teapot mesh.",
        diff="--- a/x\n+++ b/x\n",
        tool_calls=[{"name": "write_file", "ok": True}],
        iterations=3,
        tokens_used=1400,
        program_id="oasis-modeler",
    )
    assert result.ok is True
    assert RunResult.from_json(result.to_json()) == result

    with pytest.raises(ValueError, match="invalid path characters"):
        ProgramPayload(id="../escape")
    with pytest.raises(TypeError, match="int"):
        ProgramPayload(id="ok", max_iterations=True)
    with pytest.raises(ValueError, match="status"):
        RunResult(status="unknown")


def test_program_overlay_precedence_and_character_card_compiler(tmp_path: Path) -> None:
    # Real repo built-in worker specs under .agents/agents/*.md
    built_ins = program_config.load_programs(
        user_dir=tmp_path / "empty_user_programs",
        include_archive=False,
    )
    assert "oasis-modeler" in built_ins
    assert "oasis-specialist" in built_ins
    assert "oasis-modeling" in built_ins["oasis-modeler"].skills
    assert "oasis_engine" in built_ins["oasis-modeler"].allowed_tools

    # Character card V3 compilation with extensions.sanctuary overrides
    card = {
        "spec": "chara_card_v3",
        "data": {
            "name": "Lyra Archivist",
            "description": "Keeper of deep lore.",
            "personality": "Analytical, warm",
            "system_prompt": "Verify every citation before answering.",
            "extensions": {
                "sanctuary": {
                    "program_id": "lyra",
                    "model_tier": "deep",
                    "tools": ["read_file", "search_code"],
                    "skills": ["log_journaling", "quest_system"],
                    "max_iterations": 12,
                    "token_budget": 16000,
                    "requires_worktree": True,
                }
            },
        },
    }
    compiled = program_config.from_character_card(card)
    assert compiled.id == "lyra"
    assert compiled.name == "Lyra Archivist"
    assert compiled.model_tier == "deep"
    assert compiled.allowed_tools == ["read_file", "search_code"]
    assert compiled.skills == ["log_journaling", "quest_system"]
    assert compiled.max_iterations == 12
    assert compiled.token_budget == 16000
    assert compiled.requires_worktree is True
    assert "Verify every citation before answering." in compiled.persona_prompt

    # 3-layer overlay: BUILTIN < SANCTUARY_PROGRAMS_DIR < Archive (kind="program")
    bdir = tmp_path / "builtin"
    udir = tmp_path / "user"
    bdir.mkdir()
    udir.mkdir()
    (bdir / "worker.md").write_text(
        "---\nname: Builtin Worker\nmodel: fast\ntools: [read_file]\nskills: [skill-a]\n---\nBase prompt.",
        encoding="utf-8",
    )
    (udir / "worker").mkdir()
    (udir / "worker" / "worker.json").write_text(
        json.dumps({
            "spec": "chara_card_v3",
            "data": {
                "name": "User Worker",
                "description": "User override desc",
                "extensions": {"sanctuary": {"tools": ["read_file", "apply_patch"]}},
            },
        }),
        encoding="utf-8",
    )
    vault_store.put_entry({
        "id": "archive:program:worker",
        "kind": "program",
        "domain": "sanctuary",
        "title": "Archive Worker",
        "payload": {
            "program_id": "worker",
            "skills": ["skill-b"],
            "requires_worktree": True,
        },
    })

    merged = program_config.load_program("worker", builtin_dir=bdir, user_dir=udir, include_archive=True)
    assert merged.name == "Archive Worker"
    assert merged.description == "User override desc"
    assert merged.model_tier == "fast"
    assert merged.allowed_tools == ["read_file", "apply_patch"]
    assert merged.skills == ["skill-b"]
    assert merged.requires_worktree is True


def test_sanctuary_stores_persist_encrypted_in_universal_archive(
    _isolated_sanctuary_state: dict[str, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    progs_dir = _isolated_sanctuary_state["programs_dir"]
    vault_dir = _isolated_sanctuary_state["vault_dir"]
    prog_dir = progs_dir / "aria"
    prog_dir.mkdir(parents=True)
    (prog_dir / "aria.json").write_text(json.dumps({"name": "Aria"}), encoding="utf-8")

    # 1. Quests, journals, lorebooks, sessions, and databank all write to vault_store (zero standalone JSON files)
    quest_manager.save_quests(
        [{"id": "q_moon", "title": "Chart the eclipse", "objectives": ["Align astrolabe"], "due": "2026-12-15T09:00+00:00", "location": "Tower"}],
        program="aria",
    )
    journals.save_journal_entries(
        [{"id": "j_moon", "keyphrases": ["eclipse"], "content": "Secret lunar observation", "timestamp": 123.0}],
        program_id="aria",
    )
    lorebook.import_lorebook(
        "aria",
        {"name": "Lunar Lore", "entries": [{"comment": "Astrolabe", "keys": ["astrolabe"], "content": "Brass celestial dial"}]},
        "lunar.json",
        str(progs_dir),
    )
    session_path = prog_dir / "sessions" / "default.json"
    write_session_data(session_path, {"messages": [{"id": "m1", "role": "user", "text": "Confidential greeting"}]})

    db = DataBankManager(db_dir=str(prog_dir))
    db._save_data(
        str(prog_dir / "databank.json"),
        {
            "documents": [{"id": "doc_lunar", "name": "LunarNotes.md", "source_type": "file", "timestamp": 200.0}],
            "chunks": [{"doc_id": "doc_lunar", "chunk_index": 0, "text": "Hidden databank passage", "vector": [1.0, 0.0]}],
        },
    )

    assert not (prog_dir / "quest_log.json").exists()
    assert not (prog_dir / "journals.json").exists()
    assert not (prog_dir / "databank.json").exists()
    assert not (prog_dir / "lorebooks" / "lunar.json").exists()
    assert not session_path.exists()
    assert has_session_data(session_path)

    raw_db = (vault_dir / "archive.sqlite3").read_bytes()
    for secret_bytes in (b"Chart the eclipse", b"Secret lunar observation", b"Brass celestial dial", b"Confidential greeting", b"Hidden databank passage"):
        assert secret_bytes not in raw_db

    assert quest_manager.load_quests("aria")[0]["title"] == "Chart the eclipse"
    assert journals.get_journal_entries("aria")[0]["content"] == "Secret lunar observation"
    assert lorebook.get_lorebook("aria", "lunar.json", str(progs_dir))["name"] == "Lunar Lore"
    assert read_session_data(session_path)["messages"][0]["text"] == "Confidential greeting"
    assert db._load_data(str(prog_dir / "databank.json"))["documents"][0]["id"] == "doc_lunar"

    # SanctuaryAdapter projects program_card + lore_entry from Archive lorebook without duplicating stored kinds
    projected_ids = [e["id"] for e in SanctuaryAdapter().list_entries()]
    assert "archive:program_card:aria" in projected_ids
    assert "archive:lore_entry:aria:lunar_0" in projected_ids
    assert "archive:journal:j_moon" not in projected_ids
    assert "archive:quest:aria:q_moon" not in projected_ids
    assert "archive:databank_doc:aria:doc_lunar" not in projected_ids

    # Legacy file one-way migration
    legacy_dir = progs_dir / "legacy"
    (legacy_dir / "lorebooks").mkdir(parents=True)
    (legacy_dir / "quest_log.json").write_text(json.dumps([{"id": "q_old", "title": "Migrated Quest"}]), encoding="utf-8")
    (legacy_dir / "journals.json").write_text(json.dumps([{"id": "j_old", "keyphrases": ["old"], "content": "Migrated Note", "timestamp": 50.0}]), encoding="utf-8")
    (legacy_dir / "lorebooks" / "old.json").write_text(json.dumps({"name": "Old Book", "entries": []}), encoding="utf-8")
    assert quest_manager.load_quests("legacy")[0]["title"] == "Migrated Quest"
    assert journals.get_journal_entries("legacy")[0]["content"] == "Migrated Note"
    assert lorebook.get_lorebook("legacy", "old.json", str(progs_dir))["name"] == "Old Book"
    assert not (legacy_dir / "quest_log.json").exists()
    assert not (legacy_dir / "journals.json").exists()
    assert not (legacy_dir / "lorebooks" / "old.json").exists()

    # Fail-closed when KeePassXC vault is locked
    (vault_dir / "social_vault.key").write_bytes(b"KXC1:deadbeef")
    social_vault.clear_cached_vault_key()

    class _LockedBridge:
        def get_database_hash(self, **_kwargs):
            raise KeePassXCLockedError("locked")

    monkeypatch.setattr("shell.vault.keepassxc_client.get_keepassxc_bridge", lambda: _LockedBridge())
    with pytest.raises(social_vault.VaultLockedError):
        quest_manager.load_quests("aria")
    with pytest.raises(social_vault.VaultLockedError):
        journals.get_journal_entries("aria")
    with pytest.raises(social_vault.VaultLockedError):
        read_session_data(session_path)


def test_skill_retriever_resolves_program_payload_skills_and_agents_md(tmp_path: Path) -> None:
    # 1. Resolve real ProgramPayload (.agents/agents/oasis-modeler.md -> .agents/skills/*/SKILL.md + root AGENTS.md)
    oasis_modeler = program_config.load_program(
        "oasis-modeler",
        user_dir=tmp_path / "empty_user",
        include_archive=False,
    )
    records = resolve_program_skills(oasis_modeler)
    assert [r["name"] for r in records] == ["oasis-modeling", "oasis-engine"]
    assert all("instruction_body" in r and r["instruction_body"] for r in records)

    agents_text = load_agents_md()
    assert "Material conditions first" in agents_text
    assert "<!-- Tip:" not in agents_text
    assert "argument-hint:" not in agents_text

    compiled_ctx = resolve_program_context(oasis_modeler)
    assert compiled_ctx.startswith("# WORKSPACE AGENTS.MD\n\n")
    assert "Material conditions first" in compiled_ctx
    assert oasis_modeler.persona_prompt in compiled_ctx
    assert "## Skill Instruction: oasis-modeling" in compiled_ctx
    assert "## Skill Instruction: oasis-engine" in compiled_ctx
    assert compiled_ctx.index("# WORKSPACE AGENTS.MD") < compiled_ctx.index("## Skill Instruction: oasis-modeling")

    # 2. Isolated skills_dir + root AGENTS.md resolution, frontmatter-name fallback, deduplication, and error guards
    ws_root = tmp_path / "ws"
    skills_root = ws_root / ".agents" / "skills"
    (skills_root / "alpha-skill").mkdir(parents=True)
    (skills_root / "alpha-skill" / "SKILL.md").write_text(
        "---\nname: alpha-skill\ndescription: Alpha instructions\n---\nFollow alpha rules.",
        encoding="utf-8",
    )
    (skills_root / "custom_folder").mkdir(parents=True)
    (skills_root / "custom_folder" / "SKILL.md").write_text(
        "---\nname: beta-alias\nsummary: Use beta tool\n---\nFollow beta alias rules.",
        encoding="utf-8",
    )
    (ws_root / "AGENTS.md").write_text(
        "---\nname: Test\n---\n<!-- Tip: strip me -->\nWorkspace root contract.",
        encoding="utf-8",
    )

    custom_payload = ProgramPayload(
        id="tester",
        persona_prompt="Custom worker persona.",
        skills=["alpha-skill", "beta-alias", "alpha-skill"],
    )
    custom_recs = resolve_program_skills(custom_payload, skills_dir=skills_root)
    assert [r["name"] for r in custom_recs] == ["alpha-skill", "beta-alias"]
    assert custom_recs[0]["retrieval"] == "manual"
    assert custom_recs[1]["instruction_body"] == "Follow beta alias rules."

    ctx_no_persona = resolve_program_context(
        custom_payload,
        skills_dir=skills_root,
        root_dir=ws_root,
        include_persona=False,
    )
    assert "Workspace root contract." in ctx_no_persona
    assert "strip me" not in ctx_no_persona
    assert "Custom worker persona." not in ctx_no_persona
    assert "Follow alpha rules." in ctx_no_persona
    assert "Follow beta alias rules." in ctx_no_persona

    with pytest.raises(FileNotFoundError, match="missing-skill"):
        resolve_program_skills(
            ProgramPayload(id="bad", skills=["missing-skill"]),
            skills_dir=skills_root,
            strict=True,
        )
    assert (
        resolve_program_skills(
            ProgramPayload(id="lenient", skills=["alpha-skill", "missing-skill"]),
            skills_dir=skills_root,
            strict=False,
        )[0]["name"]
        == "alpha-skill"
    )
    with pytest.raises(ValueError, match="Invalid skill name"):
        resolve_program_skills(["../secrets"], skills_dir=skills_root, strict=False)
