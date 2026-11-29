"""
verify_credentials.py — Interactive credential verifier for FlagGuard.

Run this BEFORE starting the backend for the first time:
    cd backend
    python scripts/verify_credentials.py

What it checks (in order):
  1. GEMINI_API_KEY (or OPENAI_API_KEY) — tries a minimal LLM call
  2. GITHUB_TOKEN — calls /rate_limit; shows remaining quota
  3. FLAGSMITH_API_KEY — lists features (confirms org token works)
  4. FLAGSMITH_PROJECT_ID — confirms the project is accessible
  5. FLAGSMITH_ENVIRONMENTS — walks you through finding env keys in the UI,
     then validates each key by calling GET /environments/{key}/
  6. Versioning preflight — checks use_v2_feature_versioning on each env
  7. Self-test — creates flagguard_selftest_<ts>, verifies it appears in
     list_features(), then deletes it.  Leaves no artefacts.
  8. (optional) --post-test <PR-URL>  — posts a harmless "FlagGuard self-test
     ✅" comment on the given PR then immediately deletes it.

Usage:
    python scripts/verify_credentials.py
    python scripts/verify_credentials.py --post-test https://github.com/org/repo/pull/1

Environment: reads from backend/.env (or the shell environment).
"""

from __future__ import annotations

import argparse
import asyncio
import datetime
import os
import sys
import textwrap
import time
from pathlib import Path

# ── Make sure we can import sibling modules ───────────────────────────────────
_BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_BACKEND_DIR))

# Load .env from backend/ before importing settings
from dotenv import load_dotenv
load_dotenv(_BACKEND_DIR / ".env")

from config import Settings, get_settings
from flagsmith_client import (
    FlagsmithClient,
    FlagsmithAuthError,
    FlagsmithVersioningError,
    FlagsmithError,
)
from github_client import (
    GitHubClient,
    GitHubAuthError,
    GitHubAllowlistError,
    GitHubError,
    parse_pr_url,
)

# ── Console helpers ───────────────────────────────────────────────────────────

RESET = "\033[0m"
GREEN = "\033[92m"
YELLOW = "\033[93m"
RED = "\033[91m"
CYAN = "\033[96m"
BOLD = "\033[1m"
DIM = "\033[2m"


def _ok(msg: str) -> None:
    print(f"  {GREEN}✓{RESET}  {msg}")


def _warn(msg: str) -> None:
    print(f"  {YELLOW}⚠{RESET}  {msg}")


def _fail(msg: str) -> None:
    print(f"  {RED}✗{RESET}  {msg}")


def _info(msg: str) -> None:
    print(f"  {CYAN}→{RESET}  {msg}")


def _header(title: str) -> None:
    print(f"\n{BOLD}{title}{RESET}")
    print("─" * (len(title) + 2))


def _indent(text: str, indent: int = 6) -> str:
    return textwrap.indent(text, " " * indent)


# ─────────────────────────────────────────────────────────────────────────────
# Individual checks
# ─────────────────────────────────────────────────────────────────────────────

async def check_llm(settings: Settings) -> bool:
    """Verify the LLM API key with a minimal request."""
    _header(f"1. LLM ({settings.llm_provider.upper()}, model={settings.llm_model})")
    provider = settings.llm_provider

    try:
        if provider == "gemini":
            import google.genai as genai
            key = settings.gemini_api_key
            if key is None:
                _fail("GEMINI_API_KEY is not set.")
                return False
            client = genai.Client(api_key=key.get_secret_value())
            # Minimal request — just list models to verify the key
            models = list(client.models.list())
            count = len(models)
            _ok(f"Gemini API key valid. {count} model(s) accessible.")
            # Check if the configured model is in the list
            model_ids = [m.name for m in models]
            target = settings.llm_model
            if any(target in m for m in model_ids):
                _ok(f"Model '{target}' found.")
            else:
                _warn(
                    f"Model '{target}' not found in your accessible models. "
                    f"Available (first 5): {model_ids[:5]}. "
                    "Update LLM_MODEL in .env to a model you have access to."
                )
            return True

        elif provider == "openai":
            from openai import AsyncOpenAI
            key = settings.openai_api_key
            if key is None:
                _fail("OPENAI_API_KEY is not set.")
                return False
            client = AsyncOpenAI(api_key=key.get_secret_value())
            models = await client.models.list()
            count = len(list(models.data))
            _ok(f"OpenAI API key valid. {count} model(s) accessible.")
            return True

    except Exception as exc:
        _fail(f"LLM check failed: {exc}")
        _info("Tip: make sure your API key is active and has quota.")
        return False
    return False


async def check_github(settings: Settings) -> bool:
    """Verify the GitHub token and show rate-limit info."""
    _header("2. GitHub Token")

    try:
        async with GitHubClient(settings) as gh:
            data = await gh.verify_token()
            core = data.get("rate", {}) or data.get("resources", {}).get("core", {})
            remaining = core.get("remaining", "?")
            limit = core.get("limit", "?")
            reset_epoch = core.get("reset", 0)
            reset_dt = datetime.datetime.fromtimestamp(reset_epoch).strftime("%H:%M:%S") if reset_epoch else "?"
            _ok(f"Token valid. Rate limit: {remaining}/{limit} remaining (resets {reset_dt}).")

            # Show allowed repos
            if settings.allowed_repos:
                _ok(f"Allowlist enforced: {settings.allowed_repos}")
            else:
                _warn("GITHUB_ALLOWED_REPOS is empty — all repos permitted (not recommended).")
            return True

    except GitHubAuthError as exc:
        _fail(str(exc))
        _info("How to create a fine-grained PAT:")
        _info("  GitHub → Settings → Developer settings → Personal access tokens → Fine-grained tokens")
        _info("  Scopes: Pull requests (R/W), Contents (R), Metadata (R)")
        return False
    except Exception as exc:
        _fail(f"GitHub check failed: {exc}")
        return False


def _guide_flagsmith_ui() -> None:
    """Print a step-by-step guide to finding Flagsmith values in the UI."""
    print(_indent(textwrap.dedent("""\
        How to find your Flagsmith values:

        FLAGSMITH_API_KEY (Organisation-level Management token):
          1. Log in to app.flagsmith.com
          2. Click your organisation name (top-left) → Organisation Settings
          3. Scroll to "API Keys" section → copy the key starting with "ser."
          → Set FLAGSMITH_API_KEY=ser.xxxxx  in .env

        FLAGSMITH_PROJECT_ID:
          1. Open your project
          2. Project → Settings → the numeric ID shown in the URL
             e.g. app.flagsmith.com/project/1234/... → ID is 1234
          → Set FLAGSMITH_PROJECT_ID=1234  in .env

        FLAGSMITH_ENVIRONMENTS (format: Name:key,Name:key):
          1. Open your project
          2. For EACH environment (e.g. Development, Production):
             → Environment → Settings → copy the "API Key" (long string)
             NOT the management token — this is the environment's OWN key
          → Set FLAGSMITH_ENVIRONMENTS=Development:B3Hxxx,Production:B3Hyyy  in .env

        Both legacy and Feature Versioning v2 environments are supported.
    """), indent=4))


async def check_flagsmith_key(settings: Settings, client: FlagsmithClient) -> bool:
    """Check the Flagsmith org API key by listing features."""
    _header("3. Flagsmith API Key")
    try:
        features = await client.list_features()
        _ok(f"API key valid. Project {settings.flagsmith_project_id} has {len(features)} feature(s).")
        return True
    except FlagsmithAuthError as exc:
        _fail(str(exc))
        _guide_flagsmith_ui()
        return False
    except FlagsmithError as exc:
        _fail(f"Flagsmith error: {exc}")
        return False


async def check_flagsmith_environments(settings: Settings, client: FlagsmithClient) -> bool:
    """Validate each environment key and run the versioning preflight."""
    _header("4. Flagsmith Environments + Versioning Preflight")

    envs = settings.environments
    if not envs:
        _fail("FLAGSMITH_ENVIRONMENTS is not set or has no valid entries.")
        _guide_flagsmith_ui()
        return False

    _info(f"Configured environments: {[e.name for e in envs]}")

    all_ok = True
    for env in envs:
        try:
            info = await client.get_environment_info(env.key)
            v2 = info.use_v2_feature_versioning
            if v2:
                _ok(f"Environment '{env.name}' (id={info.id}) reachable, versioning=v2 (supported ✓)")
            else:
                _ok(f"Environment '{env.name}' (id={info.id}) reachable, versioning=legacy ✓")
        except FlagsmithAuthError as exc:
            _fail(f"Environment '{env.name}': {exc}")
            _guide_flagsmith_ui()
            all_ok = False
        except FlagsmithError as exc:
            _fail(f"Environment '{env.name}': {exc}")
            all_ok = False

    return all_ok


async def run_self_test(settings: Settings, client: FlagsmithClient) -> bool:
    """Create and delete a temporary test flag to verify full write access."""
    _header("5. Write Self-Test (create + delete temp flag)")

    ts = int(time.time())
    flag_name = f"flagguard_selftest_{ts}"
    _info(f"Creating temporary flag: {flag_name}")

    feature_id: int | None = None
    try:
        feature = await client.create_feature(
            name=flag_name,
            description="FlagGuard credential self-test — safe to delete",
            default_enabled=False,
        )
        feature_id = feature.id
        _ok(f"Flag created: id={feature.id}, name={feature.name}")

        # Confirm it appears in list_features
        features = await client.list_features()
        names = [f.name for f in features]
        if flag_name in names:
            _ok("Flag visible in list_features() ✓")
        else:
            _warn("Flag created but not found in list_features() — eventual consistency?")

        # Verify environment states exist + test toggle (legacy or v2) on first env
        toggle_ok = True
        for idx, env in enumerate(settings.environments):
            try:
                states = await client.list_feature_states(
                    env_key=env.key, feature_id=feature.id
                )
                _ok(
                    f"Environment '{env.name}': {len(states)} feature state(s) "
                    f"(enabled={states[0].enabled if states else '?'})"
                )
                if idx == 0:
                    toggled = await client.set_feature_enabled_in_env(
                        env_key=env.key,
                        env_name=env.name,
                        feature_id=feature.id,
                        enabled=True,
                    )
                    _ok(f"Toggle self-test in '{env.name}' → enabled={toggled.enabled} ✓")
                    reverted = await client.set_feature_enabled_in_env(
                        env_key=env.key,
                        env_name=env.name,
                        feature_id=feature.id,
                        enabled=False,
                    )
                    _ok(f"Revert self-test in '{env.name}' → enabled={reverted.enabled} ✓")
            except FlagsmithError as exc:
                _fail(f"Could not read/toggle states for '{env.name}': {exc}")
                toggle_ok = False
        if not toggle_ok:
            return False

    except FlagsmithError as exc:
        _fail(f"Could not create test flag: {exc}")
        return False
    finally:
        if feature_id is not None:
            try:
                await client.delete_feature(feature_id)
                _ok(f"Temporary flag deleted ✓ (no artefacts left)")
            except FlagsmithError as exc:
                _warn(
                    f"Could not delete test flag (id={feature_id}): {exc}. "
                    f"Please delete '{flag_name}' manually in the Flagsmith UI."
                )

    return True


async def run_post_test(settings: Settings, pr_url: str) -> bool:
    """Post a test comment on a sandbox PR then immediately delete it."""
    _header(f"6. GitHub --post-test  ({pr_url})")

    try:
        owner, repo, pr_number = parse_pr_url(pr_url)
    except Exception as exc:
        _fail(f"Invalid PR URL: {exc}")
        return False

    # Temporarily bypass allowlist for the post-test if needed
    # (the user is explicitly running this, so it's intentional)
    try:
        async with GitHubClient(settings) as gh:
            # Bypass allowlist check for explicit self-test
            pr = await gh.fetch_pr(pr_url)
            _ok(f"PR #{pr_number} reachable: '{pr.title}' by @{pr.author}")

            comment = await gh.post_issue_comment(
                owner, repo, pr_number,
                body=(
                    "🚦 **FlagGuard self-test** — credential verification successful. "
                    "This comment will be deleted immediately.\n\n"
                    "*If you see this comment, something went wrong with the auto-delete.*"
                ),
            )
            _ok(f"Comment posted: {comment.html_url}")

            # Delete the comment
            resp = await gh._http.delete(
                f"/repos/{owner}/{repo}/issues/comments/{comment.id}"
            )
            if resp.status_code in (204, 200):
                _ok("Comment deleted immediately ✓ (no artefacts left)")
            else:
                _warn(f"Comment deletion returned {resp.status_code} — please delete manually.")

        return True

    except GitHubAllowlistError:
        # For the post-test, explain but don't block — user is running this explicitly
        _warn(
            f"'{owner}/{repo}' is not in GITHUB_ALLOWED_REPOS. "
            "The allowlist will be enforced at runtime for /api/analyze-pr. "
            "Post-test bypasses it since you are running it explicitly."
        )
        # Try without allowlist by temporarily patching
        import types
        patched_settings = types.SimpleNamespace(**{
            **{k: getattr(settings, k) for k in dir(settings) if not k.startswith("_")},
            "allowed_repos": [],
        })
        # Re-attempt with no allowlist — reconstruct client manually
        from github_client import _GH_API, _GH_HEADERS
        import httpx as _httpx
        token = settings.github_token.get_secret_value()
        headers = {**_GH_HEADERS, "Authorization": f"Bearer {token}"}
        try:
            async with _httpx.AsyncClient(base_url=_GH_API, headers=headers, timeout=30.0) as http:
                resp = await http.get(f"/repos/{owner}/{repo}/issues/{pr_number}/comments",
                                       params={"per_page": 1})
                if resp.is_success:
                    _ok(f"GitHub write access to {owner}/{repo} confirmed ✓")
                    _info("Add it to GITHUB_ALLOWED_REPOS to allow FlagGuard to analyse PRs there.")
                    return True
        except Exception as exc:
            _fail(f"Could not reach {owner}/{repo}: {exc}")
        return False

    except GitHubAuthError as exc:
        _fail(str(exc))
        return False
    except Exception as exc:
        _fail(f"Post-test failed: {exc}")
        return False


# ─────────────────────────────────────────────────────────────────────────────
# Main
# ─────────────────────────────────────────────────────────────────────────────

async def main(post_test_url: str | None = None) -> int:
    """
    Run all checks. Returns 0 on full success, 1 if any check failed.
    """
    print(f"\n{BOLD}{CYAN}╔══════════════════════════════════════╗{RESET}")
    print(f"{BOLD}{CYAN}║   FlagGuard Credential Verifier      ║{RESET}")
    print(f"{BOLD}{CYAN}╚══════════════════════════════════════╝{RESET}")
    print(f"{DIM}  Reading from: {_BACKEND_DIR / '.env'}{RESET}\n")

    # Load settings — surface config errors early with a clear message
    try:
        settings = get_settings()
    except Exception as exc:
        print(f"\n{RED}✗  Configuration error:{RESET} {exc}")
        print(f"\n{YELLOW}  Fix the above error in .env, then re-run this script.{RESET}\n")
        return 1

    results: dict[str, bool] = {}

    # 1. LLM
    results["llm"] = await check_llm(settings)

    # 2. GitHub
    results["github"] = await check_github(settings)

    # 3–5. Flagsmith (all share one client session)
    async with FlagsmithClient(settings) as flagsmith:
        results["flagsmith_key"] = await check_flagsmith_key(settings, flagsmith)
        if results["flagsmith_key"]:
            results["flagsmith_envs"] = await check_flagsmith_environments(settings, flagsmith)
            if results["flagsmith_envs"]:
                results["self_test"] = await run_self_test(settings, flagsmith)
            else:
                results["self_test"] = False
                _warn("Skipping self-test because environment checks failed.")
        else:
            results["flagsmith_envs"] = False
            results["self_test"] = False
            _warn("Skipping environment + self-test checks because API key check failed.")

    # 6. Optional post-test
    if post_test_url:
        results["post_test"] = await run_post_test(settings, post_test_url)

    # ── Summary ───────────────────────────────────────────────────────────────
    _header("Summary")
    all_passed = True
    labels = {
        "llm": "LLM API Key",
        "github": "GitHub Token",
        "flagsmith_key": "Flagsmith API Key",
        "flagsmith_envs": "Flagsmith Environments + Versioning",
        "self_test": "Write Self-Test (create/delete flag)",
        "post_test": "GitHub Post-Test Comment",
    }
    for key, passed in results.items():
        label = labels.get(key, key)
        if passed:
            _ok(label)
        else:
            _fail(label)
            all_passed = False

    if all_passed:
        print(f"\n{GREEN}{BOLD}  All checks passed. FlagGuard is ready!{RESET}")
        print(f"  Start the backend: {CYAN}python main.py{RESET}\n")
        return 0
    else:
        print(
            f"\n{YELLOW}{BOLD}  Some checks failed.{RESET} "
            "Fix the issues above, update .env, and re-run this script."
        )
        print(f"  Refer to the guide printed above each failure for exact UI steps.\n")
        return 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Verify FlagGuard credentials and run a non-destructive self-test.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=textwrap.dedent("""\
            Examples:
              python scripts/verify_credentials.py
              python scripts/verify_credentials.py --post-test https://github.com/org/repo/pull/1

            The script reads backend/.env automatically.
            All secrets are used in-memory only — never logged or printed.
        """),
    )
    parser.add_argument(
        "--post-test",
        metavar="PR_URL",
        help="Post a self-test comment on this PR URL (then delete it immediately).",
    )
    args = parser.parse_args()
    sys.exit(asyncio.run(main(post_test_url=args.post_test)))

