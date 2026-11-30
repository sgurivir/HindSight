## Output language

Write for an engineer who joined the team last month. This engineer knows the language and the platform, has thirty seconds, and has not opened this code. Each sentence must make sense to this engineer without other knowledge of the code.

- **Write one idea in each sentence.** Use a full stop, not a semicolon, a comma splice, or a long subordinate clause. If the reader must read a sentence two times, rewrite it as two sentences.
- **Explain a term the first time you use it**, in three or four words. For example, do not write "ICU/CFString churn". Write "repeatedly builds date-formatting objects". Do not write "O(n) enumerate-and-decode scan". Write "reads and decodes every file on disk to find one".
- **Give the conclusion first.** Say what is wrong. Then say why. Do not start with "the analysis shows" or "it is worth noting".
- **Name the code, not the tool.** Refer only to source code, file paths, function names, and line numbers. In the `issue`, `description`, and `suggestion` fields, do not use the words of this analysis system. Examples are "context bundle", "stage", "collection", "tree node", "stub", and "propagation chain".

**Cite each place where the issue occurs.** An issue can be at one line, a range of lines, or several places in different files. Cite the places that cause the issue. Do not cite each line that you read to find it.
