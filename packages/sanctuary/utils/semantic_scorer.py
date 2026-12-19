"""Optional local CPU sentence-transformer semantic scorer for social feed concept anchors."""

from __future__ import annotations

import hashlib
import os
import threading
from collections import OrderedDict
from typing import Any, Callable

os.environ.setdefault("KMP_DUPLICATE_LIB_OK", "TRUE")
os.environ.setdefault("OPENBLAS_NUM_THREADS", "8")
os.environ.setdefault("OMP_NUM_THREADS", "4")
os.environ.setdefault("MKL_NUM_THREADS", "4")
os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")

FEED_EMBEDDING_MODEL_ID = "BAAI/bge-small-en-v1.5"
SHARED_EMBEDDING_MODEL_ID = "all-MiniLM-L6-v2"

_CACHE_LOCK = threading.RLock()
_LOCK = _CACHE_LOCK
_ENCODE_LOCK = threading.Lock()
_MODEL: Any = None
_ADAPTER: Any = None
_MODEL_UNAVAILABLE = False
_FEED_MODEL: Any = None
_FEED_ADAPTER: Any = None
_FEED_MODEL_ID: str = ""
_FEED_MODEL_UNAVAILABLE = False
_VEC_CACHE: OrderedDict[str, Any] = OrderedDict()
_MAX_CACHE_ENTRIES = 1024
_ARCHIVE_VECTOR_DECAY = 0.97

_MODEL_SCORE_PROFILES: dict[str, dict[str, float]] = {
    FEED_EMBEDDING_MODEL_ID: {
        "concept_floor": 0.56,
        "concept_span": 0.30,
        "pos_floor": 0.58,
        "pos_span": 0.28,
        "neg_floor": 0.56,
        "neg_span": 0.26,
    },
    SHARED_EMBEDDING_MODEL_ID: {
        "concept_floor": 0.16,
        "concept_span": 0.45,
        "pos_floor": 0.18,
        "pos_span": 0.42,
        "neg_floor": 0.20,
        "neg_span": 0.38,
    },
}

POLE_EXEMPLARS: dict[str, tuple[str, ...]] = {
    "everydayChatter": (
        "I baked fresh bread this afternoon and went for a quiet walk around the neighborhood.",
        "Funny little thing happened with my cat at home while I was making coffee today.",
        "Silly joke and casual banter with friends on a lazy afternoon.",
        "Tinkering on a small weekend hobby project in the garage and enjoying the rain.",
    ),
    "scienceTheory": (
        "Here is a detailed scientific and engineering breakdown of how we measured and calibrated the system.",
        "Historical and materialist analysis of worker cooperatives, mode of production, and mutual aid.",
        "Research paper notes comparing experimental methodology, physics, mathematics, and software architecture.",
    ),
    "newsPolitics": (
        "Breaking news: Senate Democrats and Republicans clash over midterm polling and White House strategy.",
        "Cable news pundits debate presidential election horse-race numbers, parliament votes, and foreign policy spin.",
        "Partisan campaign talking points, government press briefing, and geopolitical media coverage.",
    ),
    "commercial": (
        "Limited time flash sale! Use promo code SAVE20 at checkout to buy our new merch drop now.",
        "Sponsored product launch: upgrade to a paid newsletter subscription or click our affiliate storefront link.",
        "Pre-order our SaaS plan today, discount giveaway, crypto token drop, and brand partnership.",
    ),
    "matureContent": (
        "Explicit 18+ NSFW adult sexual content, sensual erotica, nudity, and pornography.",
        "Adult boudoir photography, fetish kink media, and mature explicit art.",
    ),
}

_OUTRAGE_COUNTER_EXEMPLARS: tuple[str, ...] = (
    "Unpopular opinion: everyone who disagrees with me is a delusional idiot ruining society!",
    "Why is nobody talking about this outrageous hot take, ratio these clowns!",
)


class _ThreadSafeEmbeddingAdapter:
    """Serializes all SentenceTransformer.encode() calls across HTTP worker threads."""

    def __init__(self, model: Any) -> None:
        self._model = model

    def encode(self, sentences: Any, **kwargs: Any) -> Any:
        kwargs.setdefault("show_progress_bar", False)
        with _ENCODE_LOCK:
            try:
                import torch
                with torch.inference_mode():
                    return self._model.encode(sentences, **kwargs)
            except ImportError:
                return self._model.encode(sentences, **kwargs)


def reset_semantic_scorer_cache() -> None:
    with _CACHE_LOCK:
        _VEC_CACHE.clear()


def _load_sentence_transformer(model_name: str, *, local_files_only: bool) -> Any:
    os.environ.setdefault("KMP_DUPLICATE_LIB_OK", "TRUE")
    os.environ.setdefault("OPENBLAS_NUM_THREADS", "8")
    os.environ.setdefault("OMP_NUM_THREADS", "4")
    os.environ.setdefault("MKL_NUM_THREADS", "4")
    os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")
    try:
        import torch
        torch.set_num_threads(min(4, os.cpu_count() or 4))
    except Exception:
        pass
    from sentence_transformers import SentenceTransformer

    try:
        return SentenceTransformer(model_name, device="cpu", local_files_only=True)
    except Exception:
        if local_files_only:
            raise
        return SentenceTransformer(model_name, device="cpu")


def get_shared_embedding_model(*, local_files_only: bool = True) -> _ThreadSafeEmbeddingAdapter | None:
    """Return the single process-wide thread-safe SentenceTransformer adapter (databank & skills)."""
    global _MODEL, _ADAPTER, _MODEL_UNAVAILABLE
    if _ADAPTER is not None:
        return _ADAPTER
    if _MODEL_UNAVAILABLE and local_files_only:
        return None
    with _ENCODE_LOCK:
        if _ADAPTER is not None:
            return _ADAPTER
        if _MODEL_UNAVAILABLE and local_files_only:
            return None
        try:
            _MODEL = _load_sentence_transformer(SHARED_EMBEDDING_MODEL_ID, local_files_only=local_files_only)
            _MODEL_UNAVAILABLE = False
            _ADAPTER = _ThreadSafeEmbeddingAdapter(_MODEL)
            return _ADAPTER
        except Exception:
            if local_files_only:
                _MODEL_UNAVAILABLE = True
            return None


def get_feed_embedding_model(*, local_files_only: bool = True) -> tuple[_ThreadSafeEmbeddingAdapter | None, str]:
    """Return the feed semantic ranking adapter (prefers BAAI/bge-small-en-v1.5, falls back to MiniLM)."""
    global _FEED_MODEL, _FEED_ADAPTER, _FEED_MODEL_ID, _FEED_MODEL_UNAVAILABLE
    if _FEED_ADAPTER is not None:
        return _FEED_ADAPTER, _FEED_MODEL_ID
    if _FEED_MODEL_UNAVAILABLE and local_files_only:
        shared = get_shared_embedding_model(local_files_only=True)
        return (shared, SHARED_EMBEDDING_MODEL_ID) if shared is not None else (None, "")
    with _ENCODE_LOCK:
        if _FEED_ADAPTER is not None:
            return _FEED_ADAPTER, _FEED_MODEL_ID
        if not (_FEED_MODEL_UNAVAILABLE and local_files_only):
            try:
                _FEED_MODEL = _load_sentence_transformer(FEED_EMBEDDING_MODEL_ID, local_files_only=local_files_only)
                _FEED_MODEL_UNAVAILABLE = False
                _FEED_MODEL_ID = FEED_EMBEDDING_MODEL_ID
                _FEED_ADAPTER = _ThreadSafeEmbeddingAdapter(_FEED_MODEL)
                return _FEED_ADAPTER, _FEED_MODEL_ID
            except Exception:
                if local_files_only:
                    _FEED_MODEL_UNAVAILABLE = True
    shared = get_shared_embedding_model(local_files_only=local_files_only)
    return (shared, SHARED_EMBEDDING_MODEL_ID) if shared is not None else (None, "")


def _get_local_embedding_model():
    return get_shared_embedding_model(local_files_only=True)


def encode_texts_threadsafe(texts: list[str], *, normalize_embeddings: bool = True):
    adapter = get_shared_embedding_model(local_files_only=True)
    if adapter is None:
        return None
    return adapter.encode(texts, normalize_embeddings=normalize_embeddings, show_progress_bar=False)


def _encode_feed_texts_threadsafe(texts: list[str], *, normalize_embeddings: bool = True) -> tuple[Any, str]:
    adapter, model_id = get_feed_embedding_model(local_files_only=True)
    if adapter is None:
        return None, ""
    return adapter.encode(texts, normalize_embeddings=normalize_embeddings, show_progress_bar=False), model_id


def _encode_texts(
    texts: list[str],
    encode_fn: Callable[[list[str]], Any] | None = None,
    *,
    cache_namespace: str = "",
) -> tuple[list[Any] | None, str]:
    if not texts:
        return [], cache_namespace or _FEED_MODEL_ID or SHARED_EMBEDDING_MODEL_ID
    import numpy as np

    if encode_fn is not None:
        model_id = cache_namespace or "custom"
    else:
        _, active_id = get_feed_embedding_model(local_files_only=True)
        if not active_id:
            return None, ""
        model_id = cache_namespace or active_id

    missing_indices: list[int] = []
    missing_texts: list[str] = []
    results: list[Any] = [None] * len(texts)

    with _LOCK:
        for i, raw_txt in enumerate(texts):
            txt = str(raw_txt or "").encode("utf-8", errors="replace").decode("utf-8")
            key = f"{model_id}:{hashlib.sha1(txt.encode('utf-8')).hexdigest()}"
            cached = _VEC_CACHE.get(key)
            if cached is not None:
                _VEC_CACHE.move_to_end(key)
                results[i] = cached
            else:
                missing_indices.append(i)
                missing_texts.append(txt)

    if missing_texts:
        if encode_fn is not None:
            vecs = encode_fn(missing_texts)
        else:
            vecs, resolved_id = _encode_feed_texts_threadsafe(missing_texts, normalize_embeddings=True)
            if vecs is None:
                return None, ""
            if resolved_id:
                model_id = resolved_id

        with _CACHE_LOCK:
            for idx, txt, raw_vec in zip(missing_indices, missing_texts, vecs):
                arr = np.asarray(raw_vec, dtype=np.float32)
                norm = float(np.linalg.norm(arr))
                if norm > 0.0:
                    arr = arr / norm
                key = f"{model_id}:{hashlib.sha1(txt.encode('utf-8')).hexdigest()}"
                _VEC_CACHE[key] = arr
                if len(_VEC_CACHE) > _MAX_CACHE_ENTRIES:
                    _VEC_CACHE.popitem(last=False)
                results[idx] = arr

    return results, model_id


def _normalize_examples(raw: list[Any] | None, limit: int) -> list[tuple[str, float]]:
    out: list[tuple[str, float]] = []
    for entry in raw or []:
        if isinstance(entry, dict):
            txt = " ".join(str(entry.get("text") or "").split())[:420]
            try:
                w = float(entry.get("weight", 1.0))
            except (TypeError, ValueError):
                w = 1.0
        else:
            txt = " ".join(str(entry or "").split())[:420]
            w = 1.0
        if not txt:
            continue
        out.append((txt, max(0.1, min(5.0, w))))
        if len(out) >= limit:
            break
    return out


def _weighted_centroid(vecs: list[Any], weights: list[float], np_mod: Any) -> Any:
    if not vecs:
        return None
    mat = np_mod.stack(vecs)
    w_arr = np_mod.asarray(weights, dtype=np_mod.float32)
    centroid = np_mod.sum(mat * w_arr[:, None], axis=0)
    norm = float(np_mod.linalg.norm(centroid))
    return (centroid / norm) if norm > 0.0 else None


def _parse_archived_vec(raw_vec: Any, expected_dim: int, np_mod: Any) -> Any:
    if not isinstance(raw_vec, list) or len(raw_vec) != expected_dim:
        return None
    try:
        arr = np_mod.asarray(raw_vec, dtype=np_mod.float32)
    except (TypeError, ValueError):
        return None
    if arr.shape != (expected_dim,) or not bool(np_mod.all(np_mod.isfinite(arr))):
        return None
    return arr


def _fold_weighted_vectors(
    base_vec: Any,
    base_weight_sum: float,
    new_vecs: list[Any],
    new_weights: list[float],
    np_mod: Any,
    *,
    decay: float = _ARCHIVE_VECTOR_DECAY,
) -> tuple[Any, float]:
    acc = base_vec.copy() if base_vec is not None else None
    w_sum = max(0.0, float(base_weight_sum or 0.0))
    for vec, w in zip(new_vecs, new_weights):
        if acc is None:
            acc = vec * np_mod.float32(w)
            w_sum = float(w)
        else:
            acc = acc * np_mod.float32(decay) + vec * np_mod.float32(w)
            w_sum = w_sum * decay + float(w)
    return acc, w_sum


def score_items_for_concepts(
    items: list[dict[str, Any]],
    boost_concepts: list[str] | None = None,
    dampen_concepts: list[str] | None = None,
    positive_examples: list[Any] | None = None,
    negative_examples: list[Any] | None = None,
    *,
    archived_taste: dict[str, Any] | None = None,
    evicted_positive: list[Any] | None = None,
    evicted_negative: list[Any] | None = None,
    include_axes: bool = False,
    encode_fn: Callable[[list[str]], Any] | None = None,
) -> dict[str, Any]:
    """
    Score post snippets against concept anchors, multi-axis slider prototypes, and personal taste
    exemplars + persistent evicted taste centroids using cached CPU embeddings (BAAI/bge-small-en-v1.5).
    """
    boost = [" ".join(str(c).split())[:80] for c in (boost_concepts or []) if str(c or "").strip()]
    dampen = [" ".join(str(c).split())[:80] for c in (dampen_concepts or []) if str(c or "").strip()]
    pos_ex = _normalize_examples(positive_examples, 40)
    neg_ex = _normalize_examples(negative_examples, 25)
    evict_pos = _normalize_examples(evicted_positive, 40)
    evict_neg = _normalize_examples(evicted_negative, 40)
    arch_in = archived_taste if isinstance(archived_taste, dict) else None
    has_archived_vecs = bool(
        arch_in
        and (
            (isinstance(arch_in.get("posVector"), list) and len(arch_in.get("posVector")) > 0)
            or (isinstance(arch_in.get("negVector"), list) and len(arch_in.get("negVector")) > 0)
        )
    )
    valid_items = [
        (str(it.get("id") or ""), " ".join(str(it.get("text") or "").split())[:600])
        for it in (items or [])
        if isinstance(it, dict) and it.get("id") and str(it.get("text") or "").strip()
    ]
    has_work = bool(
        include_axes or boost or dampen or pos_ex or neg_ex or evict_pos or evict_neg or has_archived_vecs
    )
    if (not valid_items and not evict_pos and not evict_neg) or not has_work:
        return {
            "available": bool(encode_fn or _FEED_MODEL or _MODEL),
            "modelId": _FEED_MODEL_ID or (SHARED_EMBEDDING_MODEL_ID if _MODEL else ""),
            "scores": {},
            "axisScores": {},
            "tasteScores": {},
        }

    pole_names = list(POLE_EXEMPLARS.keys()) if include_axes else []
    pole_texts: list[str] = []
    pole_counts: list[int] = []
    for p_name in pole_names:
        ex_list = POLE_EXEMPLARS[p_name]
        pole_counts.append(len(ex_list))
        pole_texts.extend(ex_list)
    counter_texts = list(_OUTRAGE_COUNTER_EXEMPLARS) if include_axes else []

    all_texts = [
        *boost,
        *dampen,
        *(txt for txt, _ in pos_ex),
        *(txt for txt, _ in neg_ex),
        *(txt for txt, _ in evict_pos),
        *(txt for txt, _ in evict_neg),
        *pole_texts,
        *counter_texts,
        *(txt for _, txt in valid_items),
    ]
    vectors, active_model_id = _encode_texts(all_texts, encode_fn=encode_fn)
    if vectors is None:
        return {"available": False, "modelId": "", "scores": {}, "axisScores": {}, "tasteScores": {}}

    import numpy as np

    b_count = len(boost)
    d_count = len(dampen)
    p_count = len(pos_ex)
    n_count = len(neg_ex)
    ep_count = len(evict_pos)
    en_count = len(evict_neg)

    offset = 0
    boost_vecs = np.stack(vectors[offset : offset + b_count]) if b_count else None
    offset += b_count
    dampen_vecs = np.stack(vectors[offset : offset + d_count]) if d_count else None
    offset += d_count
    pos_list = vectors[offset : offset + p_count]
    offset += p_count
    neg_list = vectors[offset : offset + n_count]
    offset += n_count
    evict_pos_vecs = vectors[offset : offset + ep_count]
    offset += ep_count
    evict_neg_vecs = vectors[offset : offset + en_count]
    offset += en_count

    pole_centroids: dict[str, Any] = {}
    for p_name, cnt in zip(pole_names, pole_counts):
        c_vec = _weighted_centroid(vectors[offset : offset + cnt], [1.0] * cnt, np)
        pole_centroids[p_name] = c_vec
        offset += cnt

    rage_centroid = None
    if include_axes and counter_texts:
        rage_centroid = _weighted_centroid(vectors[offset : offset + len(counter_texts)], [1.0] * len(counter_texts), np)
        offset += len(counter_texts)

    item_vecs = np.stack(vectors[offset:]) if valid_items else None
    embed_dim = int(vectors[0].shape[0]) if vectors else 0

    # Parse & fold persistent evicted taste vectors (guarded by modelId so space never mismatches)
    arch_model_id = str(arch_in.get("modelId") or "") if arch_in else ""
    arch_matches_model = bool(arch_in and (not arch_model_id or arch_model_id == active_model_id))
    arch_pos_vec = _parse_archived_vec(arch_in.get("posVector"), embed_dim, np) if (arch_matches_model and embed_dim) else None
    arch_pos_w = float(arch_in.get("posWeightSum") or 0.0) if (arch_pos_vec is not None and arch_in) else 0.0
    arch_neg_vec = _parse_archived_vec(arch_in.get("negVector"), embed_dim, np) if (arch_matches_model and embed_dim) else None
    arch_neg_w = float(arch_in.get("negWeightSum") or 0.0) if (arch_neg_vec is not None and arch_in) else 0.0

    folded_archive_out: dict[str, Any] | None = None
    if ep_count > 0 or en_count > 0:
        if ep_count > 0:
            arch_pos_vec, arch_pos_w = _fold_weighted_vectors(
                arch_pos_vec, arch_pos_w, evict_pos_vecs, [w for _, w in evict_pos], np
            )
        if en_count > 0:
            arch_neg_vec, arch_neg_w = _fold_weighted_vectors(
                arch_neg_vec, arch_neg_w, evict_neg_vecs, [w for _, w in evict_neg], np
            )
        folded_archive_out = {
            "modelId": active_model_id,
            "posVector": [round(float(x), 5) for x in arch_pos_vec.tolist()] if arch_pos_vec is not None else None,
            "posWeightSum": round(arch_pos_w, 4),
            "negVector": [round(float(x), 5) for x in arch_neg_vec.tolist()] if arch_neg_vec is not None else None,
            "negWeightSum": round(arch_neg_w, 4),
        }

    mean_center = None
    pole_dirs: dict[str, Any] = {}
    if include_axes and pole_centroids:
        mean_center = np.mean(np.stack(list(pole_centroids.values())), axis=0)

        def _norm_vec(v: Any) -> Any:
            n = float(np.linalg.norm(v))
            return (v / n) if n > 1e-8 else v

        u_sci = _norm_vec(pole_centroids["scienceTheory"] - mean_center)
        pole_dirs["scienceTheory"] = u_sci

        chatter_raw = pole_centroids["everydayChatter"] - mean_center
        if rage_centroid is not None:
            chatter_raw = chatter_raw - 0.40 * (rage_centroid - mean_center)
        pole_dirs["everydayChatter"] = _norm_vec(chatter_raw)

        news_raw = pole_centroids["newsPolitics"] - mean_center
        news_sci_proj = max(0.0, float(np.dot(news_raw, u_sci)))
        pole_dirs["newsPolitics"] = _norm_vec(news_raw - 0.40 * news_sci_proj * u_sci)

        pole_dirs["commercial"] = _norm_vec(pole_centroids["commercial"] - mean_center)
        pole_dirs["matureContent"] = _norm_vec(pole_centroids["matureContent"] - mean_center)

    pos_mat = np.stack(pos_list) if pos_list else None
    neg_mat = np.stack(neg_list) if neg_list else None

    def _combine_centroid(active_vecs: list[Any], active_weights: list[float], arch_vec: Any) -> Any:
        acc = arch_vec.copy() if arch_vec is not None else None
        if active_vecs:
            mat = np.stack(active_vecs)
            w_arr = np.asarray(active_weights, dtype=np.float32)
            active_sum = np.sum(mat * w_arr[:, None], axis=0)
            acc = active_sum if acc is None else (acc + active_sum)
        if acc is None:
            return None
        norm = float(np.linalg.norm(acc))
        return (acc / norm) if norm > 0.0 else None

    pos_centroid = _combine_centroid(pos_list, [w for _, w in pos_ex], arch_pos_vec)
    neg_centroid = _combine_centroid(neg_list, [w for _, w in neg_ex], arch_neg_vec)

    profile = _MODEL_SCORE_PROFILES.get(active_model_id, _MODEL_SCORE_PROFILES[SHARED_EMBEDDING_MODEL_ID])
    concept_floor = profile["concept_floor"]
    concept_span = profile["concept_span"]
    pos_floor = profile["pos_floor"]
    pos_span = profile["pos_span"]
    neg_floor = profile["neg_floor"]
    neg_span = profile["neg_span"]

    scores: dict[str, float] = {}
    axis_scores: dict[str, dict[str, float]] = {}
    taste_scores: dict[str, float] = {}
    want_concepts = boost_vecs is not None or dampen_vecs is not None
    want_taste = pos_mat is not None or neg_mat is not None or pos_centroid is not None or neg_centroid is not None

    for row_idx, (item_id, _) in enumerate(valid_items):
        vec = item_vecs[row_idx]
        if want_concepts:
            b_score = 0.0
            d_score = 0.0
            if boost_vecs is not None:
                sims = np.dot(boost_vecs, vec)
                raw_b = 0.65 * float(np.max(sims)) + 0.35 * float(np.mean(sims))
                b_score = max(0.0, min(1.0, (raw_b - concept_floor) / concept_span))
            if dampen_vecs is not None:
                sims = np.dot(dampen_vecs, vec)
                raw_d = 0.65 * float(np.max(sims)) + 0.35 * float(np.mean(sims))
                d_score = max(0.0, min(1.0, (raw_d - concept_floor) / concept_span))
            scores[item_id] = round(max(-1.0, min(1.0, b_score - d_score)), 4)

        if include_axes and mean_center is not None:
            v_centered = vec - mean_center
            axis_scores[item_id] = {
                p_name: round(max(-1.0, min(1.0, float(np.dot(u_dir, v_centered)) / 0.28)), 4)
                for p_name, u_dir in pole_dirs.items()
            }

        if want_taste:
            pos_part = 0.0
            neg_part = 0.0
            if pos_mat is not None:
                sims_pos = np.dot(pos_mat, vec)
                max_pos = float(np.max(sims_pos))
                k_pos = min(3, len(pos_list))
                top_pos = float(np.mean(np.sort(sims_pos)[-k_pos:]))
                cent_sim = float(np.dot(pos_centroid, vec)) if pos_centroid is not None else top_pos
                raw_pos = 0.15 * max_pos + 0.55 * top_pos + 0.30 * cent_sim
                pos_part = max(0.0, min(1.0, (raw_pos - pos_floor) / pos_span))
            elif pos_centroid is not None:
                cent_sim = float(np.dot(pos_centroid, vec))
                pos_part = max(0.0, min(1.0, (cent_sim - pos_floor) / pos_span))

            if neg_mat is not None:
                sims_neg = np.dot(neg_mat, vec)
                max_neg = float(np.max(sims_neg))
                k_neg = min(2, len(neg_list))
                top_neg = float(np.mean(np.sort(sims_neg)[-k_neg:]))
                cent_neg = float(np.dot(neg_centroid, vec)) if neg_centroid is not None else top_neg
                raw_neg = 0.45 * max_neg + 0.25 * top_neg + 0.30 * cent_neg
                neg_part = max(0.0, min(1.0, (raw_neg - neg_floor) / neg_span))
            elif neg_centroid is not None:
                cent_neg = float(np.dot(neg_centroid, vec))
                neg_part = max(0.0, min(1.0, (cent_neg - neg_floor) / neg_span))

            # Aggressive negative filtering: strong "Not Interested" matches dominate unless positive clearly wins
            net = pos_part - neg_part * 1.35
            if neg_part >= 0.32 and pos_part < neg_part + 0.25:
                net = min(net, -max(0.25, neg_part))
            taste_scores[item_id] = round(max(-1.0, min(1.0, net)), 4)

    result: dict[str, Any] = {
        "available": True,
        "modelId": active_model_id,
        "scores": scores,
        "axisScores": axis_scores,
        "tasteScores": taste_scores,
    }
    if folded_archive_out is not None:
        result["archivedTaste"] = folded_archive_out
    return result
