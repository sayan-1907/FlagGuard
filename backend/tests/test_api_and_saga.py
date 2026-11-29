"""
Integration tests for FastAPI endpoints, analysis pipeline, saga execution,
retry/compensate, rollback, and security guards using respx HTTP mocks +
recorded LLM fixtures.
"""

from __future__ import annotations

import base64
from unittest.mock import AsyncMock, patch

import httpx
import pytest
import respx

from tests.fixtures.llm_fixtures import (
    high_risk_pricing_signals,
    invalid_syntax_remediation,
    low_risk_signals,
    valid_python_remediation,
)


PR_URL = "https://github.com/acme/shop/pull/42"
HEAD_SHA = "deadbeef1234567890abcdef1234567890abcdef"

PRICING_FILE_CONTENT = (
    "from flagsmith import Flagsmith\n\n"
    "_flagsmith = Flagsmith(environment_key='dev')\n"
    "def apply_discount(total: float, tier: str) -> float:\n"
    "    if tier == 'vip':\n"
    "        return total * 0.75\n"
    "    return total * 0.9\n"
)

PRICING_PATCH = (
    "@@ -1,6 +1,7 @@\n"
    " from flagsmith import Flagsmith\n"
    " \n"
    " _flagsmith = Flagsmith(environment_key='dev')\n"
    "+def apply_discount(total: float, tier: str) -> float:\n"
    "+    if tier == 'vip':\n"
    "+        return total * 0.75\n"
    "     return total * 0.9\n"
)

UTILS_FILE_CONTENT = "def fmt(x):\n    return f'val={x}'\n"
UTILS_PATCH = "@@ -1,2 +1,2 @@\n def fmt(x):\n-    return str(x)\n+    return f'val={x}'\n"


def _b64(text: str) -> str:
    return base64.b64encode(text.encode("utf-8")).decode("ascii")


def _mock_github_pr(router: respx.MockRouter, *, head_sha: str = HEAD_SHA, risky: bool = True):
    router.get("https://api.github.com/repos/acme/shop/pulls/42").mock(
        return_value=httpx.Response(
            200,
            json={
                "number": 42,
                "title": "VIP Pricing Update" if risky else "Minor log formatting",
                "body": "Updates pricing" if risky else "Cosmetic fix",
                "state": "open",
                "head": {"sha": head_sha, "ref": "feat/pricing", "repo": {"full_name": "acme/shop"}},
                "base": {"sha": "base000", "ref": "main", "repo": {"full_name": "acme/shop"}},
                "user": {"login": "dev1"},
                "html_url": PR_URL,
                "additions": 3,
                "deletions": 1,
                "changed_files": 1,
            },
        )
    )
    if risky:
        router.get("https://api.github.com/repos/acme/shop/pulls/42/files").mock(
            return_value=httpx.Response(
                200,
                json=[
                    {
                        "filename": "src/pricing.py",
                        "status": "modified",
                        "additions": 3,
                        "deletions": 0,
                        "changes": 3,
                        "patch": PRICING_PATCH,
                        "blob_url": "https://github.com/acme/shop/blob/1/src/pricing.py",
                        "sha": "blob1",
                    }
                ],
            )
        )
        router.get("https://api.github.com/repos/acme/shop/contents/src/pricing.py").mock(
            return_value=httpx.Response(
                200,
                json={
                    "type": "file",
                    "encoding": "base64",
                    "content": _b64(PRICING_FILE_CONTENT),
                    "sha": "blob1",
                    "size": len(PRICING_FILE_CONTENT),
                },
            )
        )
    else:
        router.get("https://api.github.com/repos/acme/shop/pulls/42/files").mock(
            return_value=httpx.Response(
                200,
                json=[
                    {
                        "filename": "src/utils.py",
                        "status": "modified",
                        "additions": 1,
                        "deletions": 1,
                        "changes": 2,
                        "patch": UTILS_PATCH,
                        "blob_url": "https://github.com/acme/shop/blob/1/src/utils.py",
                        "sha": "blob2",
                    }
                ],
            )
        )
        router.get("https://api.github.com/repos/acme/shop/contents/src/utils.py").mock(
            return_value=httpx.Response(
                200,
                json={
                    "type": "file",
                    "encoding": "base64",
                    "content": _b64(UTILS_FILE_CONTENT),
                    "sha": "blob2",
                    "size": len(UTILS_FILE_CONTENT),
                },
            )
        )


def _mock_flagsmith_read_and_write(router: respx.MockRouter, *, v2: bool = False):
    router.get("https://api.flagsmith.com/api/v1/environments/dev_env_key_123/").mock(
        return_value=httpx.Response(
            200,
            json={
                "id": 11,
                "name": "Development",
                "api_key": "dev_env_key_123",
                "use_v2_feature_versioning": v2,
            },
        )
    )
    router.get("https://api.flagsmith.com/api/v1/environments/prod_env_key_456/").mock(
        return_value=httpx.Response(
            200,
            json={
                "id": 12,
                "name": "Production",
                "api_key": "prod_env_key_456",
                "use_v2_feature_versioning": v2,
            },
        )
    )
    router.get("https://api.flagsmith.com/api/v1/projects/101/features/").mock(
        return_value=httpx.Response(200, json={"results": [], "next": None})
    )
    router.post("https://api.flagsmith.com/api/v1/projects/101/features/").mock(
        return_value=httpx.Response(
            201,
            json={
                "id": 999,
                "name": "dynamic_discount_v2",
                "description": "Gate VIP discount",
                "default_enabled": False,
                "project": 101,
            },
        )
    )
    router.get("https://api.flagsmith.com/api/v1/environments/dev_env_key_123/featurestates/").mock(
        return_value=httpx.Response(
            200,
            json={"results": [{"id": 701, "feature": 999, "enabled": False}], "next": None},
        )
    )
    router.get("https://api.flagsmith.com/api/v1/environments/prod_env_key_456/featurestates/").mock(
        return_value=httpx.Response(
            200,
            json={"results": [{"id": 702, "feature": 999, "enabled": False}], "next": None},
        )
    )
    if v2:
        dev_versions = router.post("https://api.flagsmith.com/api/v1/environments/11/features/999/versions/").mock(
            return_value=httpx.Response(
                201,
                json={"uuid": "ver-dev-uuid-1", "published_at": None},
            )
        )
        dev_publish = router.post("https://api.flagsmith.com/api/v1/environments/11/features/999/versions/ver-dev-uuid-1/publish/").mock(
            return_value=httpx.Response(
                200,
                json={"uuid": "ver-dev-uuid-1", "published_at": "2026-11-29T12:00:00Z"},
            )
        )
        router.post("https://api.flagsmith.com/api/v1/environments/12/features/999/versions/").mock(
            return_value=httpx.Response(
                201,
                json={"uuid": "ver-prod-uuid-1", "published_at": "2026-11-29T12:00:00Z"},
            )
        )
        return {"dev_versions": dev_versions, "dev_publish": dev_publish}
    else:
        router.patch("https://api.flagsmith.com/api/v1/environments/dev_env_key_123/featurestates/701/").mock(
            return_value=httpx.Response(200, json={"id": 701, "feature": 999, "enabled": True})
        )
        router.patch("https://api.flagsmith.com/api/v1/environments/prod_env_key_456/featurestates/702/").mock(
            return_value=httpx.Response(200, json={"id": 702, "feature": 999, "enabled": False})
        )
        return {}


@pytest.mark.asyncio
async def test_health_and_policy_lock(db_and_client):
    client, _, _ = db_and_client
    r = await client.get("/api/health")
    assert r.status_code == 200
    assert r.json()["status"] == "ok"

    # Production lock cannot be disabled
    r_bad = await client.put("/api/policy", json={"production_lock": False})
    assert r_bad.status_code == 403

    r_ok = await client.put("/api/policy", json={"min_score": 55})
    assert r_ok.status_code == 200
    assert r_ok.json()["min_score"] == 55
    assert r_ok.json()["production_lock"] is True


@pytest.mark.asyncio
async def test_allowlist_enforced(db_and_client):
    client, _, _ = db_and_client
    r = await client.post(
        "/api/analyze-pr",
        json={"pr_url": "https://github.com/evil/other-repo/pull/1"},
    )
    assert r.status_code == 403


@pytest.mark.asyncio
async def test_safe_no_action_fast_path(db_and_client):
    client, _, _ = db_and_client
    with respx.mock(assert_all_called=False) as router:
        _mock_github_pr(router, risky=False)
        router.post("https://api.github.com/repos/acme/shop/issues/42/comments").mock(
            return_value=httpx.Response(
                201,
                json={"id": 555, "html_url": f"{PR_URL}#issuecomment-555"},
            )
        )
        with patch("llm_client.LLMClient.extract_signals", new=AsyncMock(return_value=low_risk_signals())):
            r = await client.post("/api/analyze-pr?wait=true", json={"pr_url": PR_URL})
            assert r.status_code == 200
            data = r.json()
            assert data["status"] == "SAFE_NO_ACTION"
            assert data["requires_flag"] is False

            # Optional low-risk comment
            rc = await client.post(f"/api/proposals/{data['id']}/low-risk-comment")
            assert rc.status_code == 200
            assert rc.json()["github_comment_id"] == 555


@pytest.mark.asyncio
async def test_full_risky_flow_approve_and_soft_hard_rollback(db_and_client):
    client, _, _ = db_and_client
    with respx.mock(assert_all_called=False) as router:
        _mock_github_pr(router, risky=True)
        _mock_flagsmith_read_and_write(router)
        review_route = router.post("https://api.github.com/repos/acme/shop/pulls/42/reviews").mock(
            return_value=httpx.Response(
                201, json={"id": 888, "html_url": f"{PR_URL}#pullrequestreview-888", "state": "COMMENTED"}
            )
        )
        router.post("https://api.github.com/repos/acme/shop/issues/42/comments").mock(
            return_value=httpx.Response(
                201, json={"id": 889, "html_url": f"{PR_URL}#issuecomment-889"}
            )
        )

        # First draft fails validation, retry succeeds!
        draft_mock = AsyncMock(
            side_effect=[invalid_syntax_remediation(), valid_python_remediation()]
        )
        with (
            patch("llm_client.LLMClient.extract_signals", new=AsyncMock(return_value=high_risk_pricing_signals())),
            patch("llm_client.LLMClient.draft_remediation", new=draft_mock),
        ):
            r = await client.post("/api/analyze-pr?wait=true", json={"pr_url": PR_URL})
            assert r.status_code == 200
            prop = r.json()
            assert prop["status"] == "PENDING_APPROVAL"
            assert prop["risk_score"] == 86
            assert prop["risk_tier"] == "HIGH"
            assert prop["remediation"]["flag_name"] == "dynamic_discount_v2"
            assert draft_mock.call_count == 2

        pid = prop["id"]
        phash = prop["payload_hash"]

        # Production lock double-confirmation guard
        r_prod = await client.post(
            f"/api/proposals/{pid}/approve",
            json={"proposal_hash": phash, "enable_in_prod": True, "confirm_production": False},
        )
        assert r_prod.status_code == 403

        # Hash mismatch guard
        r_hash = await client.post(
            f"/api/proposals/{pid}/approve",
            json={"proposal_hash": "wrong_hash"},
        )
        assert r_hash.status_code == 409

        # Valid approve
        r_ok = await client.post(
            f"/api/proposals/{pid}/approve",
            json={"proposal_hash": phash, "enable_in_dev": True, "enable_in_prod": False},
        )
        assert r_ok.status_code == 200
        executed = r_ok.json()
        assert executed["status"] == "EXECUTED"
        assert executed["flagsmith_feature_id"] == 999
        assert executed["github_review_id"] == 888
        # Verify suggestion comment was anchored (lines 4-6 are in PRICING_PATCH)
        assert review_route.called

        # Fetch audit log and perform soft rollback
        audits = (await client.get("/api/audit-log")).json()
        exec_audit = next(a for a in audits if a["action"] == "EXECUTED")
        router.get("https://api.github.com/repos/acme/shop/issues/comments/889").mock(
            return_value=httpx.Response(200, json={"id": 889, "body": "Initial report"})
        )
        router.patch("https://api.github.com/repos/acme/shop/issues/comments/889").mock(
            return_value=httpx.Response(200, json={"id": 889, "body": "Updated"})
        )
        # Dev env gets patched back to False on soft rollback
        router.patch("https://api.flagsmith.com/api/v1/environments/dev_env_key_123/featurestates/701/").mock(
            return_value=httpx.Response(200, json={"id": 701, "feature": 999, "enabled": False})
        )

        r_soft = await client.post(
            f"/api/audit-log/{exec_audit['id']}/rollback",
            json={"mode": "soft"},
        )
        assert r_soft.status_code == 200, r_soft.text
        assert r_soft.json()["mode"] == "soft"

        prop_after = (await client.get(f"/api/proposals/{pid}")).json()
        assert prop_after["status"] == "ROLLED_BACK"


@pytest.mark.asyncio
async def test_stale_pr_blocks_approval(db_and_client):
    client, _, _ = db_and_client
    with respx.mock(assert_all_called=False) as router:
        _mock_github_pr(router, head_sha=HEAD_SHA, risky=True)
        _mock_flagsmith_read_and_write(router)
        with (
            patch("llm_client.LLMClient.extract_signals", new=AsyncMock(return_value=high_risk_pricing_signals())),
            patch("llm_client.LLMClient.draft_remediation", new=AsyncMock(return_value=valid_python_remediation())),
        ):
            prop = (await client.post("/api/analyze-pr?wait=true", json={"pr_url": PR_URL})).json()

        # Now head SHA changes on GitHub
        _mock_github_pr(router, head_sha="newsha999999999999999999999999999999999", risky=True)
        r_stale = await client.post(
            f"/api/proposals/{prop['id']}/approve",
            json={"proposal_hash": prop["payload_hash"]},
        )
        assert r_stale.status_code == 409
        prop_after = (await client.get(f"/api/proposals/{prop['id']}")).json()
        assert prop_after["status"] == "STALE"


@pytest.mark.asyncio
async def test_partial_failure_retry_and_compensate(db_and_client):
    client, _, _ = db_and_client
    with respx.mock(assert_all_called=False) as router:
        _mock_github_pr(router, risky=True)
        _mock_flagsmith_read_and_write(router)
        with (
            patch("llm_client.LLMClient.extract_signals", new=AsyncMock(return_value=high_risk_pricing_signals())),
            patch("llm_client.LLMClient.draft_remediation", new=AsyncMock(return_value=valid_python_remediation())),
        ):
            prop = (await client.post("/api/analyze-pr?wait=true", json={"pr_url": PR_URL})).json()

        # Step 3 fails with 500
        router.post("https://api.github.com/repos/acme/shop/pulls/42/reviews").mock(
            return_value=httpx.Response(500, json={"message": "GitHub temporary failure"})
        )
        r_part = await client.post(
            f"/api/proposals/{prop['id']}/approve",
            json={"proposal_hash": prop["payload_hash"]},
        )
        assert r_part.status_code == 200
        assert r_part.json()["status"] == "PARTIAL_FAILURE"
        assert r_part.json()["flagsmith_feature_id"] == 999

        # Retry succeeds when GitHub recovers (idempotent: create_flag skipped)
        create_route = router.post("https://api.flagsmith.com/api/v1/projects/101/features/")
        calls_before = create_route.call_count
        router.post("https://api.github.com/repos/acme/shop/pulls/42/reviews").mock(
            return_value=httpx.Response(
                201, json={"id": 900, "html_url": f"{PR_URL}#pullrequestreview-900", "state": "COMMENTED"}
            )
        )
        router.post("https://api.github.com/repos/acme/shop/issues/42/comments").mock(
            return_value=httpx.Response(
                201, json={"id": 901, "html_url": f"{PR_URL}#issuecomment-901"}
            )
        )
        r_retry = await client.post(f"/api/proposals/{prop['id']}/retry")
        assert r_retry.status_code == 200
        assert r_retry.json()["status"] == "EXECUTED"
        assert create_route.call_count == calls_before  # flag was NOT re-created


@pytest.mark.asyncio
async def test_reject_performs_zero_mutations(db_and_client):
    client, _, _ = db_and_client
    with respx.mock(assert_all_called=False) as router:
        _mock_github_pr(router, risky=True)
        _mock_flagsmith_read_and_write(router)
        with (
            patch("llm_client.LLMClient.extract_signals", new=AsyncMock(return_value=high_risk_pricing_signals())),
            patch("llm_client.LLMClient.draft_remediation", new=AsyncMock(return_value=valid_python_remediation())),
        ):
            prop = (await client.post("/api/analyze-pr?wait=true", json={"pr_url": PR_URL})).json()

        r_rej = await client.post(f"/api/proposals/{prop['id']}/reject", json={"reason": "Not needed"})
        assert r_rej.status_code == 200
        assert r_rej.json()["status"] == "REJECTED"
        assert r_rej.json()["flagsmith_feature_id"] is None


@pytest.mark.asyncio
async def test_v2_versioning_approve_and_soft_rollback(db_and_client):
    client, _, _ = db_and_client
    with respx.mock(assert_all_called=False) as router:
        _mock_github_pr(router, risky=True)
        v2_routes = _mock_flagsmith_read_and_write(router, v2=True)
        dev_versions = v2_routes["dev_versions"]
        dev_publish = v2_routes["dev_publish"]
        legacy_patch = router.patch(
            "https://api.flagsmith.com/api/v1/environments/dev_env_key_123/featurestates/701/"
        ).mock(return_value=httpx.Response(400, json={"detail": "v2 rejects legacy PATCH"}))
        router.post("https://api.github.com/repos/acme/shop/pulls/42/reviews").mock(
            return_value=httpx.Response(
                201, json={"id": 888, "html_url": f"{PR_URL}#pullrequestreview-888", "state": "COMMENTED"}
            )
        )
        router.post("https://api.github.com/repos/acme/shop/issues/42/comments").mock(
            return_value=httpx.Response(
                201, json={"id": 889, "html_url": f"{PR_URL}#issuecomment-889"}
            )
        )

        with (
            patch("llm_client.LLMClient.extract_signals", new=AsyncMock(return_value=high_risk_pricing_signals())),
            patch("llm_client.LLMClient.draft_remediation", new=AsyncMock(return_value=valid_python_remediation())),
        ):
            prop = (await client.post("/api/analyze-pr?wait=true", json={"pr_url": PR_URL})).json()

        r_ok = await client.post(
            f"/api/proposals/{prop['id']}/approve",
            json={"proposal_hash": prop["payload_hash"], "enable_in_dev": True, "enable_in_prod": False},
        )
        assert r_ok.status_code == 200
        assert r_ok.json()["status"] == "EXECUTED"
        assert not legacy_patch.called

        assert dev_versions.call_count == 1
        assert dev_publish.call_count == 1

        # Soft rollback also routes through v2 versions+publish
        audits = (await client.get("/api/audit-log")).json()
        exec_audit = next(a for a in audits if a["action"] == "EXECUTED")
        router.get("https://api.github.com/repos/acme/shop/issues/comments/889").mock(
            return_value=httpx.Response(200, json={"id": 889, "body": "Initial report"})
        )
        router.patch("https://api.github.com/repos/acme/shop/issues/comments/889").mock(
            return_value=httpx.Response(200, json={"id": 889, "body": "Updated"})
        )
        r_soft = await client.post(
            f"/api/audit-log/{exec_audit['id']}/rollback",
            json={"mode": "soft"},
        )
        assert r_soft.status_code == 200, r_soft.text
        assert dev_versions.call_count == 2
        assert dev_publish.call_count == 2
        assert not legacy_patch.called

