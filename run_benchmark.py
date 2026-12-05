#!/usr/bin/env python3
"""Run a models.yaml entry through the shared Pokémon Red benchmark harness.

    .venv/bin/python run_benchmark.py --model-key 'qwen3.8:27b'

Imports make no requests. The game must already exist and /control must be running
(run.sh handles that). Notes and artifacts start fresh for each invocation, unless
--resume RUN_DIR continues a stopped run in its own directory from its -auto save.
"""

import argparse
import base64
import hashlib
import json
import math
import os
import re
import subprocess
import tempfile
import time

import requests
import yaml

from milestones import MILESTONES, MilestoneTracker
from providers import get_provider
from categories import (CATEGORIES, FRLG_TAB, RVB, RVB4_HISTORY_HEADER, RVB_MAX_PRESSES, TAB, rvb_category,
                        rvb_history_entry, rvb_user_message, rvb_user_parts)
from qwen_red import (
    ALLOWED,
    HARNESS_VERSION,
    HERE,
    NUM_CTX,
    PROMPT_SHA,
    PROMPT_VERSION,
    RUNS_DIR,
    SCHEMA,
    render_system,
    resolve_identity,
    TEMPERATURE,
    build_map,
    compact,
    event,
    shrink_png,
)


def whited_out(state, state_after, steps):
    """True when the party whited out this turn. Red halves the money (floor) and warps to the last Pokémon
    Center: no purchase does both. FireRed's penalty depends on level and badges instead, so there it is the
    game's own "whited out" line (from either a plain press's `said` or `a_until_dialog_end`'s `dialog.text`),
    or losing money and changing map in a turn that began inside a battle."""
    for s in steps:
        if not isinstance(s, dict):
            continue
        if "whited out" in str(s.get("said") or "").lower():
            return True
        dlg = s.get("dialog")
        if isinstance(dlg, dict) and any("whited out" in str(line).lower() for line in (dlg.get("text") or ())):
            return True
    before, after = ((s.get("player") or {}).get("money") for s in (state, state_after))
    maps = [(s.get("map") or {}).get("map_id") for s in (state, state_after)]
    if not (isinstance(before, int) and isinstance(after, int) and before > 0) or maps[0] == maps[1]:
        return False
    return after == before // 2 or bool((state.get("battle") or {}).get("in_battle") and after < before)


HARNESS_CORE_FILES = (
    "milestones.py",
    "providers.py",
    "run_benchmark.py",
    "qwen_red.py",
    "serve_live.py",
    "categories.py",
)
HARNESS_OPTIONAL_FILES = (
    "chatgpt_provider.py",
    "chatgpt_auth.py",
    "xai_auth.py",
    "frlg.py",
    "frlg_reader.py",
    "frlg_collision.py",
    "frlg_milestones.py",
    "frlg_mapnames.py",
    "frlg_tab.py",
)
HARNESS_FILES = HARNESS_CORE_FILES + HARNESS_OPTIONAL_FILES

PROVIDER_ONLY_FIELDS = {
    "thinking_style": frozenset({"anthropic", "vertex"}),
    "cache_read_cost_per_mtok": frozenset({"anthropic", "vertex", "openrouter", "meta"}),
    "openrouter_host": frozenset({"openrouter"}),
    "long_prompt_tokens": frozenset({"anthropic", "vertex"}),
    "long_prompt_rate_multiplier": frozenset({"anthropic", "vertex"}),
    "project": frozenset({"vertex", "google"}),
    "region": frozenset({"vertex", "google"}),
}
COMMON_MODEL_FIELDS = frozenset({
    "key", "provider", "api_model_id", "display_name", "family", "params", "quant",
    "context", "num_ctx", "think", "release_date", "input_cost_per_mtok",
    "output_cost_per_mtok", "max_output_tokens", "timeout", "max_call_s",
    "max_call_chars", "temperature", "structured_output", "rates_valid_until",
})
KNOWN_MODEL_FIELDS = COMMON_MODEL_FIELDS | frozenset(PROVIDER_ONLY_FIELDS)


def _normalize_model(row, model_key):
    model = dict(row)
    for field in ("provider", "api_model_id", "family"):
        if not isinstance(model.get(field), str) or not model[field].strip():
            raise ValueError(f"{model_key}: {field} must be a nonempty string")
    model["provider"] = model["provider"].strip().lower()
    model.setdefault("think", "low")
    if not isinstance(model["think"], str):
        raise ValueError(f"{model_key}: think must be a string (quote 'off' in YAML)")
    model["num_ctx"] = model.get("num_ctx", model.get("context", NUM_CTX))
    if type(model["num_ctx"]) is not int or model["num_ctx"] <= 0:
        raise ValueError(f"{model_key}: context/num_ctx must be a positive integer")
    max_out = model.get("max_output_tokens")
    if max_out is not None and (type(max_out) is not int or max_out <= 0):
        raise ValueError(f"{model_key}: max_output_tokens must be a positive integer")
    timeout = model.get("timeout")
    if timeout is not None and (type(timeout) not in (int, float)
                                or not math.isfinite(timeout) or timeout <= 0):
        raise ValueError(f"{model_key}: timeout must be a positive number of seconds")
    model.setdefault("temperature", TEMPERATURE)
    temperature = model["temperature"]
    if (type(temperature) not in (int, float)
            or not math.isfinite(temperature) or temperature < 0):
        raise ValueError(f"{model_key}: temperature must be finite and nonnegative")
    # PyYAML also accepts unquoted ISO dates, which it loads as date objects.
    release = model.get("release_date")
    if hasattr(release, "isoformat"):
        model["release_date"] = release.isoformat()
    return model


def load_model(model_key, registry_path=None):
    """Load one registry row; context is the registry's alias for num_ctx."""
    with open(registry_path or os.path.join(HERE, "models.yaml")) as source:
        registry = yaml.safe_load(source)
    rows = registry.get("models") if isinstance(registry, dict) else None
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise ValueError("models.yaml must contain a models list of mappings")
    matches = [row for row in rows if row.get("key") == model_key]
    if len(matches) != 1:
        keys = ", ".join(str(row.get("key")) for row in rows)
        raise ValueError(f"Expected one registry entry for {model_key!r}; available: {keys}")
    return _normalize_model(matches[0], model_key)


def make_provider(model):
    """Pass only settings supported by the existing adapter constructors."""
    opts = {name: model.get(name) for name in (
        "input_cost_per_mtok", "output_cost_per_mtok",
    )}
    # Only when set: the adapters' own defaults differ, and None would override them.
    if model.get("max_output_tokens") is not None:
        opts["max_tokens"] = model["max_output_tokens"]
    if model.get("timeout") is not None:
        opts["timeout"] = model["timeout"]
    if model.get("max_call_s") is not None:
        opts["max_call_s"] = model["max_call_s"]
    if model.get("max_call_chars") is not None:
        opts["max_call_chars"] = model["max_call_chars"]
    # OpenAI-shaped adapters only: skip the strict response_format on a backend that rejects it.
    if model.get("structured_output") is not None:
        opts["structured_output"] = bool(model["structured_output"])
    if model["provider"] in PROVIDER_ONLY_FIELDS["thinking_style"] and model.get("thinking_style") is not None:
        opts["thinking_style"] = model["thinking_style"]
    if model["provider"] in PROVIDER_ONLY_FIELDS["cache_read_cost_per_mtok"] and model.get("cache_read_cost_per_mtok") is not None:
        opts["cache_read_cost_per_mtok"] = model["cache_read_cost_per_mtok"]
    if model["provider"] in PROVIDER_ONLY_FIELDS["openrouter_host"] and model.get("openrouter_host") is not None:
        opts["host"] = model["openrouter_host"]
    if model["provider"] in PROVIDER_ONLY_FIELDS["long_prompt_tokens"] and model.get("long_prompt_tokens") is not None:
        opts["long_prompt_tokens"] = model["long_prompt_tokens"]
        opts["long_prompt_rate_multiplier"] = model["long_prompt_rate_multiplier"]
    if model["provider"] in PROVIDER_ONLY_FIELDS["project"]:
        # project falls back to GOOGLE_CLOUD_PROJECT in the adapter, so a row may omit it and
        # keep the project id out of a public repo. On "vertex" region defaults to the global
        # endpoint, which is the one WITHOUT the 10% regional premium; on "google" it is opt-in
        # and only moves a Vertex Express key off the default endpoint.
        for name in ("project", "region"):
            if model.get(name) is not None:
                opts[name] = model[name]
    if model["provider"] == "ollama":
        opts["num_ctx"] = model["num_ctx"]
    if model["provider"] in {"ollama", "google"}:
        opts["temperature"] = model["temperature"]
    # A row with a published rate change carries the last day its rates hold. Past it, cost()
    # would quietly record the old, lower rate, so refuse to start until the row is re-priced.
    until = model.get("rates_valid_until")
    if until and time.strftime("%Y-%m-%d") > str(until):
        raise ValueError(f"{model['key']}: rates were valid through {until}; update "
                         "input_cost_per_mtok / output_cost_per_mtok before running")
    provider = get_provider(model["provider"], model["api_model_id"], **opts)
    # Reject missing hosted rates before starting a run, rather than at summary time.
    provider.cost({"prompt": 0, "completion": 0})
    return provider


def harness_fingerprint():
    """Git SHA + a hash over every file that defines run behavior or scoring. Call at run
    START so a mid-run edit can't mislabel the code the process actually loaded."""
    try:
        git_sha = subprocess.check_output(
            ["git", "-C", HERE, "rev-parse", "--short", "HEAD"], text=True, timeout=5).strip()
    except Exception:  # container has no .git: deploy drops the sha in env or a GIT_SHA file
        git_sha = os.environ.get("POKEBENCH_GIT_SHA")
        if not git_sha and os.path.exists(os.path.join(HERE, "GIT_SHA")):
            git_sha = open(os.path.join(HERE, "GIT_SHA")).read().strip() or None
    try:
        blob = b""
        for name in HARNESS_CORE_FILES:
            blob += open(os.path.join(HERE, name), "rb").read()
        # The subscription adapters and FireRed harness modules are optional in older deployments;
        # a missing copy must not null every run's sha.
        for name in HARNESS_OPTIONAL_FILES:
            if os.path.exists(os.path.join(HERE, name)):
                blob += open(os.path.join(HERE, name), "rb").read()
        files_sha = hashlib.sha256(blob).hexdigest()[:16]
    except Exception:
        files_sha = None
    return git_sha, files_sha


def write_summary(artifact_dir, run_id, model, provider, run_name, tracker,
                  turns_used, budget, tokens, wall_s, notes, save_name,
                  harness_git_sha=None, harness_files_sha=None, blackouts=(),
                  termination="budget", failed_attempts=None, category=None, calibration=False,
                  presses_used=None, milestone_presses=None, presses_exact=True, resumes=()):
    """The qwen_red.write_summary JSON keys, with registry/adapter provenance."""
    provider_name = model["provider"]
    cat = category or CATEGORIES[TAB]
    summary = {
        "run_id": run_id,
        # Which board this run belongs to (categories.py). Receipts written before this field
        # existed are TAB: that is the only harness there was.
        "category": cat.id,
        "model": model["api_model_id"],
        # The human label. "model" stays the id actually sent to the API, which on Azure is
        # the DEPLOYMENT name, so the board had no clean name to show for those rows.
        # .get, not [], deliberately: a missing label must never raise HERE. write_summary runs
        # after the whole run is done, so a KeyError would throw away a completed result over
        # a cosmetic field. The site falls back to "model" when this is absent.
        "display_name": model.get("display_name"),
        "provider": provider_name,
        "family": model["family"],
        "run_name": run_name,
        "prompt_version": cat.prompt_version,
        "prompt_sha": cat.prompt_sha,
        "harness_version": HARNESS_VERSION,
        "harness_git_sha": harness_git_sha,
        "harness_files_sha": harness_files_sha,
        # the model's actual output ceiling, recorded so it can't drift from the setting a run claims
        "max_output_tokens": getattr(provider, "max_tokens", None),
        # An adapter that serves more than one endpoint names the one it used (Google is
        # AI Studio vs Vertex Express), so the summary records which credit pool paid.
        "execution_route": ("ollama-local" if provider_name == "ollama"
                            else getattr(provider, "route", None) or f"{provider_name}-api"),
        "think_level": model["think"],
        "num_ctx": model["num_ctx"],
        # Anthropic/OpenAI adapters leave temperature at the API default.
        "temperature": model["temperature"] if provider_name in {"ollama", "google"} else None,
        "allowed_actions": sorted(cat.allowed),
        "run_date": time.strftime("%Y-%m-%d"),
        "model_release_date": model.get("release_date"),
        "model_params": model.get("params"),
        "quant": model.get("quant"),
        "artifacts": {"log": "log.jsonl", "save_state": save_name},
        "notes": notes,
        "budget_turns": budget,
        "turns_used": turns_used,  # completed turns only: an attempt cut short by SIGINT is not a turn
        # budget | beat_brock | interrupted | stopped | provider_error | crashed — a partial run is never a scored result
        "termination_reason": termination,
        "wall_time_s": round(wall_s, 1),
        # wall time minus what failed calls and their backoff burned (failed_attempts.seconds): the
        # play time, which a provider outage should not inflate. The site shows this when present.
        "active_time_s": round(wall_s - (failed_attempts or {}).get("seconds", 0), 1),
        "tokens_in": tokens["prompt"],
        "tokens_out": tokens["completion"],
        # tokens_in counts what the model SAW, so on a caching provider cost_usd is lower than
        # tokens_in x the list rate. These two say why, instead of leaving the receipts
        # unreconcilable. 0 on providers that cache automatically: their discount is real but
        # invisible in the usage they report, so cost_usd there stays a ceiling.
        "tokens_cache_write": tokens.get("cache_write", 0),
        "tokens_cache_read": tokens.get("cache_read", 0),
        # retried attempts (bad JSON, refusals, empty replies): work the model did that tokens_in/out exclude
        "failed_attempts": {k: round(v, 1) if k == "seconds" else v
                            for k, v in (failed_attempts or {"count": 0, "prompt": 0, "completion": 0}).items()},
        "cost_usd": provider.cost(tokens),
        "youtube_url": None,
        "timestamp": time.strftime("%Y%m%d_%H%M%S"),
        "blackouts": list(blackouts),  # turns the party whited out (leaderboard replay drops a skull there)
        **tracker.summary(),
    }
    if presses_used is not None:
        # Button presses, as distinct from turns and actions: a_until_dialog_end is one action and
        # up to 100 presses, wait_60 is zero. The number other pixels-and-buttons harnesses quote.
        summary["presses_used"] = presses_used
        summary["milestone_presses"] = dict(milestone_presses or {})
        summary["presses_exact"] = bool(presses_exact)  # False: an action call failed mid-run, so this is a floor
    if getattr(provider, "billing_mode", None) == "subscription":
        summary["billing_mode"] = "subscription"
    served = getattr(provider, "served_model", None)
    if isinstance(served, str) and served:  # adapters that read the model back off the reply
        summary["served_model"] = served
    if calibration:
        # A pilot that exists to size the category (budget, press cap). Never a board result.
        summary["calibration"] = True
    if resumes:
        # The run stopped and was continued from its own save and receipts (--resume): where, when,
        # why it had stopped, and the code that continued it. Whether that still counts is the board's call.
        summary["resumes"] = list(resumes)
    path = os.path.join(artifact_dir, "summary.json")
    with open(path, "x") as output:
        json.dump(summary, output, indent=2)
    print(f"\n=== RUN SUMMARY -> {path} ===", flush=True)
    cost = summary["cost_usd"]
    cost_str = ("subscription (not priced per token)" if summary.get("billing_mode") == "subscription"
                else f"${cost:.6f}" if isinstance(cost, (int, float)) else "$? (rates unset)")
    print(f"furthest: {summary['furthest_label']} (idx {summary['furthest_index']}) | "
          f"turns {turns_used}/{budget} | tok in/out {tokens['prompt']}/{tokens['completion']} | "
          f"{cost_str} | {wall_s:.0f}s", flush=True)
    return path


def game_epoch(server):
    """The server's current game counter, so a milestone post can prove which game it is about."""
    try:
        return requests.get(f"{server}/milestones", timeout=10).json().get("epoch")
    except Exception:
        return None      # an older server has no epoch; posting without one is still accepted


def record_milestones(server, tracker, state, turn, epoch=None):
    before = set(tracker.first_turn)
    tracker.update(state, turn)
    for key, label, _ in tracker.ladder:
        if key in tracker.first_turn and key not in before:
            print(f"🏁 MILESTONE: {label} (turn {turn})", flush=True)
            event(server, "key_moment", description=f"Milestone: {label}", category="milestone", turn=turn)
            try:  # feed the dashboard JOURNEY tracker; summary.json is the scoring source of truth
                requests.post(f"{server}/milestones",
                              json={"key": key, "label": label, "turn": turn, "epoch": epoch},
                              timeout=10)
            except Exception:
                pass
    return tracker.goal_key in tracker.first_turn


def save_game(server, name):
    """Save names are unique to the run; the server owns the actual save file."""
    try:
        response = requests.post(f"{server}/save", json={"name": name}, timeout=30)
        response.raise_for_status()
        if response.json().get("success"):
            return name
    except Exception as exc:
        print(f"save error: {exc}", flush=True)
    return None


# Headroom (tokens) reserved on top of the measured text so the assembled request — system,
# notes, state, map, screenshot, and the model's own output — never overflows the context.
# A 480x432 PNG costs well under 1600 tokens on every provider we run; 16384 covers the
# largest output allowance.
_IMAGE_TOKENS = 1600
_OUTPUT_TOKENS = 16384
_SAFETY_TOKENS = 1024
# How many milestone spans of history to keep. Anchor the prompt window at the start of the
# Nth-from-newest milestone reached and drop everything older: stale pre-objective context
# (Pallet, Route 1) falls away while the CURRENT objective's full trail is retained, so a
# model's own loop evidence (revisiting the same tile) stays intact. fit_recent still caps
# the result at num_ctx, bounding cost when a model is stuck at one milestone for many turns.
MILESTONE_WINDOW = 2
# Provider-error policy: abort on auth/billing bodies, back off 5s→300s, give up after this many
# seconds of consecutive failures. Billing 429s look like rate limits by status; only the body tells.
ERROR_WINDOW = 1800
# "gousagelimiterror": OpenCode Go's plan cap (5-hour / weekly / monthly). The opencode client keys its
# own quota handling on "GoUsageLimitError" in the body; the 5-hour window clears on its own.
BILLING_WORDS = ("credits are depleted", "credit balance", "prepay", "insufficient_quota", "insufficient quota",
                 "gousagelimiterror")
# How often to re-probe the provider while paused waiting for a top-up. Deliberately not the
# exponential backoff the other errors use: a human is refilling a balance, and the useful
# question is "has it landed yet", asked at a steady rate.
BILLING_POLL_S = 60
# rvb4 (2026-10-11): rvb3's words in a cache-friendly order, plus the two wording changes Anthropic's
# refusal filter needed. Every RVB seat reruns on it, so it's the default; rvb3 stays selectable.
RVB_DEFAULT_GOAL = "brock-finish-cached"


def milestone_anchor_turn(tracker, keep):
    """Turn to start the prompt window at: the first-hit turn of the keep-th milestone from
    the newest one reached. Fewer than `keep` milestones reached -> 0 (keep all history).
    furthest_index is monotonic, so regressing off a milestone never moves the anchor back."""
    recorded = [key for key, _l, _p in tracker.ladder if key in tracker.first_turn]
    if len(recorded) < keep:
        return 0
    return tracker.first_turn[recorded[-keep]]


def pose_of(st):
    sm = st.get("map") or {}
    sp = (st.get("player") or {}).get("position") or {}
    return {"map_id": sm.get("map_id"), "map_name": sm.get("map_name"), "pos": [sp.get("x"), sp.get("y")],
            "loaded": sm.get("loaded", True)}


def fmt_pose(p):
    if p.get("loaded", True) is False:
        return "no map (title/intro)"
    pos = p.get("pos") or [None, None]
    return f"{p.get('map_name') or 'Unknown'} ({pos[0]},{pos[1]})"


def fit_recent(history, num_ctx, static_chars, scale=1.0):
    """Newest whole history entries that fit the model's context after reserving room for the
    rest of the request. Keeps a chronological suffix; returns [] when nothing fits — never the
    whole list, which a bare history[-0:] slice would wrongly return. `scale` shrinks the budget
    after a provider has said the request was too large (RVB only; see CONTEXT_WORDS)."""
    reserve = _IMAGE_TOKENS + _OUTPUT_TOKENS + _SAFETY_TOKENS + -(-static_chars // 4)
    budget_chars = int(max(0, num_ctx - reserve) * 4 * scale)  # ~4 chars/token, conservative for prose
    kept, used = [], 0
    for line in reversed(history):
        used += len(line) + 1
        if used > budget_chars:
            break
        kept.append(line)
    kept.reverse()
    return kept


def rvb4_window(history, fitted, floor):
    """rvb4's view of the history: everything from `floor` on, where `fitted` is what fit_recent
    kept. Dropping one oldest entry per turn would change the first cached block every turn and
    turn every cache read into a write, so when the window must shrink it drops a quarter at once
    and the prefix stays put until the next drop. Returns (entries, new floor)."""
    if not fitted:                      # nothing fits: show nothing, but don't move the floor
        return [], floor
    start = len(history) - len(fitted)
    if start > floor:
        floor = start + len(fitted) // 4   # a window under 4 entries trims only what it must
    return history[floor:], floor


# A provider saying the request itself was too big. Four characters per token is a fine estimate
# for English prose and a bad one for a notes file full of numbers or code (closer to 1.5), so RVB
# halves its notes/history view each time it sees one of these and retries, instead of resending
# the same oversized request until the error window expires.
# Input-side wording only. "max_tokens" and bare "too long" are OUT: Anthropic's output truncation
# reads "returned no complete plan: max_tokens", and shrinking the input for that would be wrong.
CONTEXT_WORDS = ("context length", "context_length", "maximum context", "context window",
                 "prompt is too long", "input is too long", "too many tokens", "token limit",
                 "input length", "input token", "prompt is too large", "request too large")


def fit_notes(notes, num_ctx, static_chars, scale=1.0):
    """RVB notes are uncapped on disk. When the file alone cannot fit the model's context, show
    its head and say so in the message, so the model knows the harness cut the VIEW, not the file.
    Returns (text to show, characters not shown)."""
    reserve = _IMAGE_TOKENS + _OUTPUT_TOKENS + _SAFETY_TOKENS + -(-static_chars // 4)
    budget_chars = int(max(0, num_ctx - reserve) * 4 * scale)
    if len(notes) <= budget_chars:
        return notes, 0
    keep = max(0, budget_chars - 240)
    return (notes[:keep] + f"\n[Your notes file is {len(notes):,} characters; only the first {keep:,} fit in "
            "your context. The full file is kept on disk. Rewrite it shorter to see all of it.]"), len(notes) - keep


def presses_in(steps):
    """Real button presses in one turn's traced steps: a_until_dialog_end reports its own count,
    wait_N presses nothing, an action that errored before running presses nothing, anything else is one."""
    total = 0
    for st in steps:
        if not isinstance(st, dict) or "error" in st:
            continue
        if isinstance(st.get("dialog"), dict):
            total += int(st["dialog"].get("presses") or 0)
        elif not str(st.get("action", "")).startswith("wait_"):
            total += 1
    return total


def verify_fresh_game(server):
    """Refuse to score against a game that is already part-played.

    `run.sh` POSTs /games/new with `curl --fail`, but the per-model launchers on the box do that
    step by hand and the runner itself never checked. A missed or failed reset does not announce
    itself: the loop scores the PREVIOUS run's progress, and because MilestoneTracker only arms
    once it has seen Red's House, a game parked past it can also never trip a rung at all. Both
    produce a finished-looking summary.json, which is the worst shape a scoring bug can take.

    Checked against the emulator's own RAM rather than the /milestones display dict, since that
    dict is display state and a stale POST can repopulate it (#14). A fresh game means no badges
    and no party; the title screen and Red's bedroom both satisfy it.
    """
    try:
        state = requests.get(f"{server}/state", timeout=10).json()
    except Exception as exc:
        raise SystemExit(f"cannot read {server}/state to confirm a fresh game: {exc}")
    player = state.get("player") or {}
    # badges is the list of names and badge_count the number; read both so a shape change on
    # either side cannot quietly turn this check into a no-op.
    badges = player.get("badge_count") or len(player.get("badges") or [])
    party = state.get("party") or []
    if badges or party:
        raise SystemExit(
            f"refusing to start: {server} is already part-played "
            f"(badges={badges}, party={len(party)}). POST /games/new, set /control to running, "
            "then launch again.")


def load_resume(run_dir, model, cat, budget):
    """Everything run() keeps in memory, rebuilt from a stopped run's receipts so the run can
    continue in the same directory. log.jsonl is the source for what the model saw (history,
    the rvb4 cache window) and what it cost (tokens, presses); summary.json, which the runner's
    `finally` writes even on a crash, holds the rest (milestones, stall time, blackouts, wall
    time). A run killed so hard that its summary never landed cannot be resumed exactly, so
    this refuses rather than guess. Raises SystemExit with the reason on any mismatch."""
    run_dir = os.path.abspath(run_dir.rstrip("/"))
    summary_path = os.path.join(run_dir, "summary.json")
    log_path = os.path.join(run_dir, "log.jsonl")
    if not (os.path.isfile(summary_path) and os.path.isfile(log_path)):
        raise SystemExit(f"refusing to resume {run_dir}: it needs both log.jsonl and summary.json")
    with open(summary_path) as f:
        prior = json.load(f)
    # A resume under a different prompt, model, category or turn clock is a different run.
    for field, want in (("category", cat.id), ("prompt_sha", cat.prompt_sha),
                        ("model", model["api_model_id"]), ("budget_turns", budget)):
        have = prior.get(field, TAB if field == "category" else None)
        if have != want:
            raise SystemExit(f"refusing to resume: {field} is {have!r} in {summary_path} but {want!r} here")
    if prior.get("termination_reason") in ("beat_brock", "beat_misty") or prior.get("turns_used", 0) >= budget:
        raise SystemExit(f"refusing to resume: {run_dir} already finished ({prior.get('termination_reason')}, "
                         f"{prior.get('turns_used')}/{budget} turns)")

    rows, ctx_scale = [], 1.0
    with open(log_path) as f:
        for line in f:
            row = json.loads(line)
            if row.get("turn_not_counted"):
                # The view only ever shrinks on a context rejection, so the smallest scale is current.
                ctx_scale = min(ctx_scale, row.get("notes_view_scale", ctx_scale))
            elif "plan" in row:
                rows.append(row)
    if not rows:
        raise SystemExit(f"refusing to resume {run_dir}: no completed turns in log.jsonl")
    if rows[-1]["turn"] != prior.get("turns_used"):
        raise SystemExit(f"refusing to resume: log.jsonl ends at turn {rows[-1]['turn']} but summary.json "
                         f"says {prior.get('turns_used')} turns were used")

    history, history_turns, total_tokens = [], [], {"prompt": 0, "completion": 0}
    for row in rows:
        if cat.id == RVB:
            plan = row["plan"]
            proposed = plan.get("actions")
            actions = ([a for a in proposed if isinstance(a, str) and a in cat.allowed]
                       if isinstance(proposed, list) else [])
            history.append(rvb_history_entry(row["turn"], str(plan.get("thought") or "").strip(), actions))
        else:
            history.append(row["feedback"])
        history_turns.append(row["turn"])
        for key, value in (row.get("tokens") or {}).items():
            total_tokens[key] = total_tokens.get(key, 0) + value
    if total_tokens["prompt"] != prior.get("tokens_in") or total_tokens["completion"] != prior.get("tokens_out"):
        raise SystemExit(f"refusing to resume: log.jsonl sums to {total_tokens['prompt']}/{total_tokens['completion']} "
                         f"tokens but summary.json says {prior.get('tokens_in')}/{prior.get('tokens_out')}")

    cache_floor = 0
    if cat.cached_layout:
        # The last request shows HEADER + history[floor:] joined by newlines, built before that
        # turn's own entry was appended. Recover the floor by matching that block exactly.
        shown = str(rows[-1].get("user_message") or "")
        before = history[:-1]
        body = shown[len(RVB4_HISTORY_HEADER):] if shown.startswith(RVB4_HISTORY_HEADER) else None
        floor = next((i for i in range(len(before))
                      if body is not None and body.startswith("\n".join(before[i:]) + "\n\n")), None)
        if floor is None:
            raise SystemExit("refusing to resume: could not find the rvb4 history window in the last turn's request")
        cache_floor = floor

    pose = next((st["after"] for row in reversed(rows) for st in reversed(row.get("steps") or [])
                 if isinstance(st, dict) and isinstance(st.get("after"), dict)), None)
    notes_path = os.path.join(run_dir, "notes.md")
    notes = open(notes_path).read() if os.path.isfile(notes_path) else ""
    return {
        "dir": run_dir, "prior": prior, "history": history, "history_turns": history_turns,
        "total_tokens": total_tokens, "turn": rows[-1]["turn"], "presses_used": rows[-1].get("presses_total") or 0,
        "presses_exact": prior.get("presses_exact", True) and all(r.get("presses") is not None for r in rows),
        "ctx_scale": ctx_scale, "cache_floor": cache_floor, "notes": notes, "pose": pose,
        "first_turn": {m["key"]: m["turn"] for m in prior.get("milestones") or []},
        "milestone_presses": dict(prior.get("milestone_presses") or {}),
        "failed_attempts": {"count": 0, "prompt": 0, "completion": 0, "seconds": 0.0,
                            **(prior.get("failed_attempts") or {})},
        "blackouts": list(prior.get("blackouts") or []),
        "wall_time_s": float(prior.get("wall_time_s") or 0.0),
    }


def load_saved_game(server, run_id, pose):
    """Put the emulator back where the stopped run left it: the game session whose latest save is
    this run's `-auto` state, loaded through the server's own session load. Then check the player
    stands where the log says the last completed turn ended, so a stale save cannot resume silently."""
    games = requests.get(f"{server}/games", timeout=10).json().get("games") or []
    match = [g for g in games if g.get("latest_save") == f"{run_id}-auto"]
    if len(match) != 1:
        raise SystemExit(f"refusing to resume: {server} has {len(match)} game sessions whose latest save is "
                         f"{run_id}-auto (need exactly one)")
    requests.post(f"{server}/games/{match[0]['id']}/load", timeout=60).raise_for_status()
    now = pose_of(requests.get(f"{server}/state", timeout=10).json())
    if pose is not None and (now["map_id"], list(now["pos"])) != (pose.get("map_id"), list(pose.get("pos") or [])):
        raise SystemExit(f"refusing to resume: the save puts the player at {fmt_pose(now)}, "
                         f"but the last logged turn ended at {fmt_pose(pose)}")
    return match[0]["id"]


def run(model, provider, server, budget=1000, run_name="run", no_frames=False,
        pause_on_billing=0, category=TAB, calibration=False, rvb_goal=RVB_DEFAULT_GOAL, resume_dir=None):
    cat = rvb_category(rvb_goal) if category == RVB else CATEGORIES[category]
    if cat.id == RVB and model["provider"] == "jev":
        # Jev discards the screenshot and reads the text state; RVB has no text state to read.
        raise ValueError("jev cannot play RVB: it has no vision, and RVB gives the model nothing else")
    server = server.rstrip("/")
    resume = load_resume(resume_dir, model, cat, budget) if resume_dir else None
    if resume and bool(resume["prior"].get("calibration")) != bool(calibration):
        raise SystemExit("refusing to resume: --calibration must match how the run started")
    if resume:
        artifact_dir = resume["dir"]
        run_id = os.path.basename(artifact_dir)
        load_saved_game(server, run_id, resume["pose"])
        # write_summary opens with "x": keep the stopped run's summary beside the new one.
        os.rename(os.path.join(artifact_dir, "summary.json"),
                  os.path.join(artifact_dir, f"summary.pre-resume-{time.strftime('%Y%m%d_%H%M%S')}.json"))
        if not no_frames:
            os.makedirs(os.path.join(artifact_dir, "frames"), exist_ok=True)
    else:
        verify_fresh_game(server)
        os.makedirs(RUNS_DIR, exist_ok=True)
        slug = re.sub(r"[^A-Za-z0-9_-]+", "-", model["key"]).strip("-")[:80] or "model"
        if cat.id != TAB:
            slug = f"{slug}-{cat.id}"
        prefix = f"{slug}-{time.strftime('%Y%m%d_%H%M%S')}-"
        artifact_dir = tempfile.mkdtemp(prefix=prefix, dir=RUNS_DIR)
        if not no_frames:
            os.makedirs(os.path.join(artifact_dir, "frames"))
        run_id = os.path.basename(artifact_dir)
    log_path = os.path.join(artifact_dir, "log.jsonl")
    notes_path = os.path.join(artifact_dir, "notes.md")
    if not resume:
        with open(log_path, "x"):
            pass
    print(f"run artifacts -> {artifact_dir}  (category {cat.id}, prompt {cat.prompt_version}/{cat.prompt_sha}, "
          f"ctx {model['num_ctx']}{', CALIBRATION: not a board result' if calibration else ''})", flush=True)

    if cat.id == FRLG_TAB:
        from frlg_milestones import FRLGMilestoneTracker
        tracker = FRLGMilestoneTracker()
    else:
        tracker = MilestoneTracker()
    # Read once, at the start, and carry it on every milestone post: that is what makes a post
    # from a previous run identifiable as stale rather than merely late.
    epoch = game_epoch(server)
    run_start = time.time()
    harness_git_sha, harness_files_sha = harness_fingerprint()  # snapshot the code at run start
    try:  # tell the /stream dashboard which model is playing (branding, colors, ctx label)
        requests.post(f"{server}/run_meta", json={
            "model": model["api_model_id"], "display_name": model.get("display_name") or "", "think": model["think"], "ctx": model["num_ctx"],
            "route": ("local" if model["provider"] == "ollama" else "api"),
            "prompt_version": cat.prompt_version, "category": cat.id,
            "game": "firered" if cat.id == FRLG_TAB else "red",   # the stream page's game name
        }, timeout=10)
    except Exception:
        pass
    total_tokens = {"prompt": 0, "completion": 0}
    notes = ""
    history = []
    history_turns = []  # turn number per history entry (turns can be skipped)
    presses_used = 0
    presses_exact = True    # False once any /action/traced call failed: presses may have landed unrecorded
    action_outstanding = False  # an /action/traced call is in flight: an interrupt here leaves presses unknown
    ctx_scale = 1.0         # RVB notes/history view budget multiplier, halved on a context-size rejection
    cache_floor = 0         # rvb4: oldest history entry shown; only moves in chunks (see below)
    milestone_presses = {}  # milestone key -> cumulative presses when it was first recorded

    def note_presses(count=None):
        for key in tracker.first_turn:
            milestone_presses.setdefault(key, presses_used if count is None else count)

    stall_unsent = [False]

    def sync_stall():
        """Send the running TOTAL, not a delta: a post lost to a server hiccup is repaired by the next one.
        No epoch, no post: the server refuses those, and the summary's accounting does not depend on it."""
        if epoch is None:
            return
        try:
            requests.post(f"{server}/stall", json={"total": round(failed_attempts["seconds"], 1), "epoch": epoch},
                          timeout=3).raise_for_status()
            stall_unsent[0] = False
        except Exception:
            stall_unsent[0] = True

    def note_stall(seconds):
        """Wall time a failed call and its backoff burned. The summary's active_time_s leaves it out,
        and /stall tells the overlay clock to, so cutting the frozen stretch from a VOD leaves no jump."""
        failed_attempts["seconds"] += seconds
        sync_stall()

    def stalled_sleep(seconds):
        """Backoff counts only the time it actually slept: a Ctrl-C mid-pause must not credit the rest."""
        slept_from = time.time()
        try:
            time.sleep(seconds)
        finally:
            note_stall(time.time() - slept_from)

    def record(state_like, turn_no, count=None):
        """record_milestones, with the press credit noted even if the POST inside it is interrupted."""
        try:
            return record_milestones(server, tracker, state_like, turn_no, epoch)
        finally:
            note_presses(count)
    name = model.get("display_name")
    game_name = "Pokémon FireRed" if cat.id == FRLG_TAB else "Pokémon Red"
    identity = (f"You are {name}, an AI playing {game_name} live on stream." if name
                else resolve_identity(model["api_model_id"], model["provider"]))
    system_prompt = cat.render_system(identity)  # for TAB this is qwen_red.render_system, byte for byte
    turn = 0
    turns_done = 0  # turns whose plan reached the emulator; `turn` may be one ahead mid-attempt
    termination = "budget"
    failed_attempts = {"count": 0, "prompt": 0, "completion": 0, "seconds": 0.0}  # retried model calls: usage and time the totals exclude
    save_name = None
    acted = False
    blackouts = []
    errors_in_a_row = 0
    first_error_at = None
    billing_waited = 0
    resumes = []
    if resume:
        prior = resume["prior"]
        # The receipt keeps the original start's code fingerprint; each resume records its own.
        resumes = list(prior.get("resumes") or []) + [{
            "turn": resume["turn"] + 1, "timestamp": time.strftime("%Y%m%d_%H%M%S"),
            "prior_termination": prior.get("termination_reason"),
            "harness_git_sha": harness_git_sha, "harness_files_sha": harness_files_sha}]
        harness_git_sha, harness_files_sha = prior.get("harness_git_sha"), prior.get("harness_files_sha")
        run_name = prior.get("run_name") or run_name
        tracker.first_turn.update(resume["first_turn"])
        tracker._started = bool(tracker.first_turn)
        run_start = time.time() - resume["wall_time_s"]   # downtime between the two runners is not play time
        total_tokens, notes = resume["total_tokens"], resume["notes"]
        history, history_turns = resume["history"], resume["history_turns"]
        presses_used, presses_exact = resume["presses_used"], resume["presses_exact"]
        ctx_scale, cache_floor = resume["ctx_scale"], resume["cache_floor"]
        milestone_presses.update(resume["milestone_presses"])
        turn = turns_done = resume["turn"]
        failed_attempts, blackouts = resume["failed_attempts"], resume["blackouts"]
        acted, save_name = True, f"{run_id}-auto"
        for key, label, _ in tracker.ladder:   # the restarted server's journey tracker starts empty
            if key in tracker.first_turn:
                try:
                    requests.post(f"{server}/milestones", json={"key": key, "label": label,
                                  "turn": tracker.first_turn[key], "epoch": epoch}, timeout=10)
                except Exception:
                    pass
        print(f"resuming {run_id} at turn {turn + 1}/{budget} ({len(history)} history entries, "
              f"cache floor {cache_floor}, {presses_used} presses)", flush=True)
    try:
        # A turn is one model plan that reached the emulator. Pauses, server hiccups and
        # provider errors retry the same turn number so outages never eat the model's budget.
        while turn < budget:
            turn += 1
            try:
                control = requests.get(f"{server}/control", timeout=10).json().get("state", "running")
            except Exception:
                control = "running"
            if control == "paused":
                turn -= 1
                time.sleep(3)
                continue
            if control == "stopped":
                print("control = stopped, exiting", flush=True)
                termination = "stopped"
                break

            try:
                frame = requests.get(f"{server}/frame", timeout=20).json()
                state = frame["state"]  # one snapshot: state, warps, screen_text, screenshot all agree
                screen_text = frame.get("screen_text") or "(nothing written on screen)"
                # Warps render exit/door tiles as D/S (a door shown as a plain . once cost ~95 turns);
                # a text box overwrites tilemap rows and paints false # walls, so hide the map instead.
                if frame.get("dialog_open") or frame.get("screen_text"):
                    amap = "(map hidden while text is on screen)"
                elif frame.get("settle") == "capped":
                    amap = "(map hidden while frame is unsettled)"
                elif frame.get("menu_open") or frame.get("in_battle"):
                    amap = "(no map: in battle or menu)"
                else:
                    amap = build_map(state, frame.get("warps") or ()) or frame.get("ascii") or "(no map: in battle or menu)"
                img = shrink_png(base64.b64decode(frame["screenshot_b64"]))
            except Exception as exc:
                print(f"[turn {turn}] server not reachable ({exc}); retrying", flush=True)
                turn -= 1
                time.sleep(5)
                continue

            if record(state, turn):
                print(f"🏆 {tracker.ladder[tracker.furthest_index][1]} at turn {turn} — ceiling reached, ending run.", flush=True)
                termination = tracker.goal_key   # "beat_brock" on Red, "beat_misty" on FireRed
                break
            if cat.id == RVB:
                # Screenshot plus the model's own past. No state text, no map, no screen text, and
                # no milestone-anchored window either: the anchor moves when RAM says a milestone
                # was hit, and a window that jumps would itself be a signal from the harness.
                clock = (turn, budget) if rvb_goal != "game" else None
                shown_notes, notes_dropped = fit_notes(notes, model["num_ctx"],
                                                       len(system_prompt) + len(rvb_user_message("", [], clock)), ctx_scale)
                shell = rvb_user_message(shown_notes, [], clock)
                recent = fit_recent(history, model["num_ctx"], len(system_prompt) + len(shell), ctx_scale)
                if cat.cached_layout:
                    recent, cache_floor = rvb4_window(history, recent, cache_floor)
                user = (rvb_user_parts if cat.cached_layout else rvb_user_message)(shown_notes, recent, clock)
            else:
                notes_dropped = 0
                frlg = cat.id == FRLG_TAB
                clock_line = f"TURN {turn} OF {budget}.\n\n" if frlg else ""  # FireRed's prompt promises the clock
                head = f"{clock_line}NOTES:\n{notes or '(no notes yet)'}\n\nRECENT TURNS:\n"
                tail = (f"\n\nSTATE:\n{compact(state)}\n\nSCREEN TEXT (words on screen right now):\n{screen_text}"
                        f"\n\nWALKABILITY MAP (you are @ at {'H5' if frlg else 'E5'}):\n{amap}"
                        "\n\nThe screenshot is attached. Take your turn.")
                anchor = milestone_anchor_turn(tracker, MILESTONE_WINDOW)
                windowed = [h for h, t in zip(history, history_turns) if t >= anchor]
                recent = fit_recent(windowed, model["num_ctx"], len(system_prompt) + len(head) + len(tail))
                user = head + "\n".join(recent) + tail
            frame_file = None
            if not no_frames:
                frame_file = f"frames/turn-{turn:04d}.png"
                with open(os.path.join(artifact_dir, frame_file), "wb") as output:
                    output.write(base64.b64decode(img))  # exactly the resized PNG passed to provider.chat
            observation = {"frame_file": frame_file, "collision": state.get("collision"),
                           "warps": frame.get("warps") or [], "party_count": len(state.get("party") or []),
                           "dialog_open": frame.get("dialog_open"), "menu_open": frame.get("menu_open"),
                           "map_loaded": frame.get("map_loaded", True),
                           "in_battle": frame.get("in_battle"), "settle": frame.get("settle")}
            started = time.time()
            try:
                plan, thinking, tokens = provider.chat(system_prompt, user, img, cat.schema, model["think"])
                # A name outside ALLOWED used to be dropped while the REST of the batch still ran, so
                # the trailing confirmation press landed on whatever the shortened sequence left on
                # screen: Nex turn 268 reopened FIGHT instead of selecting RUN. A plan that cannot be
                # executed as written is a model error, not a shorter plan, so it takes the same retry
                # path as malformed JSON. An EMPTY list still falls through to the wait_60 default
                # below -- a model choosing to do nothing is a legal turn, an unrunnable plan is not.
                proposed_names = plan.get("actions")
                invalid = ([a for a in proposed_names if not (isinstance(a, str) and a in cat.allowed)]
                           if isinstance(proposed_names, list) else [])
                if invalid:
                    plan_error = ValueError("plan used actions outside the allowed set: "
                                            + ", ".join(repr(a) for a in invalid[:6]))
                    plan_error.raw_output = json.dumps(plan)[:2000]
                    plan_error.usage = tokens   # the rejected attempt still cost these tokens
                    raise plan_error
                if cat.id == RVB and (not isinstance(proposed_names, list) or len(proposed_names) > RVB_MAX_PRESSES):
                    # TAB turns a missing list into wait_60 and silently keeps the first six. RVB
                    # has no fallback press and no macros to hide behind: a plan that is not a list
                    # of at most six buttons is a plan the rules do not allow, and it retries like one.
                    # (An EMPTY list is still legal: a turn spent pressing nothing.)
                    what = (f"plan has {len(proposed_names)} presses; the limit is {RVB_MAX_PRESSES}"
                            if isinstance(proposed_names, list) else "plan actions must be a list of button names")
                    plan_error = ValueError(what)
                    plan_error.raw_output = json.dumps(plan)[:2000]
                    plan_error.usage = tokens
                    raise plan_error
            except Exception as exc:
                if frame_file:
                    # A retried turn gets the required canonical filename; preserve this failed
                    # request's image separately so its log record cannot point at a later PNG.
                    error_frame = frame_file[:-4] + f"-error-{time.time_ns()}.png"
                    os.rename(os.path.join(artifact_dir, frame_file), os.path.join(artifact_dir, error_frame))
                    observation["frame_file"] = error_frame
                response = getattr(exc, "response", None)
                status = getattr(response, "status_code", None)
                body = (getattr(response, "text", None) or "")[:500]
                usage = getattr(exc, "usage", None)  # adapters attach usage when the response arrived but the plan was bad
                failed_attempts["count"] += 1
                for key in ("prompt", "completion"):
                    failed_attempts[key] += int((usage or {}).get(key, 0))
                note_stall(time.time() - started)  # the failed call's own wall time
                too_big = cat.id == RVB and any(w in (str(exc) + " " + body).lower() for w in CONTEXT_WORDS)
                if too_big:
                    ctx_scale = max(ctx_scale / 2, 1 / 64)
                    print(f"[turn {turn}] request too large for the context; notes/history view scaled to {ctx_scale:.4g}", flush=True)
                with open(log_path, "a") as output:
                    output.write(json.dumps({"turn": turn, "category": cat.id, "model_error": str(exc), "error_body": body,
                                             "raw_output": getattr(exc, "raw_output", None),
                                             "model_s": time.time() - started, "tokens": usage,
                                             "user_message": user,  # the exact request this attempt failed on
                                             **({"notes_view_scale": ctx_scale} if too_big else {}),
                                             "turn_not_counted": True, **observation}) + "\n")
                errors_in_a_row += 1
                first_error_at = first_error_at or time.time()
                # Auth and billing failures never clear on their own (a depleted-credits 429 once looped
                # 5,341 times overnight), and a provider that stays down past the window is not worth waiting on.
                billing = any(word in body.lower() for word in BILLING_WORDS)
                if (billing and not getattr(exc, "non_retryable", False)
                        and pause_on_billing and billing_waited < pause_on_billing):
                    # A dry balance is the one provider error a human can fix DURING the run,
                    # and aborting throws away everything already paid for: claude-opus-5 died
                    # this way on turn 284 of 1000 with $16.94 spent and no board result.
                    # Resetting the error window matters as much as the sleep -- ERROR_WINDOW
                    # is 1800s, so a pause past 30 minutes would otherwise abort regardless.
                    wait = min(BILLING_POLL_S, pause_on_billing - billing_waited)
                    billing_waited += wait
                    print(f"[turn {turn}] *** OUT OF CREDIT *** {body[:200]}\n"
                          f"[turn {turn}] PAUSED; top up and the run resumes on its own. "
                          f"Giving up after {pause_on_billing - billing_waited}s more.",
                          flush=True)
                    errors_in_a_row, first_error_at = 0, None
                    turn -= 1
                    stalled_sleep(wait)
                    continue
                # A too-large request is the one 4xx the runner can fix itself (the view just
                # shrank), so it retries even when the adapter calls the status non-retryable.
                if (status in (401, 402, 403) or billing or getattr(exc, "non_retryable", False)) and not too_big:
                    print(f"[turn {turn}] non-retryable provider error {status}, aborting: {exc} {body}", flush=True)
                    termination = "provider_error"
                    break
                if time.time() - first_error_at > ERROR_WINDOW:
                    print(f"[turn {turn}] provider failing for {ERROR_WINDOW}s straight, aborting: {exc} {body}", flush=True)
                    termination = "provider_error"
                    break
                delay = min(5 * 2 ** (errors_in_a_row - 1), 300)
                print(f"[turn {turn}] model error: {exc} {body}; retrying the same turn in {delay}s", flush=True)
                turn -= 1
                stalled_sleep(delay)
                continue
            errors_in_a_row = 0
            first_error_at = None
            if stall_unsent[0]:
                sync_stall()
            # Per OUTAGE, not per run: a completed turn proves the balance was topped up, so a
            # second dry-out hours later gets the full budget again. It cannot spin forever --
            # clearing this requires a turn that actually went through.
            billing_waited = 0
            elapsed = time.time() - started
            # Accumulate every key the adapter reports, not just the two seeded above: a
            # cache-aware adapter adds cache_write/cache_read, and iterating total_tokens
            # would drop them here and make the summary's cost() blind to the discount.
            for key, value in tokens.items():
                total_tokens[key] = total_tokens.get(key, 0) + value
            thought = str(plan.get("thought") or "").strip()
            intent = str(plan.get("intent") or "").strip()[:80]   # v2 prompts only: the stream's one-line headline
            proposed = plan.get("actions")
            if cat.id == RVB:
                # No wait_60 fallback: an empty list is a turn spent pressing nothing. The game
                # ticks on regardless, and the turn counts.
                actions = ([action for action in proposed if isinstance(action, str) and action in cat.allowed]
                           if isinstance(proposed, list) else [])
            else:
                actions = ([action for action in proposed if isinstance(action, str) and action in ALLOWED][:6]
                           if isinstance(proposed, list) else []) or ["wait_60"]
            dropped = ([str(a) for a in proposed if not (isinstance(a, str) and a in cat.allowed)]
                       if isinstance(proposed, list) else [])   # anything outside the category's actions: logged, never run
            print(f"\n=== turn {turn} | {compact(state).splitlines()[0]} | model {elapsed:.0f}s ===", flush=True)
            if intent:
                print(f"🎯 {intent}", flush=True)
            print(f"💭 {thought}\n  ▶ {' '.join(actions) or '(no presses)'}", flush=True)
            if dropped:
                print(f"[turn {turn}] dropped actions (not allowed in {cat.id}): {dropped}", flush=True)
            event(server, "reasoning", text=thought, intent=intent, turn=turn)   # turn: the v2 page tags the field log with it
            event(server, "decision", text=" ".join(actions) or "(no presses)", turn=turn)
            if plan.get("key_moment"):
                event(server, "key_moment", description=str(plan["key_moment"])[:200], category="milestone", turn=turn)
            state_after = None
            steps = []
            start = end = pose_of(state)
            tail_parts = []
            action_failed = False
            try:
                acted = True
                action_outstanding = True
                response = requests.post(f"{server}/action/traced", json={"actions": actions}, timeout=300)
                response.raise_for_status()
                result_body = response.json()
                action_outstanding = False
                result = f"executed {result_body.get('actions_executed')}"
                state_after = result_body.get("state_after")
                steps = result_body.get("steps") or []
                if steps:
                    start = steps[0].get("before") or start
                    end = next((st["after"] for st in reversed(steps) if st.get("after")), start)  # error steps have no pose
                if start.get("loaded", True) is False and end.get("loaded", True):
                    tail_parts.append(f" MAP LOADED {end.get('map_name')}")  # intro over, first real map
                elif start.get("loaded", True) is False:
                    pass  # still on the title/intro: no place to compare
                elif start.get("map_id") != end.get("map_id"):
                    tail_parts.append(f" MAP CHANGED {start.get('map_name')} -> {end.get('map_name')}")
                elif start.get("pos") == end.get("pos"):
                    ui_turn = bool(steps) and all(st.get("before", {}).get("ui") for st in steps if st.get("before"))
                    moved = any(p.get("map_id") != start.get("map_id") or p.get("pos") != start.get("pos")
                                for st in steps for p in (st.get("before"), st.get("after")) if p)
                    tail_parts.append(" (back at the starting position)" if moved else
                                      " (menu/dialog input, position unchanged)" if ui_turn else " (no movement)")
                blocked = {}
                for st in steps:
                    b, af = st.get("before"), st.get("after")
                    if b and (b.get("ui") or (af and af.get("ui"))):
                        continue  # cursor move inside a menu/dialog/battle
                    if st.get("action", "").startswith("walk_") and b and af and b.get("map_id") == af.get("map_id") and b.get("pos") == af.get("pos"):
                        blocked[st["action"]] = blocked.get(st["action"], 0) + 1
                if blocked:
                    tail_parts.append(" blocked walks: " + ", ".join(f"{k} x{v}" for k, v in blocked.items()))
                pages = []  # dialogue the batch skipped past — SYSTEM promises it is quoted back here
                for st in steps:
                    if isinstance(st.get("dialog"), dict):
                        tail_parts.append(f" dialog: {st['dialog'].get('stop_reason')} after {st['dialog'].get('presses')} A")
                        for line in st["dialog"].get("text") or []:
                            if line and (not pages or line != pages[-1]):
                                pages.append(line)
                    elif st.get("said") and (not pages or st["said"] != pages[-1]):
                        pages.append(st["said"])
                    if "error" in st:
                        tail_parts.append(f" action error: {st['error']}")
                if pages:
                    shown, used = 0, 0
                    for line in pages:
                        used += len(line) + (3 if shown else 0)
                        if used > 1500:
                            break
                        shown += 1
                    tail_parts.append(' said: "' + " | ".join(pages[:shown]) + '"')
                    if shown < len(pages):
                        tail_parts.append(f" (… {len(pages) - shown} more lines not shown)")
            except Exception as exc:
                result = f"action error: {exc}"
                tail_parts.append(f" action error: {exc}")
                action_failed = True
                action_outstanding = False  # the call returned (badly); the interrupt case keeps True
            # Press accounting, with no network in between: the completed turn is persisted below
            # BEFORE any milestone is posted, so an interrupt mid-post cannot lose it. A failed
            # /action/traced call means presses may have landed unrecorded: that turn's count is
            # unknown and the summary says so, rather than reporting an exact zero.
            step_presses = [presses_in([st]) for st in steps]
            presses_before = presses_used
            presses = None if action_failed else sum(step_presses)
            if action_failed:
                presses_exact = False
            else:
                presses_used += presses
            if cat.id == RVB:
                # Uncapped, unsteered. A string with any non-whitespace replaces the file verbatim;
                # empty, blank or absent leaves it alone, so a backend whose strict schema forces
                # the field to exist cannot wipe the notes on the model's behalf.
                if isinstance(plan.get("notes"), str) and plan["notes"].strip():
                    notes = plan["notes"]
                    with open(notes_path, "w") as output:
                        output.write(notes)
            elif plan.get("notes"):
                notes = str(plan["notes"])[:600]
                with open(notes_path, "w") as output:
                    output.write(notes)
            # The harness's account of the turn. TAB shows it to the model next turn; RVB only logs it.
            feedback = f"turn {turn}: {fmt_pose(start)} did [{' '.join(actions)}] -> {fmt_pose(end)}{''.join(tail_parts)}"
            history.append(rvb_history_entry(turn, thought, actions) if cat.id == RVB else feedback)
            history_turns.append(turn)
            row = {
                "turn": turn, "category": cat.id, "state": compact(state), "thinking": thinking,
                "plan": plan, "result": result, "model_s": elapsed, "tokens": tokens,
                # Receipts. In TAB screen_text/map/feedback are also what the model was shown; in
                # RVB they are harness-only, and user_message is the exact text the model got.
                "screen_text": screen_text, "map": amap, "feedback": feedback, "steps": steps,
                "user_message": user, "presses": presses, "presses_total": presses_used,
                **observation,
                "state_after": compact(state_after) if isinstance(state_after, dict) else None,
            }
            if notes_dropped:
                row["notes_dropped_chars"] = notes_dropped
            if dropped:
                row["dropped_actions"] = dropped
            with open(log_path, "a") as output:
                output.write(json.dumps(row) + "\n")
            turns_done = turn
            # Map milestones per step: a milestone map can be entered and left inside one 6-action
            # batch, and the per-step RAM poses expose those transient map_ids the pre/post-turn
            # states miss. Each is credited at the cumulative press that entered it, so a map hit
            # on press 1 of 6 reads +1, not +6. Party/flag/badge rungs resolve on the full
            # state_after below, at the turn's final count: those are at most 5 presses high.
            running = presses_before
            for step, n in zip(steps, step_presses):
                if not action_failed:
                    running += n
                after = step.get("after") if isinstance(step, dict) else None
                if isinstance(after, dict) and after.get("map_id") is not None:
                    record({"map": {"map_id": after["map_id"]}}, turn, running)
            if isinstance(state_after, dict):
                if whited_out(state, state_after, steps):
                    blackouts.append(turn)
                    print(f"💀 BLACKOUT (turn {turn})", flush=True)
            # /action supplies RAM state: credit even a milestone on the last budgeted turn.
            if isinstance(state_after, dict) and record(state_after, turn):
                print(f"🏆 {tracker.ladder[tracker.furthest_index][1]} at turn {turn} — ceiling reached, ending run.", flush=True)
                termination = tracker.goal_key   # "beat_brock" on Red, "beat_misty" on FireRed
                break
            # Every turn, not every 25th: a runner killed without its `finally` (a container
            # restart) leaves this save as the resume point, and it must match the log's last turn.
            save_name = save_game(server, f"{run_id}-auto") or save_name
    except KeyboardInterrupt:
        termination = "interrupted"
        raise
    except Exception:
        termination = "crashed"   # was reported as "budget", which read like a finished run
        raise
    finally:
        if action_outstanding:
            presses_exact = False  # interrupted with a batch in flight: those presses may have landed
        if acted:
            save_name = save_game(server, f"{run_id}-auto") or save_name
        summary_path = write_summary(
            artifact_dir, run_id, model, provider, run_name, tracker, turns_done, budget,
            total_tokens, time.time() - run_start, notes, save_name,
            harness_git_sha, harness_files_sha, blackouts, termination, failed_attempts,
            category=cat, calibration=calibration,
            presses_used=presses_used, milestone_presses=milestone_presses, presses_exact=presses_exact,
            resumes=resumes,
        )
    return summary_path


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model-key", required=True, help="exact key from models.yaml")
    parser.add_argument("--server", default="http://localhost:8765")
    parser.add_argument("--turns", type=int, default=1000)
    parser.add_argument("--run-name", default="")
    parser.add_argument("--no-frames", action="store_true", help="don't save frame PNGs")
    parser.add_argument("--pause-on-billing", type=int, default=0, metavar="SECONDS",
                        help="on an out-of-credit error, pause and re-probe every "
                             f"{BILLING_POLL_S}s for up to SECONDS instead of aborting the run")
    parser.add_argument("--category", choices=sorted(CATEGORIES), default=TAB,
                        help="tab = RAM state + map + macros (the original board); "
                             "rvb = screenshot and eight buttons only (issue #102)")
    parser.add_argument("--calibration", action="store_true",
                        help="unscored pilot: labeled in summary.json and never a board result")
    parser.add_argument("--rvb-goal", choices=("game", "brock", "brock-finish", "brock-finish-cached"), default=None,
                        help="rvb only. game = 'beat the game' (rvb1); brock = name the Boulder Badge and "
                             "show a turn clock (rvb2); brock-finish = rvb2 plus 'the run ends by itself, "
                             "keep pressing' (rvb3); brock-finish-cached = rvb3's instructions with the recent "
                             "turns first and the screenshot last, so the history is prompt-cached, plus the two "
                             "wording changes Anthropic's refusal filter needed (rvb4, the default).")
    parser.add_argument("--resume", metavar="RUN_DIR", default=None,
                        help="continue a stopped run in its own directory from its -auto save; pass the "
                             "same --model-key/--category/--rvb-goal/--turns it started with")
    args = parser.parse_args(argv)
    if args.turns <= 0:
        parser.error("--turns must be positive")
    if args.rvb_goal is not None and args.category != RVB:
        parser.error("--rvb-goal only applies to --category rvb")
    try:
        model = load_model(args.model_key)
        if args.category == RVB and model["provider"] == "jev":
            raise ValueError("jev cannot play RVB: it has no vision, and RVB gives the model nothing else")
        provider = make_provider(model)
    except (OSError, ValueError, yaml.YAMLError) as exc:
        parser.error(str(exc))
    run_name = args.run_name or args.model_key
    if args.calibration:
        run_name = f"calibration-{run_name}"
    try:
        run(model, provider, args.server, args.turns, run_name,
            no_frames=args.no_frames, pause_on_billing=args.pause_on_billing,
            category=args.category, calibration=args.calibration, rvb_goal=args.rvb_goal or RVB_DEFAULT_GOAL,
            resume_dir=args.resume)
    except KeyboardInterrupt:
        print("Run interrupted; partial summary written.", flush=True)
        return 130
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
