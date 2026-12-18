"""Thread-safe bidirectional link graph and lexical/semantic search index for Archive."""

from __future__ import annotations

from collections import defaultdict, deque
import threading
from typing import Any, Iterable

from shell.archive.schema import filter_for_principal, parse_mentions


def _extract_outlinks(entry: dict[str, Any]) -> set[str]:
    targets: set[str] = set()
    for block in entry.get("blocks") or []:
        if not isinstance(block, dict):
            continue
        for m in block.get("mentions") or ():
            s = str(m).strip()
            if s:
                targets.add(s)
        for m in parse_mentions(str(block.get("text") or "")):
            targets.add(m)

    payload = entry.get("payload")
    if isinstance(payload, dict):
        for pin in payload.get("pins") or ():
            if isinstance(pin, dict) and pin.get("target_id"):
                targets.add(str(pin["target_id"]).strip())
        for node in payload.get("nodes") or ():
            if isinstance(node, dict):
                tid = node.get("target_id") or node.get("entry_id")
                if tid:
                    targets.add(str(tid).strip())

    targets.discard(str(entry.get("id") or ""))
    return targets


def _entry_search_text(entry: dict[str, Any]) -> str:
    parts = [
        str(entry.get("id") or ""),
        str(entry.get("title") or ""),
        str(entry.get("subtitle") or ""),
        " ".join(str(t) for t in (entry.get("tags") or ())),
        " ".join(str(k) for k in (entry.get("keyphrases") or ())),
    ]
    for block in entry.get("blocks") or ():
        if isinstance(block, dict) and block.get("text"):
            parts.append(str(block["text"]))
    payload = entry.get("payload")
    if isinstance(payload, dict):
        if payload.get("editor_id"):
            parts.append(str(payload["editor_id"]))
        if payload.get("source"):
            parts.append(str(payload["source"]))
    return "\n".join(p for p in parts if p)


def _cosine_sim(a: Any, b: Any) -> float:
    dot = sum(float(x) * float(y) for x, y in zip(a, b))
    na = sum(float(x) * float(x) for x in a) ** 0.5
    nb = sum(float(y) * float(y) for y in b) ** 0.5
    if na <= 0.0 or nb <= 0.0:
        return 0.0
    return dot / (na * nb)


class ArchiveGraph:
    """Thread-safe bidirectional link graph and search index."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self.entries: dict[str, dict[str, Any]] = {}
        self.outlinks: dict[str, set[str]] = defaultdict(set)
        self.backlinks: dict[str, set[str]] = defaultdict(set)

    def clear(self) -> None:
        with self._lock:
            self.entries.clear()
            self.outlinks.clear()
            self.backlinks.clear()

    def upsert_entry(self, entry: dict[str, Any]) -> None:
        entry_id = str(entry.get("id") or "").strip()
        if not entry_id:
            return
        new_targets = _extract_outlinks(entry)
        with self._lock:
            old_targets = self.outlinks.get(entry_id, set())
            for dst in old_targets - new_targets:
                bl = self.backlinks.get(dst)
                if bl is not None:
                    bl.discard(entry_id)
                    if not bl:
                        del self.backlinks[dst]
            for dst in new_targets:
                self.backlinks[dst].add(entry_id)
            if new_targets:
                self.outlinks[entry_id] = new_targets
            else:
                self.outlinks.pop(entry_id, None)
            self.entries[entry_id] = entry

    def remove_entry(self, entry_id: str) -> None:
        key = str(entry_id or "").strip()
        if not key:
            return
        with self._lock:
            self.entries.pop(key, None)
            old_targets = self.outlinks.pop(key, set())
            for dst in old_targets:
                bl = self.backlinks.get(dst)
                if bl is not None:
                    bl.discard(key)
                    if not bl:
                        del self.backlinks[dst]

    def rebuild(self, entries: Iterable[dict[str, Any]]) -> None:
        with self._lock:
            self.clear()
            for entry in entries:
                self.upsert_entry(entry)

    def get_outlinks(self, entry_id: str, principal: str | None = None) -> list[str]:
        with self._lock:
            targets = sorted(self.outlinks.get(entry_id, set()))
            if principal is None:
                return targets
            visible: list[str] = []
            for tid in targets:
                target = self.entries.get(tid)
                if target is None or filter_for_principal(target, principal) is not None:
                    visible.append(tid)
            return visible

    def get_backlinks(self, entry_id: str, principal: str | None = None) -> list[dict[str, Any]]:
        with self._lock:
            sources = sorted(self.backlinks.get(entry_id, set()))
            out: list[dict[str, Any]] = []
            for sid in sources:
                src = self.entries.get(sid)
                if src is None:
                    continue
                filtered = filter_for_principal(src, principal)
                if filtered is None:
                    continue
                # Ensure the link was not in a stripped block/pin/node
                if entry_id not in _extract_outlinks(filtered):
                    continue
                out.append({
                    "id": filtered["id"],
                    "title": filtered.get("title", filtered["id"]),
                    "kind": filtered.get("kind", "article"),
                    "domain": filtered.get("domain", "archive"),
                })
            return out

    def neighbors(
        self,
        target_id: str,
        hops: int = 1,
        principal: str | None = None,
    ) -> dict[str, Any]:
        max_hops = max(0, int(hops))
        with self._lock:
            visited: dict[str, dict[str, Any]] = {}
            edges_set: set[tuple[str, str]] = set()
            queue: deque[tuple[str, int]] = deque([(target_id, 0)])
            seen_ids: set[str] = {target_id}

            while queue:
                curr_id, depth = queue.popleft()
                raw = self.entries.get(curr_id)
                filtered = filter_for_principal(raw, principal) if raw is not None else None
                if raw is not None and filtered is None:
                    continue
                if filtered is not None:
                    visited[curr_id] = {
                        "id": filtered["id"],
                        "title": filtered.get("title", filtered["id"]),
                        "kind": filtered.get("kind", "article"),
                        "domain": filtered.get("domain", "archive"),
                        "summary": _entry_search_text(filtered)[:240],
                    }

                if depth >= max_hops:
                    continue

                out_ids = _extract_outlinks(filtered) if filtered is not None else self.outlinks.get(curr_id, set())
                for dst in out_ids:
                    dst_raw = self.entries.get(dst)
                    if dst_raw is not None and filter_for_principal(dst_raw, principal) is None:
                        continue
                    edges_set.add((curr_id, dst))
                    if dst not in seen_ids:
                        seen_ids.add(dst)
                        queue.append((dst, depth + 1))

                for src in self.backlinks.get(curr_id, set()):
                    src_raw = self.entries.get(src)
                    src_filtered = filter_for_principal(src_raw, principal) if src_raw is not None else None
                    if src_raw is not None and src_filtered is None:
                        continue
                    if src_filtered is not None and curr_id not in _extract_outlinks(src_filtered):
                        continue
                    edges_set.add((src, curr_id))
                    if src not in seen_ids:
                        seen_ids.add(src)
                        queue.append((src, depth + 1))

            return {
                "center": target_id,
                "nodes": list(visited.values()),
                "edges": [{"source": s, "target": d} for s, d in sorted(edges_set)],
            }

    def full_graph(self, principal: str | None = None) -> dict[str, Any]:
        with self._lock:
            nodes: list[dict[str, Any]] = []
            visible_ids: set[str] = set()
            filtered_map: dict[str, dict[str, Any]] = {}
            for eid, entry in self.entries.items():
                f = filter_for_principal(entry, principal)
                if f is None:
                    continue
                visible_ids.add(eid)
                filtered_map[eid] = f
                nodes.append({
                    "id": f["id"],
                    "title": f.get("title", f["id"]),
                    "kind": f.get("kind", "article"),
                    "domain": f.get("domain", "archive"),
                })

            edges: list[dict[str, str]] = []
            for eid, f in filtered_map.items():
                for dst in sorted(_extract_outlinks(f)):
                    dst_entry = self.entries.get(dst)
                    if dst_entry is None or dst in visible_ids:
                        edges.append({"source": eid, "target": dst})
            return {"nodes": nodes, "edges": edges}

    def search_targets(
        self,
        q: str = "",
        *,
        domain: str | None = None,
        kind: str | None = None,
        tag: str | None = None,
        principal: str | None = None,
        semantic: bool = False,
        limit: int = 25,
    ) -> list[dict[str, Any]]:
        query = (q or "").strip()
        q_low = query.lower()
        with self._lock:
            snapshot = list(self.entries.values())

        candidates: list[tuple[float, dict[str, Any], str]] = []
        for raw in snapshot:
            if domain and raw.get("domain") != domain:
                continue
            if kind and raw.get("kind") != kind:
                continue
            if tag and tag not in (raw.get("tags") or ()):
                continue
            filtered = filter_for_principal(raw, principal)
            if filtered is None:
                continue

            text = _entry_search_text(filtered)
            if not q_low:
                candidates.append((1.0, filtered, text))
                continue

            score = 0.0
            eid_low = filtered["id"].lower()
            title_low = str(filtered.get("title") or "").lower()
            if q_low == eid_low or q_low == title_low:
                score += 10.0
            elif title_low.startswith(q_low) or eid_low.startswith(q_low):
                score += 6.0
            elif q_low in title_low or q_low in eid_low:
                score += 4.0
            if q_low in " ".join(str(t).lower() for t in (filtered.get("tags") or ())):
                score += 3.0
            if q_low in " ".join(str(k).lower() for k in (filtered.get("keyphrases") or ())):
                score += 2.5
            if q_low in text.lower():
                score += 1.5

            if score > 0.0 or semantic:
                candidates.append((score, filtered, text))

        if semantic and query and candidates:
            try:
                from shell.modules import shell_kernel

                model = shell_kernel.call_capability("archive.embedding_model")
                if model is not None:
                    q_vec = model.encode([query])[0]
                    doc_vecs = model.encode([c[2][:1000] for c in candidates])
                    rescored: list[tuple[float, dict[str, Any], str]] = []
                    for (lex, item, txt), d_vec in zip(candidates, doc_vecs):
                        sim = max(0.0, _cosine_sim(q_vec, d_vec))
                        total = lex + sim * 5.0
                        if total > 0.2:
                            rescored.append((total, item, txt))
                    candidates = rescored
            except Exception:
                candidates = [c for c in candidates if c[0] > 0.0]

        candidates.sort(key=lambda item: (-item[0], -int(item[1].get("updated_at") or 0), item[1]["id"]))
        return [item[1] for item in candidates[: max(1, int(limit))]]


archive_graph = ArchiveGraph()

__all__ = ["ArchiveGraph", "archive_graph"]
