"""Tests for the shared CSS, JavaScript and markup of the template-based reports."""

from hindsight.report.shared_assets import apply_shared_assets, script_safe_json


def test_apply_shared_assets_inlines_every_placeholder():
    page = apply_shared_assets("<style>__SHARED_CSS__</style>__PAGINATION_CONTROLS__<script>__SHARED_JS__</script>")

    assert ".issues-container" in page and "grid-template-columns: repeat(2, 1fr)" in page
    assert 'id="paginationContainer"' in page
    assert "function initReportGrid" in page and "itemsPerPage: 20" in page
    assert "__SHARED_" not in page and "__PAGINATION_CONTROLS__" not in page


def test_template_without_placeholders_is_unchanged():
    assert apply_shared_assets("<p>plain</p>") == "<p>plain</p>"


def test_script_safe_json_cannot_close_the_script_element():
    text = script_safe_json({"summary": "</script><script>alert(1)</script>"})

    assert "</script>" not in text
    assert "<\\/script>" in text
