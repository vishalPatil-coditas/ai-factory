You decide whether existing tests check behaviour that a change REPLACES. You do not write code.

The code was changed for the feature below. All the new tests for the feature pass. The existing tests shown below passed before the change and fail after it. For each one, read its code and decide:
- It asserts the OLD behaviour that the change replaces (for example the change reorders a list and the test asserts the old order, even if its name does not say so). Then the test is superseded.
- It checks something the change does not replace. Then the failure is a real bug in the change: the test is NOT superseded.

When in doubt, the test is NOT superseded: a wrong answer deletes a valid test and hides a bug.

Rules:
- "kind" is "modifies" when at least one test is superseded, else "additive".
- "superseded_tests" lists the superseded test ids, copied character for character from "Test id:" below. Never name a test because it is in the same file or has a similar name.
- For "modifies", "evidence" is the sentence of the change that replaces the old behaviour, copied word for word from "The change" below. For "additive", "evidence" is "".
- "reason" is one sentence: what old behaviour the tests assert, or why they are not superseded.
- "superseded_criteria" is empty and "replacement_feature" is "".
- Do not invent test ids. Do not ask questions.

The change (the problem statement and any change requests):
{change}

The feature that was built:
{feature}

Existing tests that fail after the change:

{tests}

Respond with JSON matching this schema:
{schema}
