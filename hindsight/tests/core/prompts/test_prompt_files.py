"""Tests for hindsight/core/prompts/prompt_files.py."""

import pytest

from hindsight.core.prompts import prompt_files
from hindsight.core.prompts.prompt_files import fill_placeholders, read_prompt_file, render_prompt_file


@pytest.fixture
def prompts_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(prompt_files, "PROMPTS_DIR", tmp_path.resolve())
    (tmp_path / "shared").mkdir()
    return tmp_path


def test_reads_file_without_includes(prompts_dir):
    (prompts_dir / "plain.md").write_text("Line one.\nLine two.\n", encoding="utf-8")

    assert read_prompt_file("plain.md") == "Line one.\nLine two.\n"


def test_replaces_include_line_with_file_text(prompts_dir):
    (prompts_dir / "shared" / "block.md").write_text("Shared text.\n", encoding="utf-8")
    (prompts_dir / "main.md").write_text(
        "Before.\n<!-- include: shared/block.md -->\nAfter.\n", encoding="utf-8"
    )

    assert read_prompt_file("main.md") == "Before.\nShared text.\nAfter.\n"


def test_expands_nested_includes(prompts_dir):
    (prompts_dir / "shared" / "inner.md").write_text("Inner.", encoding="utf-8")
    (prompts_dir / "shared" / "outer.md").write_text(
        "Outer.\n<!-- include: shared/inner.md -->", encoding="utf-8"
    )
    (prompts_dir / "main.md").write_text("<!-- include: shared/outer.md -->\n", encoding="utf-8")

    assert read_prompt_file("main.md") == "Outer.\nInner.\n"


def test_leaves_include_text_inside_a_line_unchanged(prompts_dir):
    text = "See `<!-- include: shared/block.md -->` for the syntax.\n"
    (prompts_dir / "main.md").write_text(text, encoding="utf-8")

    assert read_prompt_file("main.md") == text


def test_missing_include_raises_file_not_found(prompts_dir):
    (prompts_dir / "main.md").write_text("<!-- include: shared/missing.md -->\n", encoding="utf-8")

    with pytest.raises(FileNotFoundError):
        read_prompt_file("main.md")


def test_include_outside_prompts_dir_raises(prompts_dir):
    (prompts_dir / "main.md").write_text("<!-- include: ../secret.md -->\n", encoding="utf-8")

    with pytest.raises(ValueError):
        read_prompt_file("main.md")


def test_include_cycle_raises(prompts_dir):
    (prompts_dir / "shared" / "a.md").write_text("<!-- include: shared/a.md -->\n", encoding="utf-8")

    with pytest.raises(ValueError):
        read_prompt_file("shared/a.md")


def test_every_real_prompt_file_loads_and_has_no_unexpanded_include():
    real_dir = prompt_files.PROMPTS_DIR
    prompt_names = sorted(p.name for p in real_dir.glob("*.md"))
    assert prompt_names, "no prompt files found"

    for name in prompt_names:
        text = read_prompt_file(name)
        assert text.strip(), f"{name} is empty"
        assert "<!-- include:" not in text, f"{name} has an include that did not expand"


def test_render_fills_placeholders_and_keeps_json_braces(prompts_dir):
    (prompts_dir / "main.md").write_text('Analyze {function_name}. Return {"ok": true}.\n', encoding="utf-8")

    assert render_prompt_file("main.md", function_name="foo") == 'Analyze foo. Return {"ok": true}.\n'


def test_render_missing_value_raises_key_error(prompts_dir):
    (prompts_dir / "main.md").write_text("Analyze {function_name}.\n", encoding="utf-8")

    with pytest.raises(KeyError):
        render_prompt_file("main.md")


def test_render_unused_value_raises_value_error(prompts_dir):
    (prompts_dir / "main.md").write_text("Analyze {function_name}.\n", encoding="utf-8")

    with pytest.raises(ValueError):
        render_prompt_file("main.md", function_name="foo", extra="bar")


def test_fill_placeholders_does_not_expand_values():
    assert fill_placeholders("{a}", {"a": "{b}"}) == "{b}"
