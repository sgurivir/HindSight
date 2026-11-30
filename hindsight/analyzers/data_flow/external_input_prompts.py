"""
External Input Prompts - loads and fills the Step 4 prompt templates.

The prompt text lives in `hindsight/core/prompts/data_flow/externalInput*.md`.
"""

from typing import Dict, List

from ...core.prompts.prompt_files import read_prompt_file


def batch_system_prompt() -> str:
    return read_prompt_file("data_flow/externalInputBatchSystem.md")


def batch_user_prompt(batch: List[Dict[str, str]]) -> str:
    """
    Args:
        batch: List of dicts with keys: id, function_name, body
    """
    function_template = read_prompt_file("data_flow/externalInputBatchFunction.md")
    # The body is filled in last so text inside it is never treated as a placeholder.
    functions = "".join(
        function_template
        .replace("{id}", item["id"])
        .replace("{function_name}", item["function_name"])
        .replace("{body}", item["body"])
        for item in batch
    )
    return read_prompt_file("data_flow/externalInputBatchUser.md").replace("{functions}", functions)


def single_system_prompt(tool_descriptions: str) -> str:
    return read_prompt_file("data_flow/externalInputSingleSystem.md").replace(
        "{tool_descriptions}", tool_descriptions
    )


def single_user_prompt(function_name: str) -> str:
    return read_prompt_file("data_flow/externalInputSingleUser.md").replace("{function_name}", function_name)


def final_answer_prompt() -> str:
    return read_prompt_file("data_flow/externalInputFinalAnswer.md")
