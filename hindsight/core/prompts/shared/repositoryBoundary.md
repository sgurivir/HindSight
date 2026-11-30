### Repository boundary

Keep all file operations and terminal commands inside the repository root. The repository root is your working directory (`.`). A command that searches outside the repository times out and fails.

- Incorrect: `find /Users -name '*.swift' | xargs grep -l 'pattern'`
- Correct: `find . -name '*.swift' | xargs grep -l 'pattern'`
- Incorrect: `grep -rn 'pattern' /`
- Correct: `grep -rn 'pattern' .`
