from __future__ import annotations

import re

from rest_framework.schemas.openapi import AutoSchema


class NoInflectionAutoSchema(AutoSchema):
    """AutoSchema that avoids the optional `inflection` dependency.

    DRF's default OpenAPI operationId generation asserts that `inflection` is
    installed. For this interview project we keep dependencies minimal and
    generate stable operationIds ourselves.
    """

    _non_identifier = re.compile(r"[^a-zA-Z0-9_]+")

    def get_operation_id(self, path: str, method: str) -> str:
        method_part = method.lower()
        path_part = path.strip("/") or "root"
        path_part = path_part.replace("/", "_").replace("-", "_")
        path_part = self._non_identifier.sub("_", path_part)
        path_part = path_part.strip("_")
        return f"{method_part}_{path_part}"
