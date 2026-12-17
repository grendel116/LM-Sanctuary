import sys
import os
import json
import re
import asyncio
from typing import Optional

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sanctuary.variables.settings import BANNED_WORDS_FILE
from shell.paths import BANNED_TOKENS_CACHE_PATH

DEFAULT_BIAS_WEIGHT = -100.0

# Pattern for negative-positive contrast cliches and false binaries
# (e.g., "it's not X; it's Y", "X isn't A—it's B", "not just X, but Y", "X, not Y", "stop X-ing and start Y-ing")
_PRONOUNS = r"(?:it|that|this|there|you|they|he|she|we|i)"
_NEG_VERBS = (
    r"(?:isn['\u2019]?t|aren['\u2019]?t|wasn['\u2019]?t|weren['\u2019]?t|is\s+not|are\s+not|was\s+not|were\s+not|ain['\u2019]?t|['\u2019]s\s+not|['\u2019]re\s+not|"
    r"didn['\u2019]?t|did\s+not|doesn['\u2019]?t|does\s+not|don['\u2019]?t|do\s+not|"
    r"hasn['\u2019]?t|has\s+not|haven['\u2019]?t|have\s+not|hadn['\u2019]?t|had\s+not|"
    r"won['\u2019]?t|will\s+not|wouldn['\u2019]?t|would\s+not|can['\u2019]?t|cannot|can\s+not|couldn['\u2019]?t|could\s+not|shouldn['\u2019]?t|should\s+not)"
)
_POS_TARGETS = (
    r"(?:it['\u2019]s|it\s+is|that['\u2019]s|that\s+is|this\s+is|you['\u2019]re|you\s+are|they['\u2019]re|they\s+are|he['\u2019]s|he\s+is|she['\u2019]s|she\s+is|we['\u2019]re|we\s+are|there['\u2019]s|there\s+is|what['\u2019]s|what\s+is|"
    r"it\s+was|that\s+was|this\s+was|there\s+was|they\s+were|we\s+were|he\s+was|she\s+was|you\s+were|"
    r"we['\u2019]ve|they['\u2019]ve|you['\u2019]ve|i['\u2019]ve|we\s+have|they\s+have|you\s+have|i\s+have|"
    r"but\s+also|but\s+rather|but\s+instead|but\s+it['\u2019]s|but\s+it\s+is|instead|rather)"
)
_DELIMITERS = r"(?:[;,:\u2013\u2014-]|--)"
_HARD_DELIMITERS = r"(?:[;:\u2013\u2014-]|--)"

ANTITHESIS_PATTERN = re.compile(
    rf"\b{_NEG_VERBS}\s+[^;:.!?]+(?:{_DELIMITERS}\s*\b(?:{_POS_TARGETS}|but\s+\w+)|{_HARD_DELIMITERS}\s*\b(?:{_PRONOUNS}\s+\w+|(?:the|a|an)\s+\w+\s+(?:is|are|was|were)\b))\b"
    rf"|\bnot\s+(?:a|an|the|just|only|merely|simply|as|for|about|by|in|to|from|with|because)\s+[^;:.!?]+{_DELIMITERS}\s*\b(?:{_POS_TARGETS}|but\b|{_PRONOUNS}\b)"
    rf"|[a-z0-9\"'\u201d\u2019]\s*{_DELIMITERS}\s*not\s+(?:a|an|the|just|only|merely|simply|some|your|their|our|his|her|its|by|for|from|in|on|about|around|through|with|because|out\s+of|\w+ing)\b"
    rf"|\bstop(?:s|ped|ping)?\s+[^;:.!?]+\band\s+start(?:s|ed|ing)?\s+\w+ing\b"
    rf"|\b(?:don['\u2019]?t|do\s+not|never)\s+(\w+)\s+[^;:.!?]+{_HARD_DELIMITERS}\s*(?:\1|instead|rather)\b"
    rf"|\bless\s+(?:about|of\s+a)\s+[^;:.!?]+\b(?:and\s+)?more\s+(?:about|of\s+a)\b",
    re.IGNORECASE
)

_cached_words_mtime: float = 0.0
_cached_words: list[str] = []
_cached_regex: Optional[re.Pattern] = None
_cached_token_ids: set[int] = set()
_cached_token_model: Optional[str] = None

def load_banned_words() -> list[str]:
    """Loads and caches banned words from variables/banned_words.json."""
    global _cached_words_mtime, _cached_words, _cached_regex, _cached_token_ids
    if not os.path.exists(BANNED_WORDS_FILE):
        return []
    try:
        mtime = os.path.getmtime(BANNED_WORDS_FILE)
        if mtime != _cached_words_mtime or not _cached_words:
            with open(BANNED_WORDS_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                banned = data.get("banned_words", [])
                if isinstance(banned, dict):
                    _cached_words = [str(w).strip().lower() for w in banned.keys() if str(w).strip()]
                else:
                    _cached_words = [str(w).strip().lower() for w in banned if str(w).strip()]
            _cached_words_mtime = mtime
            _cached_regex = None
            _cached_token_ids = set()
        return _cached_words
    except Exception as e:
        print(f"[BANNED WORDS] Error loading {BANNED_WORDS_FILE}: {e}", flush=True)
        return _cached_words or []

def _expand_root_stems(words: list[str]) -> list[str]:
    """Normalizes pluralized entries into root stems while preserving original words."""
    roots = []
    seen = set()
    for word in words:
        clean = word.strip().lower()
        if not clean:
            continue
        candidates = [clean]
        if len(clean) > 4 and clean.endswith(("sses", "shes", "ches", "xes", "zes")):
            candidates.append(clean[:-2])
        elif len(clean) > 4 and clean.endswith("ies"):
            candidates.append(f"{clean[:-3]}y")
        elif len(clean) > 3 and clean.endswith("s") and not clean.endswith(("ss", "us", "is")):
            candidates.append(clean[:-1])
        for c in candidates:
            if c not in seen:
                seen.add(c)
                roots.append(c)
    return roots

def get_banned_word_variants() -> set[str]:
    """Expands root banned words into cased and inflected variants."""
    words = _expand_root_stems(load_banned_words())
    variants = set()
    for clean in words:
        forms = {clean}
        if clean.endswith(("s", "sh", "ch", "x", "z")):
            forms.add(f"{clean}es")
        elif clean.endswith("y") and len(clean) > 1 and clean[-2] not in "aeiou":
            forms.add(f"{clean[:-1]}ies")
        else:
            forms.add(f"{clean}s")

        if clean.endswith("e"):
            forms.add(f"{clean}d")
            if not clean.endswith(("ee", "oe", "ye")):
                forms.add(f"{clean[:-1]}ing")
            else:
                forms.add(f"{clean}ing")
            forms.add(f"{clean}r")
            forms.add(f"{clean}st")
        elif clean.endswith("y") and len(clean) > 1 and clean[-2] not in "aeiou":
            forms.add(f"{clean[:-1]}ied")
            forms.add(f"{clean}ing")
        else:
            forms.add(f"{clean}ed")
            forms.add(f"{clean}ing")
            forms.add(f"{clean}er")
            forms.add(f"{clean}est")

        if not clean.endswith("ly"):
            forms.add(f"{clean}ly")

        for form in forms:
            variants.update([
                form,
                f" {form}",
                form.capitalize(),
                f" {form.capitalize()}",
                form.upper(),
                f" {form.upper()}",
            ])
    return variants

def get_banned_words_regex() -> Optional[re.Pattern]:
    """Builds pre-compiled regular expression for banned words and variants."""
    global _cached_regex
    if _cached_regex is not None:
        return _cached_regex

    words = _expand_root_stems(load_banned_words())
    if not words:
        return None

    # Build pattern covering base words and common suffixes
    escaped = [re.escape(w) for w in words]
    pattern = r"\b(?:" + "|".join(escaped) + r")(?:s|es|ed|ing|ly|er|est)?\b"
    _cached_regex = re.compile(pattern, re.IGNORECASE)
    return _cached_regex

def _get_token_cache_path() -> str:
    return str(BANNED_TOKENS_CACHE_PATH)

def _load_token_cache(model_key: str = None) -> set[int]:
    cache_path = _get_token_cache_path()
    if os.path.exists(cache_path) and os.path.exists(BANNED_WORDS_FILE):
        try:
            if os.path.getmtime(cache_path) >= os.path.getmtime(BANNED_WORDS_FILE):
                with open(cache_path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    cached_model = data.get("model")
                    if model_key and cached_model and cached_model != model_key:
                        return set()
                    return set(data.get("token_ids", []))
        except Exception:
            pass
    return set()

def _save_token_cache(token_ids: set[int], model_key: str = None):
    cache_path = _get_token_cache_path()
    try:
        data = {"token_ids": sorted(list(token_ids))}
        if model_key:
            data["model"] = model_key
        with open(cache_path, "w", encoding="utf-8") as f:
            json.dump(data, f)
    except Exception:
        pass

def _find_default_gguf_path() -> Optional[str]:
    model_name = os.getenv("LOCAL_MODEL_NAME", "")
    if not model_name:
        return None
    from sanctuary.variables.settings import LLM_MODELS_DIR, MODELS_DIR
    user_profile = os.environ.get("USERPROFILE") or os.path.expanduser("~")
    candidates = [
        os.path.join(MODELS_DIR, model_name),
        os.path.join(LLM_MODELS_DIR, model_name),
        os.path.join(user_profile, ".lmstudio", "models", model_name),
        model_name,
    ]
    for p in candidates:
        if os.path.isfile(p):
            return os.path.normpath(p)
    return None

def resolve_tokens_from_gguf(gguf_path: str, variants: set[str]) -> set[int]:
    """Extracts exact single-token IDs (and unambiguous >=6-char stem tokens) from a GGUF model."""
    if not gguf_path or not os.path.isfile(gguf_path) or not variants:
        return set()

    # Standalone llama-tokenize binary (line-by-line verification)
    try:
        import subprocess
        from shell.paths import LLAMA_BIN_DIR
        tok_exe = os.path.join(str(LLAMA_BIN_DIR), "llama-tokenize.exe" if os.name == "nt" else "llama-tokenize")
        if os.path.isfile(tok_exe):
            sorted_variants = sorted(list(variants))
            payload = "\n" + "\n".join(sorted_variants) + "\n"
            win_kwargs = {}
            if os.name == "nt":
                si = subprocess.STARTUPINFO()
                si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
                si.wShowWindow = 0
                win_kwargs = {
                    "creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000),
                    "startupinfo": si,
                }
            out = subprocess.check_output(
                [tok_exe, "-m", gguf_path, "-p", payload, "--no-bos"],
                stderr=subprocess.DEVNULL,
                text=True,
                **win_kwargs,
            )
            newline_tid = None
            tokens_by_line = []
            curr_tokens = []
            for line in out.splitlines():
                m = re.match(r"^\s*(\d+)\s*->\s*(.*)", line)
                if m:
                    tid = int(m.group(1))
                    tstr = m.group(2).strip("'")
                    if newline_tid is None:
                        newline_tid = tid
                        continue
                    if tid == newline_tid:
                        tokens_by_line.append(curr_tokens)
                        curr_tokens = []
                    else:
                        curr_tokens.append((tid, tstr))
            if curr_tokens:
                tokens_by_line.append(curr_tokens)

            resolved_ids = set()
            for toks in tokens_by_line:
                if len(toks) == 1:
                    resolved_ids.add(toks[0][0])
                elif len(toks) > 1 and len(toks[0][1].strip()) >= 6:
                    resolved_ids.add(toks[0][0])
            return resolved_ids
    except Exception as e:
        print(f"[BANNED WORDS] llama-tokenize CLI fallback note: {e}", flush=True)

    return set()

def resolve_tokens_from_server(server_url: str, variants: set[str]) -> set[int]:
    """Resolves single-token IDs via running llama-server /tokenize endpoint."""
    if not server_url or not variants:
        return set()
    base_url = server_url.split("/v1/")[0].rstrip("/")
    tokenize_url = f"{base_url}/tokenize"
    import requests
    single_ids = set()
    for v in variants:
        try:
            resp = requests.post(tokenize_url, json={"content": v}, timeout=0.5)
            if resp.status_code == 200:
                toks = resp.json().get("tokens", [])
                if len(toks) == 1:
                    single_ids.add(int(toks[0]))
        except Exception:
            break
    return single_ids

def resolve_token_ids(server_url: str = None, gguf_path: str = None) -> set[int]:
    """Resolves single-token IDs for banned words."""
    global _cached_token_ids, _cached_token_model
    if not gguf_path:
        gguf_path = _find_default_gguf_path()

    model_key = os.path.basename(gguf_path) if gguf_path else None
    if _cached_token_ids and _cached_token_model == model_key:
        return _cached_token_ids
    cached_disk = _load_token_cache(model_key)
    if cached_disk:
        _cached_token_ids = cached_disk
        _cached_token_model = model_key
        return _cached_token_ids

    variants = get_banned_word_variants()
    if not variants:
        return set()

    resolved = set()
    if gguf_path and os.path.isfile(gguf_path):
        resolved = resolve_tokens_from_gguf(gguf_path, variants)

    if not resolved and server_url:
        resolved = resolve_tokens_from_server(server_url, variants)

    if resolved:
        _cached_token_ids = resolved
        _cached_token_model = model_key
        _save_token_cache(resolved, model_key)

    return _cached_token_ids

def get_logit_bias_dict(server_url: str = None, bias_weight: float = DEFAULT_BIAS_WEIGHT, gguf_path: str = None) -> dict[str, float]:
    """Returns logit_bias dictionary {token_id_str: bias_weight} for OpenAI API requests."""
    token_ids = resolve_token_ids(server_url=server_url, gguf_path=gguf_path)
    if not token_ids:
        return {}
    return {str(t_id): float(bias_weight) for t_id in token_ids}

def generate_llama_cli_args(gguf_path: str = None, bias_weight: float = None) -> list[str]:
    """Generates CLI flags for llama-server logit bias at startup."""
    if bias_weight is None:
        bias_weight = DEFAULT_BIAS_WEIGHT

    token_ids = resolve_token_ids(gguf_path=gguf_path)
    if not token_ids:
        return []

    sign_str = "" if bias_weight < 0 else "+"
    args: list[str] = []
    for t_id in sorted(token_ids):
        args.extend(["--logit-bias", f"{t_id}{sign_str}{bias_weight}"])
    return args

_PARAGRAPH_SPLIT_RE = re.compile(r'(\n+)')
_NARRATION_OR_CODE_RE = re.compile(
    r'`[^`\n]+`|'
    r'(?<![*\w\\])\*(?=[A-Za-z0-9"\'\u201c\u2018])'
    r'((?:`[^`\n]+`|\*\*[^*\n]+\*\*|[^*`\n])+?)'
    r'(?<![*\s\\])\*(?![*\w])'
)
_SENTENCE_END_RE = re.compile(r'[.!?\u2026\u2014]["\'\u201d\u2019)\]]?$')
_SENTENCE_SPLIT_RE = re.compile(
    r'((?<=[.!?\u2026])\s+|(?<=[.!?\u2026][*"\'\u201d\u2019)\]])\s+|(?<=[.!?\u2026]\*\*)\s+)'
)
_LIST_PREFIX_RE = re.compile(r'^(\s*(?:(?:[-*+]|\d+\.)\s+)?)')
_MOOD_TAG_RE = re.compile(
    r'(\s*(?:`?\s*<mood\b[^>]*?(?:/>|>.*?</mood>|>)\s*`?|`?\s*\[mood[:\s][^\]]*\]\s*`?)\s*)$',
    re.IGNORECASE | re.DOTALL,
)

_WORD_RE = re.compile(r"[a-z0-9]+(?:['\u2019][a-z]+)?")
_REWRITE_STOPWORDS = frozenset({
    "that", "this", "with", "from", "have", "they", "them", "their", "there", "were", "what",
    "when", "which", "will", "would", "your", "into", "just", "than", "then", "also", "only",
    "very", "been", "being", "does", "here", "more", "most", "some", "such", "over", "about",
})


def _content_words(text: str) -> list[str]:
    return [w for w in _WORD_RE.findall(text.lower()) if len(w) >= 4 and w not in _REWRITE_STOPWORDS]


def _rewrite_rejection_reason(original: str, rewritten: str, banned_count: int, had_antithesis: bool) -> str:
    """Return why a rewrite is unfaithful to the original sentence, or '' when acceptable."""
    allowed_new = 2 * banned_count
    orig_words = set(_content_words(original))
    new_words = [w for w in _content_words(rewritten) if w not in orig_words]
    if len(new_words) > allowed_new:
        return f"introduced words not in original: {', '.join(sorted(set(new_words)))}"
    if len(_WORD_RE.findall(rewritten.lower())) > len(_WORD_RE.findall(original.lower())) + allowed_new:
        return "rewrite is longer than original"
    if _SENTENCE_END_RE.search(original.strip()) and not _SENTENCE_END_RE.search(rewritten.strip()):
        return "rewrite appears truncated"
    if had_antithesis and ANTITHESIS_PATTERN.search(rewritten):
        return "contrast still present"
    return ""

async def _rewrite_single_sentence(
    sentence: str,
    llm_call_func,
    target_model: str,
    banned_regex,
    *,
    is_narration: bool = False,
    paragraph_context: str = "",
) -> str:
    """Evaluates and rewrites an individual sentence within its narration or dialogue formatting domain."""
    prefix_match = _LIST_PREFIX_RE.match(sentence)
    lead_prefix = prefix_match.group(1) if prefix_match else ""
    body = sentence[len(lead_prefix):]
    trail_ws = body[len(body.rstrip()):]
    stripped = body[:len(body) - len(trail_ws)]

    if (
        not stripped
        or "```" in stripped
        or stripped.startswith(("![", "<mood", "[mood:", "#"))
        or (stripped.startswith("`") and stripped.endswith("`") and stripped.count("`") == 2)
    ):
        return sentence

    found_banned = set(banned_regex.findall(stripped)) if banned_regex else set()
    has_antithesis = bool(ANTITHESIS_PATTERN.search(stripped))

    if not found_banned and not has_antithesis:
        return sentence

    instructions = []
    if found_banned:
        words_str = ", ".join(f'"{w}"' for w in sorted(found_banned))
        instructions.append(f"- Replace these words with direct synonyms: {words_str}.")

    if has_antithesis:
        avoid_words = load_banned_words()
        avoid_hint = f" Do not use any of these words: {', '.join(avoid_words)}." if avoid_words else ""
        instructions.append(f"- Keep only the affirmed claim, in the sentence's own words. Drop the negated claim. Add no new words or facts.{avoid_hint}")

    if is_narration:
        fmt_rule = "- Write plain present-tense prose without asterisks or quotation marks."
    elif "**" in stripped:
        fmt_rule = "- Write plain spoken dialogue without quotation marks or single-asterisk *italics*. Keep **bold** emphasis only."
    else:
        fmt_rule = "- Write plain spoken dialogue without asterisks or quotation marks."

    if "`" in stripped:
        fmt_rule += " Preserve inline `code` literals verbatim."
    instructions.append(fmt_rule)

    rules_text = "\n".join(instructions)
    ctx_clean = paragraph_context.strip()
    context_block = (
        f'Context (for word choice only):\n"{ctx_clean}"\n\n'
        if found_banned and ctx_clean and ctx_clean != stripped
        else ""
    )
    prompt = (
        "Rewrite the target sentence adhering strictly to these directives:\n\n"
        f"{rules_text}\n\n"
        f"{context_block}"
        f'Target sentence: "{stripped}"\n\n'
        "Output only the rewritten target sentence."
    )

    try:
        max_tokens = max(64, int(len(stripped.split()) * 2))
        rewritten = await llm_call_func(
            prompt=prompt,
            model=target_model,
            temperature=0.4,
            max_tokens=max_tokens,
        )
        if rewritten and rewritten.strip():
            cleaned = rewritten.strip().strip('"')
            if cleaned:
                if banned_regex and banned_regex.search(cleaned):
                    print(f'[REWRITE REJECTED] "{stripped}" -> "{cleaned}" (still contains banned word)', flush=True)
                    return sentence
                reason = _rewrite_rejection_reason(stripped, cleaned, len(found_banned), has_antithesis)
                if reason:
                    print(f'[REWRITE REJECTED] "{stripped}" -> "{cleaned}" ({reason})', flush=True)
                    return sentence
                print(f'[REWRITE] "{stripped}" -> "{cleaned}"', flush=True)
                return f"{lead_prefix}{cleaned}{trail_ws}"
    except Exception as e:
        print(f"[REWRITE ERROR] {e}", flush=True)

    return sentence

async def replace_banned_words_async(text: str, llm_call_func, target_model: str) -> str:
    """Segments paragraphs and narration spans, rewriting violating sentences concurrently."""
    if not text or "```" in text:
        return text

    banned_regex = get_banned_words_regex()
    if not ANTITHESIS_PATTERN.search(text) and not (banned_regex and banned_regex.search(text)):
        return text

    mood_suffix = ""
    mood_match = _MOOD_TAG_RE.search(text)
    if mood_match:
        mood_suffix = mood_match.group(1)
        text = text[:mood_match.start()]

    para_parts = _PARAGRAPH_SPLIT_RE.split(text)
    structured_paras: list[list[tuple[bool, list[str]]] | str] = []
    tasks = []
    task_targets: list[tuple[list[str], int]] = []

    for p_idx, part in enumerate(para_parts):
        if p_idx % 2 == 1 or not part.strip() or part.lstrip().startswith(("![", "<mood", "[mood:", ">", "#")):
            structured_paras.append(part)
            continue

        segments: list[tuple[bool, str]] = []
        cursor = 0
        for m in _NARRATION_OR_CODE_RE.finditer(part):
            inner = m.group(1)
            if inner is None:
                continue
            before = part[:m.start()].rstrip()
            after = part[m.end():].lstrip()
            is_sent_start = not before or before[-1] in '.!?\u2026*"\'\u201d\u2019)]'
            has_end_punct = bool(_SENTENCE_END_RE.search(inner.strip()))
            if not ((not before and not after) or (is_sent_start and has_end_punct)):
                continue
            if m.start() > cursor:
                segments.append((False, part[cursor:m.start()]))
            segments.append((True, inner))
            cursor = m.end()
        if cursor < len(part):
            segments.append((False, part[cursor:]))

        plain_para = "".join(seg_text for _, seg_text in segments)
        seg_entries: list[tuple[bool, list[str]]] = []
        for is_narration, seg_text in segments:
            s_parts = _SENTENCE_SPLIT_RE.split(seg_text)
            for s_idx in range(0, len(s_parts), 2):
                if s_parts[s_idx].strip():
                    tasks.append(
                        _rewrite_single_sentence(
                            s_parts[s_idx],
                            llm_call_func,
                            target_model,
                            banned_regex,
                            is_narration=is_narration,
                            paragraph_context=plain_para,
                        )
                    )
                    task_targets.append((s_parts, s_idx))
            seg_entries.append((is_narration, s_parts))
        structured_paras.append(seg_entries)

    if tasks:
        results = await asyncio.gather(*tasks)
        for (s_parts, s_idx), rewritten in zip(task_targets, results):
            s_parts[s_idx] = rewritten

    out_parts: list[str] = []
    for entry in structured_paras:
        if isinstance(entry, str):
            out_parts.append(entry)
        else:
            rebuilt_segs = [
                f"*{''.join(s_parts)}*" if is_narr else "".join(s_parts)
                for is_narr, s_parts in entry
            ]
            out_parts.append("".join(rebuilt_segs))

    return "".join(out_parts) + mood_suffix