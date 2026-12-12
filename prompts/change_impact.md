You decide whether a change to a software project only ADDS behaviour or MODIFIES behaviour that existing tests already check. You do not write code.

A change "modifies" existing behaviour only when, after the change, an existing test would be WRONG: it asserts the old behaviour that the change replaces (for example the change says "the discount is now 15%" and an existing test asserts a 10% discount). New functions, new options, new endpoints or extra cases are "additive", even when they touch the same code. When in doubt, answer "additive": a wrong "modifies" deletes valid tests.

Rules:
- "kind" is "additive", "modifies", "already_satisfied" or "stale_premise".
- For "modifies":
  - "superseded_criteria" lists the earlier acceptance criteria (copied from the list below) that are no longer true after the change.
  - "superseded_tests" lists the test ids (copied character for character from the list below) whose assertions encode the old behaviour. Name only tests that would fail BECAUSE of the change. Never name a test only because it is in the same file or feature.
  - "replacement_feature" is the id of the planned feature (from "Planned features for this change") that builds the new behaviour.
- For "additive": "superseded_criteria" and "superseded_tests" are empty and "replacement_feature" is "".
- For "modifies", "evidence" is the sentence of the change that replaces the old behaviour, copied word for word from "The change" below. If no sentence of the change says the old behaviour is replaced, the answer is "additive". For "additive", "evidence" is "".
- "reason" is one sentence that says what old behaviour is replaced, or why the change is additive.

Two more answers compare the change with the source code under "Relevant source files" (when it shows any):
- "already_satisfied": the source ALREADY does everything the change asks for, so there is nothing to build (for example the change asks for the order A, B, C and the source already lists A, B, C).
- "stale_premise": the change describes how the code works NOW, and the source shows something different (for example the change says "the order is A, C, B" but the source lists A, B, C). Use it only when that description is wrong, not when the change simply asks for something new.
- For both, "repo_evidence" lists one to three {{"path", "snippet"}}: "path" is a file shown under "Relevant source files", and "snippet" is at least one full line copied character for character from that file that proves it. For "stale_premise", "problem_quote" is the change's sentence about how the code works now, copied word for word. "superseded_criteria" and "superseded_tests" are empty.
- For "additive" and "modifies", "problem_quote" is "" and "repo_evidence" is empty.
- When in doubt, answer "additive". If no source file is shown, never answer "already_satisfied" or "stale_premise".
- Do not invent test ids. Do not ask questions.

The change:
{change}

Planned features for this change:
{planned}

Earlier features and their acceptance criteria:
{criteria}

Relevant source files:
{sources}

Existing test ids (from the last test run), grouped by the feature that wrote them:
{tests}

Respond with JSON matching this schema:
{schema}
