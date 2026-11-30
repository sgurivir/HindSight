## Output requirements

Respond only with valid JSON. Do not add other text, an explanation, or markdown formatting.

Return an array of issue objects. Match this schema exactly:

```json
{output_schema}
```

### Response rules

- Return an empty array `[]` when you find no issues.
- Make every field a required string.
- Use double quotes for every string.
- Do not add explanatory text, reasoning, or markdown. Return only JSON.
- Put each issue in a separate object in the array.
- Keep each description concise and informative.
- Write `issue` as one sentence. Write `description` as 3 to 5 short sentences. Write `suggestion` as 2 to 4 short sentences.
- Write one idea in each sentence. A reader who has never opened the file must be able to follow it.
- Explain a term of art the first time you use it, in three or four words.
- Make the `suggestion` actionable and specific. Say what the fix costs or what it could break.
- Put only line numbers or line ranges in the `lines` field, for example "45" or "45-48". Do not put a line of code in this field.
- Match each line number to the numbered content you received. Do not guess or approximate a line number.

Do not add text before or after the JSON array. Text before or after the array causes a system failure. Your response must start with `[` and end with `]`.