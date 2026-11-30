"""
Reads prompt files from `hindsight/core/prompts/` and expands their include lines.

A prompt file can include a shared block with a line of this form:

    <!-- include: shared/<name>.md -->

The loader replaces the whole line with the text of the named file. Paths are
relative to this directory. An included file can include other files.

This module imports only the standard library, so every prompt loader can use
it without an import cycle.
"""

import re
from pathlib import Path

PROMPTS_DIR = Path(__file__).resolve().parent

_INCLUDE_LINE = re.compile(r"^[ \t]*<!--\s*include:\s*(\S+?)\s*-->[ \t]*$", re.MULTILINE)
_MAX_INCLUDE_DEPTH = 5
_PLACEHOLDER = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")


def read_prompt_file(filename: str) -> str:
    """
    Return the text of a prompt file, with its include lines expanded.

    Args:
        filename: Path of the prompt file, relative to `hindsight/core/prompts/`.

    Raises:
        FileNotFoundError: The file, or a file it includes, does not exist.
        ValueError: An include points outside the prompts directory, or the
            includes nest deeper than `_MAX_INCLUDE_DEPTH`.
    """
    return _read_with_includes(filename, depth=0)


def render_prompt_file(filename: str, **values: object) -> str:
    """
    Return a prompt file with its `{name}` placeholders filled from `values`.

    Only placeholders of the form `{identifier}` are replaced, so JSON examples
    and other braces in the prompt text stay as they are.

    Raises:
        KeyError: The file has a placeholder with no value in `values`.
        ValueError: `values` has a key that the file does not use.
    """
    return fill_placeholders(read_prompt_file(filename), values)


def fill_placeholders(template: str, values: dict[str, object]) -> str:
    """Fill the `{identifier}` placeholders of `template` strictly (see `render_prompt_file`)."""
    used: set[str] = set()

    def replace(match: re.Match[str]) -> str:
        name = match.group(1)
        if name not in values:
            raise KeyError(f"Prompt placeholder {{{name}}} has no value")
        used.add(name)
        return str(values[name])

    result = _PLACEHOLDER.sub(replace, template)
    unused = set(values) - used
    if unused:
        raise ValueError(f"Prompt values not used by the template: {sorted(unused)}")
    return result


def _read_with_includes(filename: str, depth: int) -> str:
    if depth > _MAX_INCLUDE_DEPTH:
        raise ValueError(f"Prompt includes nest deeper than {_MAX_INCLUDE_DEPTH} levels at {filename}")

    path = (PROMPTS_DIR / filename).resolve()
    if PROMPTS_DIR not in path.parents:
        raise ValueError(f"Prompt file is outside {PROMPTS_DIR}: {filename}")

    text = path.read_text(encoding="utf-8")
    return _INCLUDE_LINE.sub(
        lambda match: _read_with_includes(match.group(1), depth + 1).rstrip("\n"),
        text,
    )
