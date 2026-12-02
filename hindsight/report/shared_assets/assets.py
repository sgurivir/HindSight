"""
Loads the shared CSS, JavaScript and pagination markup of the template-based
Hindsight reports and inlines them into a report template.

A template uses these placeholders:

    __SHARED_CSS__           inside <style>   report_base.css
    __SHARED_JS__            inside <script>  report_grid.js (before the report's own script)
    __PAGINATION_CONTROLS__  in the filter bar pagination_controls.html
    __BRAND_NAME__           anywhere         branding.BRAND_NAME

Apply the shared assets before the report-specific placeholders, so a report's
data can never be mistaken for a shared-asset placeholder.
"""

import json
import os
from typing import Any

from ..branding import BRAND_NAME

_ASSETS_DIR = os.path.dirname(os.path.abspath(__file__))

_PLACEHOLDER_FILES = {
    "__SHARED_CSS__": "report_base.css",
    "__SHARED_JS__": "report_grid.js",
    "__PAGINATION_CONTROLS__": "pagination_controls.html",
}


def _read_asset(file_name: str) -> str:
    with open(os.path.join(_ASSETS_DIR, file_name), "r", encoding="utf-8") as f:
        return f.read()


def apply_shared_assets(template: str) -> str:
    """Return `template` with every shared-asset placeholder replaced by its file content and the brand name filled in."""
    for placeholder, file_name in _PLACEHOLDER_FILES.items():
        if placeholder in template:
            template = template.replace(placeholder, _read_asset(file_name))
    return template.replace("__BRAND_NAME__", BRAND_NAME)


def script_safe_json(data: Any) -> str:
    """JSON for embedding in a <script> element: `</` cannot close the element."""
    return json.dumps(data, indent=2).replace("</", "<\\/")
