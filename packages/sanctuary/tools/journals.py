import os
import json
import uuid
import time
import re
from sanctuary.runners.program import get_active_program
from sanctuary.utils.session_data import read_session_data, write_session_data
from shell.vault.social_vault import VaultLockedError
from sanctuary.variables.settings import PROGRAMS_DIR

def _get_journals_path(program_id: str = None) -> str:
    if not program_id:
        program_id = get_active_program()
    return os.path.join(PROGRAMS_DIR, program_id, "journals.json")

def get_journal_entries(program_id: str = None) -> list:
    path = _get_journals_path(program_id)
    if not os.path.exists(path):
        return []
    try:
        return read_session_data(path)
    except VaultLockedError:
        raise
    except Exception as e:
        print(f"Error loading journals from {path}: {e}")
        return []

def save_journal_entries(entries: list, program_id: str = None):
    path = _get_journals_path(program_id)
    try:
        parent_dir = os.path.dirname(path)
        prog_name = os.path.basename(parent_dir)
        if not os.path.isdir(parent_dir) or (prog_name != "sebile" and not os.path.isfile(os.path.join(parent_dir, f"{prog_name}.json"))):
            return
        write_session_data(path, entries)
    except VaultLockedError:
        raise
    except Exception as e:
        print(f"Error saving journals to {path}: {e}")

def add_journal_entry(keyphrases_str: str, content: str, program_id: str = None) -> dict:
    entries = get_journal_entries(program_id)
    
    # Normalize keyphrases to lowercase list
    keyphrases = [k.strip().lower() for k in keyphrases_str.split(",") if k.strip()]
    
    entry = {
        "id": str(uuid.uuid4()),
        "keyphrases": keyphrases,
        "content": content.strip()[:300],  # Keep it small and focused (max 300 chars)
        "timestamp": time.time()
    }

    # Pre-embed content for fast vector similarity during retrieval
    try:
        from sanctuary.core.skills.vectorized_databank.databank import get_embedding_model
        vec = get_embedding_model().encode(entry["content"])
        entry["vector"] = vec.tolist()
    except Exception:
        pass

    entries.append(entry)
    save_journal_entries(entries, program_id)
    return entry

def delete_journal_entry(entry_id: str, program_id: str = None) -> bool:
    entries = get_journal_entries(program_id)
    initial_len = len(entries)
    entries = [e for e in entries if e.get("id") != entry_id]
    if len(entries) < initial_len:
        save_journal_entries(entries, program_id)
        return True
    return False

def _codex_article_entries(program_id: str) -> list:
    try:
        from shell.codex import vault_store
        from shell.codex.schema import filter_for_principal

        principal = f"program:{program_id}"
        out = []
        for raw in vault_store.list_entries():
            if raw.get("kind") != "article":
                continue
            kps = [str(k).strip().lower() for k in (raw.get("keyphrases") or ()) if str(k).strip()]
            if not kps:
                continue
            filtered = filter_for_principal(raw, principal)
            if filtered is None:
                continue
            text_parts = [
                str(b.get("text") or "").strip()
                for b in (filtered.get("blocks") or ())
                if isinstance(b, dict) and b.get("text")
            ]
            content = "\n".join(text_parts).strip() or str(filtered.get("subtitle") or filtered.get("title") or "").strip()
            if not content:
                continue
            out.append({
                "id": filtered["id"],
                "keyphrases": kps,
                "content": content[:300],
                "timestamp": float(filtered.get("updated_at") or 0) / 1000.0,
                "source": "codex",
            })
        return out
    except Exception:
        return []


def match_journals(user_message: str, program_id: str = None, query_vector=None) -> list:
    """Finds top 3 matching journal entries using keyword matching and semantic similarity."""
    if not user_message:
        return []

    pid = program_id or get_active_program()
    entries = get_journal_entries(pid)
    codex_entries = _codex_article_entries(pid)
    all_candidates = list(entries) + codex_entries
    if not all_candidates:
        return []
        
    msg_clean = user_message.lower()
    
    # Generic memory query check
    memory_keywords = {"journal", "journals", "memory", "memories", "remember", "remembering", "recollect", "recalled", "notes", "past", "history"}
    has_memory_keyword = any(re.search(r'\b' + re.escape(kw) + r'\b', msg_clean) for kw in memory_keywords)
    
    # Fast path: keyword matching
    matched = []
    
    for entry in all_candidates:
        kps = entry.get("keyphrases", [])
        content = entry.get("content", "")
        if not content:
            continue
            
        score = 0
        for kp in kps:
            # Word boundary check for short keyphrases, substring check for multi word phrases
            if len(kp) <= 3:
                pattern = r'\b' + re.escape(kp) + r'\b'
                if re.search(pattern, msg_clean):
                    score += 1
            else:
                if kp in msg_clean:
                    score += len(kp)
                    
        if score > 0:
            matched.append((score, entry))
            
    # Sort by score descending, then by timestamp descending
    matched.sort(key=lambda x: (x[0], x[1].get("timestamp", 0)), reverse=True)
    
    if matched:
        return [item[1] for item in matched[:3]]
    
    # Semantic fallback: vector similarity using pre-stored or batch-computed vectors
    try:
        import numpy as np
        from sanctuary.core.skills.vectorized_databank.databank import get_embedding_model

        if query_vector is None:
            query_vector = get_embedding_model().encode(user_message)
        query_norm = np.linalg.norm(query_vector)
        if query_norm > 0:
            # Batch-encode any entries missing a stored vector
            missing_indices = [i for i, e in enumerate(entries) if e.get("content") and not e.get("vector")]
            if missing_indices:
                model = get_embedding_model()
                missing_texts = [entries[i]["content"] for i in missing_indices]
                vecs = model.encode(missing_texts)
                needs_save = False
                for idx, vec in zip(missing_indices, vecs):
                    entries[idx]["vector"] = vec.tolist()
                    needs_save = True
                if needs_save:
                    save_journal_entries(entries, program_id)

            semantic_matched = []
            for entry in entries:
                stored_vec = entry.get("vector")
                if not stored_vec or not entry.get("content"):
                    continue
                content_vec = np.array(stored_vec)
                content_norm = np.linalg.norm(content_vec)
                if content_norm == 0:
                    continue
                similarity = float(np.dot(query_vector, content_vec) / (query_norm * content_norm))
                if similarity >= 0.28:
                    semantic_matched.append((similarity, entry))
            
            semantic_matched.sort(key=lambda x: x[0], reverse=True)
            if semantic_matched:
                return [item[1] for item in semantic_matched[:3]]
    except Exception as e:
        print(f"[Journals] Semantic matching notice: {e}")
        
    # If user inquired about memories/journals, return most recent entries
    if has_memory_keyword:
        sorted_recent = sorted(entries, key=lambda x: x.get("timestamp", 0), reverse=True)
        return sorted_recent[:3]

    return []

