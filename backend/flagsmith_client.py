"""
flagsmith_client.py — Flagsmith Management API client (async, httpx).

Auth header format (mandatory): "Authorization: Api-Key <org_token>"
Base URL: FLAGSMITH_API_URL (default https://api.flagsmith.com/api/v1)

All public methods raise typed FlagsmithError subclasses; callers never
need to inspect raw HTTP status codes.

Idempotency contract:
  * create_feature() detects existing flags by name (case-insensitive) and
    returns the existing record rather than raising a 400.
  * delete_feature() silently succeeds if the flag does not exist (404).

Versioning support:
  * Supports BOTH legacy environments (use_v2_feature_versioning=False, via
    PATCH /environments/{env_key}/featurestates/{id}/) AND Feature Versioning v2
    environments (use_v2_feature_versioning=True, via
    POST /environments/{env_id}/features/{fid}/versions/ + publish).
  * preflight_versioning() inspects each environment and reports its mode;
    it is exposed in /api/health?deep=true.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from typing import Any

import httpx

from config import Settings

logger = logging.getLogger(__name__)

# ─────────────────────────────────────────────────────────────────────────────
# Typed errors
# ─────────────────────────────────────────────────────────────────────────────

class FlagsmithError(Exception):
    """Base class for all Flagsmith client errors."""


class FlagsmithAuthError(FlagsmithError):
    """401 / 403 — bad or missing API key."""


class FlagsmithNotFoundError(FlagsmithError):
    """404 — resource not found."""


class FlagsmithRateLimitError(FlagsmithError):
    """429 — rate limit exceeded."""


class FlagsmithServerError(FlagsmithError):
    """5xx — Flagsmith server error."""


class FlagsmithVersioningError(FlagsmithError):
    """
    One or more environments have use_v2_feature_versioning=True.
    Legacy featurestates writes (PATCH /featurestates/{id}/) are rejected
    with 400 by v2 environments. FlagGuard refuses to proceed.
    """


# ─────────────────────────────────────────────────────────────────────────────
# Data classes (plain Python — no Pydantic to keep the client self-contained)
# ─────────────────────────────────────────────────────────────────────────────

@dataclass
class FlagsmithFeature:
    id: int
    name: str
    description: str
    default_enabled: bool
    project: int
    created_date: str = ""
    type: str = "STANDARD"


@dataclass
class FlagsmithFeatureState:
    id: int
    feature: int          # feature id
    environment: str      # environment key (path identifier)
    enabled: bool
    feature_state_value: Any = None
    feature_segment: int | None = None


@dataclass
class FlagsmithEnvironmentInfo:
    id: int
    name: str
    api_key: str          # the public key — used as path identifier
    use_v2_feature_versioning: bool = False


# ─────────────────────────────────────────────────────────────────────────────
# Client
# ─────────────────────────────────────────────────────────────────────────────

class FlagsmithClient:
    """
    Async Flagsmith Management API client.

    Usage:
        async with FlagsmithClient(settings) as client:
            features = await client.list_features()
    """

    def __init__(self, settings: Settings) -> None:
        self._base_url = settings.flagsmith_api_url.rstrip("/")
        self._project_id = settings.flagsmith_project_id
        self._environments = settings.environments  # list[FlagsmithEnvironment]
        # "Api-Key " prefix is mandatory per Flagsmith docs
        self._headers = {
            "Authorization": f"Api-Key {settings.flagsmith_api_key.get_secret_value()}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        self._client: httpx.AsyncClient | None = None
        self._env_info_cache: dict[str, FlagsmithEnvironmentInfo] = {}

    # ── Context manager ───────────────────────────────────────────────────────

    async def __aenter__(self) -> "FlagsmithClient":
        self._client = httpx.AsyncClient(
            base_url=self._base_url,
            headers=self._headers,
            timeout=30.0,
        )
        return self

    async def __aexit__(self, *_: Any) -> None:
        if self._client:
            await self._client.aclose()
            self._client = None

    @property
    def _http(self) -> httpx.AsyncClient:
        if self._client is None:
            raise RuntimeError("FlagsmithClient must be used as an async context manager.")
        return self._client

    # ── Error handling ────────────────────────────────────────────────────────

    def _raise_for_status(self, response: httpx.Response, context: str = "") -> None:
        """Map HTTP status codes to typed exceptions with actionable messages."""
        if response.is_success:
            return
        try:
            body = response.json()
            detail = body.get("detail") or body.get("message") or str(body)
        except Exception:
            detail = response.text[:200]

        prefix = f"[{context}] " if context else ""
        code = response.status_code

        if code in (401, 403):
            raise FlagsmithAuthError(
                f"{prefix}Flagsmith auth failed ({code}): {detail}. "
                "Check FLAGSMITH_API_KEY — it must be an Organisation API key "
                "with 'Api-Key ' prefix, found under Organisation > Settings > API Keys."
            )
        if code == 404:
            raise FlagsmithNotFoundError(f"{prefix}Not found ({code}): {detail}")
        if code == 429:
            retry_after = response.headers.get("Retry-After", "unknown")
            raise FlagsmithRateLimitError(
                f"{prefix}Rate limited (429). Retry-After: {retry_after}s. Detail: {detail}"
            )
        if code >= 500:
            raise FlagsmithServerError(
                f"{prefix}Flagsmith server error ({code}): {detail}"
            )
        # 4xx catch-all
        raise FlagsmithError(f"{prefix}Unexpected response ({code}): {detail}")

    # ── Pagination helper ─────────────────────────────────────────────────────

    async def _get_paginated(self, path: str, params: dict | None = None) -> list[dict]:
        """
        Follow Flagsmith's offset pagination (next URL in response body).
        Returns all results from all pages concatenated.
        """
        results: list[dict] = []
        url: str | None = path
        query = dict(params or {})

        while url:
            resp = await self._http.get(url, params=query if url == path else None)
            self._raise_for_status(resp, context=f"GET {path}")
            data = resp.json()
            results.extend(data.get("results", []))
            # `next` is an absolute URL or null
            next_url: str | None = data.get("next")
            if next_url:
                # Strip the base URL so httpx doesn't double-prefix it
                url = next_url.replace(self._base_url, "")
                query = {}  # params already encoded in next URL
            else:
                url = None

        return results

    # ── Environment info ──────────────────────────────────────────────────────

    async def get_environment_info(self, env_key: str) -> FlagsmithEnvironmentInfo:
        """
        Fetch metadata for one environment (by its public API key).
        Cached per FlagsmithClient session.
        """
        if env_key in self._env_info_cache:
            return self._env_info_cache[env_key]
        resp = await self._http.get(f"/environments/{env_key}/")
        self._raise_for_status(resp, context=f"GET /environments/{env_key}/")
        d = resp.json()
        info = FlagsmithEnvironmentInfo(
            id=d["id"],
            name=d["name"],
            api_key=d["api_key"],
            use_v2_feature_versioning=d.get("use_v2_feature_versioning", False),
        )
        self._env_info_cache[env_key] = info
        return info

    # ── Versioning preflight ──────────────────────────────────────────────────

    async def preflight_versioning(self) -> list[FlagsmithEnvironmentInfo]:
        """
        Inspect every configured environment for legacy vs v2 feature versioning.

        Both modes are supported:
          * legacy (use_v2_feature_versioning=False): PATCH /featurestates/{id}/
          * v2     (use_v2_feature_versioning=True):  POST /features/{id}/versions/ + publish

        Returns the list of FlagsmithEnvironmentInfo.
        """
        infos: list[FlagsmithEnvironmentInfo] = []
        for env in self._environments:
            info = await self.get_environment_info(env.key)
            infos.append(info)
            logger.debug(
                "Environment '%s' (id=%d) versioning=%s",
                info.name,
                info.id,
                "v2" if info.use_v2_feature_versioning else "legacy",
            )
        return infos

    # ── Features (flags) ─────────────────────────────────────────────────────

    async def list_features(self) -> list[FlagsmithFeature]:
        """
        List all features in the project (follows pagination).
        Used for conflict detection (case-insensitive name comparison).
        """
        raw = await self._get_paginated(f"/projects/{self._project_id}/features/")
        return [
            FlagsmithFeature(
                id=d["id"],
                name=d["name"],
                description=d.get("description", ""),
                default_enabled=d.get("default_enabled", False),
                project=d.get("project", self._project_id),
                created_date=d.get("created_date", ""),
                type=d.get("type", "STANDARD"),
            )
            for d in raw
        ]

    async def create_feature(
        self,
        *,
        name: str,
        description: str = "",
        default_enabled: bool = False,
    ) -> FlagsmithFeature:
        """
        Create a feature flag in the project.

        Idempotent: if a flag with the same name already exists (case-insensitive),
        return the existing record instead of raising an error.

        Args:
            name:            Flag name (must match ^[a-z][a-z0-9_]{2,63}$).
            description:     Human-readable description.
            default_enabled: Initial enabled state (always False for safety).

        Returns:
            The created or existing FlagsmithFeature.
        """
        payload = {
            "name": name,
            "description": description,
            "default_enabled": default_enabled,
        }
        resp = await self._http.post(
            f"/projects/{self._project_id}/features/", json=payload
        )

        # 400 can mean "name already exists" — detect and return existing
        if resp.status_code == 400:
            try:
                body = resp.json()
                body_str = str(body).lower()
                if "already exists" in body_str or "unique" in body_str or "name" in body_str:
                    logger.info("Feature '%s' already exists — fetching existing record.", name)
                    existing = await self._find_feature_by_name(name)
                    if existing:
                        return existing
            except Exception:
                pass
            self._raise_for_status(resp, context="POST /features/")

        self._raise_for_status(resp, context="POST /features/")
        d = resp.json()
        return FlagsmithFeature(
            id=d["id"],
            name=d["name"],
            description=d.get("description", ""),
            default_enabled=d.get("default_enabled", False),
            project=d.get("project", self._project_id),
            created_date=d.get("created_date", ""),
            type=d.get("type", "STANDARD"),
        )

    async def _find_feature_by_name(self, name: str) -> FlagsmithFeature | None:
        """Find an existing feature by name (case-insensitive). Returns None if not found."""
        features = await self.list_features()
        name_lower = name.lower()
        for f in features:
            if f.name.lower() == name_lower:
                return f
        return None

    async def delete_feature(self, feature_id: int) -> None:
        """
        Delete a feature flag.
        Idempotent: silently succeeds if the flag is already gone (404).
        Used during hard rollback.
        """
        resp = await self._http.delete(
            f"/projects/{self._project_id}/features/{feature_id}/"
        )
        if resp.status_code == 404:
            logger.info("Feature %d already deleted (404 — idempotent).", feature_id)
            return
        self._raise_for_status(resp, context=f"DELETE /features/{feature_id}/")

    # ── Feature states (per-environment toggles) ──────────────────────────────

    async def list_feature_states(
        self, *, env_key: str, feature_id: int
    ) -> list[FlagsmithFeatureState]:
        """
        List feature states for a feature in one environment.
        Returns one state per segment (plus the environment default).
        """
        raw = await self._get_paginated(
            f"/environments/{env_key}/featurestates/",
            params={"feature": str(feature_id)},
        )
        return [
            FlagsmithFeatureState(
                id=d["id"],
                feature=d["feature"],
                environment=env_key,
                enabled=d.get("enabled", False),
                feature_state_value=d.get("feature_state_value"),
                feature_segment=d.get("feature_segment"),
            )
            for d in raw
        ]

    async def patch_feature_state(
        self, *, env_key: str, feature_state_id: int, enabled: bool
    ) -> FlagsmithFeatureState:
        """
        Enable or disable a feature in one environment.

        Args:
            env_key:           Environment public API key (path identifier).
            feature_state_id:  ID of the featurestate to patch.
            enabled:           Desired enabled state.

        Returns:
            Updated FlagsmithFeatureState.
        """
        resp = await self._http.patch(
            f"/environments/{env_key}/featurestates/{feature_state_id}/",
            json={"enabled": enabled},
        )
        self._raise_for_status(
            resp, context=f"PATCH /featurestates/{feature_state_id}/"
        )
        d = resp.json()
        return FlagsmithFeatureState(
            id=d["id"],
            feature=d["feature"],
            environment=env_key,
            enabled=d.get("enabled", False),
            feature_state_value=d.get("feature_state_value"),
        )

    async def _set_feature_enabled_v2(
        self,
        *,
        env_info: FlagsmithEnvironmentInfo,
        feature_id: int,
        feature_state: FlagsmithFeatureState,
        enabled: bool,
    ) -> FlagsmithFeatureState:
        """
        Update and publish a feature's state in a v2-versioned environment.

        Uses Flagsmith's v2 Feature Versioning API:
          1. POST /environments/{env_id}/features/{feature_id}/versions/
             with feature_states_to_update + publish_immediately=True
          2. If not already published (published_at is None), call
             POST /environments/{env_id}/features/{feature_id}/versions/{uuid}/publish/
        """
        fsv = feature_state.feature_state_value
        if isinstance(fsv, dict):
            fsv_payload = fsv
        elif isinstance(fsv, bool):
            fsv_payload = {"type": "bool", "boolean_value": fsv}
        elif isinstance(fsv, int):
            fsv_payload = {"type": "int", "integer_value": fsv}
        else:
            fsv_payload = {"type": "unicode", "string_value": "" if fsv is None else str(fsv)}

        state_update: dict[str, Any] = {
            "id": feature_state.id,
            "feature": feature_id,
            "enabled": enabled,
            "feature_state_value": fsv_payload,
        }

        versions_path = f"/environments/{env_info.id}/features/{feature_id}/versions/"
        resp = await self._http.post(
            versions_path,
            json={
                "publish_immediately": True,
                "feature_states_to_update": [state_update],
            },
        )
        self._raise_for_status(resp, context=f"POST {versions_path}")
        ver = resp.json()
        version_uuid = ver.get("uuid")

        if not ver.get("published_at") and version_uuid:
            publish_path = f"{versions_path}{version_uuid}/publish/"
            pub_resp = await self._http.post(publish_path, json={})
            self._raise_for_status(pub_resp, context=f"POST {publish_path}")

        return FlagsmithFeatureState(
            id=feature_state.id,
            feature=feature_id,
            environment=env_info.api_key,
            enabled=enabled,
            feature_state_value=feature_state.feature_state_value,
            feature_segment=feature_state.feature_segment,
        )

    async def set_feature_enabled_in_env(
        self,
        *,
        env_key: str,
        env_name: str,
        feature_id: int,
        enabled: bool,
    ) -> FlagsmithFeatureState:
        """
        High-level helper: list states, find the environment default, and
        enable/disable it using legacy PATCH or v2 versioning+publish.

        Args:
            env_key:    Environment public API key.
            env_name:   Human-readable name (for error messages).
            feature_id: Flagsmith feature integer ID.
            enabled:    Desired state.

        Raises:
            FlagsmithError if no environment-level feature state is found.
        """
        env_info = await self.get_environment_info(env_key)
        states = await self.list_feature_states(env_key=env_key, feature_id=feature_id)

        # Prefer the environment-level (non-segment) state where feature_segment is None.
        env_state = next(
            (s for s in states if s.id is not None and s.feature_segment is None),
            next((s for s in states if s.id is not None), None),
        )
        if env_state is None:
            raise FlagsmithError(
                f"No feature state found for feature {feature_id} in environment "
                f"'{env_name}' ({env_key}). "
                "The flag may not have propagated yet — try again in a moment."
            )

        if env_info.use_v2_feature_versioning:
            return await self._set_feature_enabled_v2(
                env_info=env_info,
                feature_id=feature_id,
                feature_state=env_state,
                enabled=enabled,
            )

        return await self.patch_feature_state(
            env_key=env_key,
            feature_state_id=env_state.id,
            enabled=enabled,
        )

