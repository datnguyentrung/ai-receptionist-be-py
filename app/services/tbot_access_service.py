"""Opt-in Java access lookup for future integrations; unused by request dependencies."""

import httpx

from app.core.config import settings
from app.core.tenant_context import TrustedTenantContext


async def fetch_tbot_access(tenant_id: str, bearer: str) -> TrustedTenantContext:
    """Fetch verified access explicitly. Callers decide whether to use this service."""
    async with httpx.AsyncClient(timeout=settings.JAVA_REQUEST_TIMEOUT_SECONDS) as client:
        response = await client.get(
            f"{settings.JAVA_CLOUD_BASE_URL.rstrip('/')}/api/v1/tbot/access",
            headers={"Authorization": f"Bearer {bearer}", "X-Tenant-Id": tenant_id},
        )
    response.raise_for_status()
    verified = response.json()
    if str(verified["tenantId"]) != tenant_id or not verified["userId"]:
        raise ValueError("Invalid verified context")
    return TrustedTenantContext(
        tenant_id=tenant_id,
        user_id=str(verified["userId"]),
        roles=tuple(verified.get("roles") or ()),
        permissions=tuple(verified.get("permissions") or ()),
        user_access_token=bearer,
        source="java-verified",
        enabled_features=tuple(verified.get("enabledFeatures") or ()),
    )
