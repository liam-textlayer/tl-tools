- NEVER reference any other piece of code in comments or docstrings. A comment or docstring
  talks only about the code it documents.
- Never write a single-line `if` statement, in any language. Always use a braced/indented
  block, even for a one-statement body.
- Code comments are one line and say why, not what. If a comment needs more than a line,
  that means the code itself should be clearer.
- Never write "X, not Y" comments (e.g. "a pool size, not a timeout"). State what the thing
  is; don't narrate the rejected alternative.
- Never cite plan/doc section numbers (e.g. "§3", "P6") in code comments — those docs are
  ephemeral. Write the rationale in plain terms that stand on their own.
- Names and docstrings must be self-explanatory: precise names, no invented jargon, and every
  module/class/non-trivial function documents what it is and where it fits in the system.
- Write code that reads like the surrounding code: match its comment density, naming, and
  idiom.
- Comments and docstrings describe the code they annotate and nothing else. Do not describe
  other modules, other systems' behaviour, or how this code fits a wider design.
- Never record your debugging history: approaches you tried, endpoints that failed,
  alternatives you rejected. Write what the thing is, today.
- If the name and the types already say it, write nothing. If the name and the types don't
  already say it, then they probably should and you probably don't need to write a comment.
