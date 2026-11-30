# Prompt Style Guide

This guide applies to every LLM prompt in `hindsight/core/prompts/`. Prompts use ASD-STE100 Simplified Technical English (STE).

## Files

- Each prompt is a Markdown file in `hindsight/core/prompts/`. Do not put prompt text in Python code (CLAUDE.md rule 10).
- Load prompts with `read_prompt_file()` from `hindsight/core/prompts/prompt_files.py`.
- Text that more than one prompt needs is in `hindsight/core/prompts/shared/`. Include it with a line of this form, alone on its line:

  ```
  <!-- include: shared/knowledgeStore.md -->
  ```

- Put text that applies to one stage only in the prompt file, after the include line.
- When you change a prompt that has a fallback in `fallback_prompts.py`, change the fallback to agree.

## Shared blocks

| File | Content |
| --- | --- |
| `shared/repositoryBoundary.md` | Keep commands inside the repository root |
| `shared/toolCallFormat.md` | The JSON tool-call format. Each prompt adds its own examples |
| `shared/knowledgeStore.md` | How to use `lookup_knowledge` and `store_knowledge` |
| `shared/outputLanguage.md` | How to write the `issue`, `description`, and `suggestion` text |
| `shared/memorySafety.md` | Memory-safety assumptions and the issue types not to report |
| `shared/cachingBan.md` | Do not suggest caching (code, trace, and spindump analysis; not perf) |

## STE rules

1. Write instructions as commands (imperative verb first): "Read the file." Not "The file should be read."
2. Write one instruction in each sentence.
3. Keep instruction sentences to 20 words or fewer. Keep descriptive sentences to 25 words or fewer.
4. Use the active voice.
5. Write no more than six sentences in a paragraph. Write one topic in each paragraph.
6. Use a numbered list for steps in sequence. Use a bulleted list for items with no sequence.
7. Write a warning as a command first, then the reason: "Do not search outside the repository. A search outside the repository times out."
8. Do not use emphasis words: CRITICAL, MANDATORY, MUST, ABSOLUTE, NON-NEGOTIABLE, NEVER (in capitals), and emoji such as ⛔ 🚫 🔥 ⚠️ ❌ ✅. A plain command is clear without them. Use bold only for a short label at the start of a list item.
9. Say each rule one time in a prompt. Do not repeat a rule at the end as a "reminder".
10. Use words with one meaning. Use the approved word in the table below.
11. Do not use contractions ("do not", not "don't").
12. Do not use "please".
13. Use "you" for the model. Use "the reader" or "the engineer" for the person who reads the output.

### Approved words

| Use | Do not use |
| --- | --- |
| use | leverage, utilize |
| make sure | ensure |
| do | perform |
| find | identify, locate |
| show | indicate, demonstrate |
| start | initiate |
| large | significant, substantial |
| help | facilitate |
| get | obtain, retrieve |
| analyze | analyse |

## Glossary

Use one term for each concept.

| Term | Meaning | Do not use for this concept |
| --- | --- | --- |
| issue | A problem that the model reports. Matches the JSON key `issue`. | bug, defect, finding |
| function | A function or a method. | method (except in a code identifier) |
| reject / keep | The result of a filter or challenger prompt. | filter out, drop, mark irrelevant, invalid |
| stall | A thread that waits (blocks) while it must do work. | hang, hitch, block |
| hitch | The pause that the user sees. | stall |
| callstack | One sampled stack of function frames from a trace or spindump. | trace (when you mean one stack) |
| knowledge store | The project-wide store that `lookup_knowledge` and `store_knowledge` use. | cache, KB |

US English spelling: "analyze", "behavior", "color", "canceled".

## Do not change

A style change must not change these items:

- JSON keys and the structure of JSON examples.
- Category and severity values, such as `logicBug`, `performance`, `memoryManagement`, `critical`, `high`.
- Placeholders that Python fills in: `{json_content}`, `{output_schema}`, `{context_section}`, `{issue_details_json}`, `{file_path}`, `{line_number}`, `{relative_path}`.
- The marker `// Code to ANALYZE`, which `prompt_builder.py` searches for.
- Tool names: `readFile`, `getFileContentByLines`, `checkFileSize`, `runTerminalCmd`, `list_files`, `inspectDirectoryHierarchy`, `getImplementation`, `getSummaryOfFile`, `lookup_knowledge`, `store_knowledge`.
- Required output boundaries, such as "start with `[`" and "end with `]`".
- The title on line 1 of `directoryAnalysis.md` and `fileSummaryPrompt.md`. Their loaders remove line 1.

## Check a change

1. Run the tests: `.venv/bin/python -m pytest hindsight/tests`. `test_prompt_files.py` loads every prompt and checks that each include expands.
2. Tests cannot show model quality. Run the analyzer on a reference repository before and after the change, and compare the issues.
