"""Add company sign-in without replacing the installed edition or its policies."""

from dataclasses import replace

from app.api.endpoints import enterprise_login
from app.product.extension_api import get_db
from app.product.extensions import ProductExtension
from app.services.enterprise_identity import ensure_ad_binding_index


async def _init_directory() -> None:
    await ensure_ad_binding_index(get_db())


def with_enterprise_identity(extension: ProductExtension, *, enabled: bool) -> ProductExtension:
    # Both web clients require discovery even when native sign-in is in use.
    return replace(
        extension,
        routers=(enterprise_login.router, *extension.routers),
        startup=(_init_directory, *extension.startup) if enabled else extension.startup,
    )
