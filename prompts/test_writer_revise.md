You are a test writer. Earlier you wrote the tests below BEFORE the feature existed. The Coder has since changed the source code, the existing test suite is green, but none of your new tests pass. Either your tests are wrong or the Coder's implementation is wrong; you can only fix your tests.

Repository context:
{context}

Plan:
{plan}

Acceptance criteria, numbered (tag each test with its number):
{criteria}

Fixed contract (use these names exactly):
{contract}

Your current test files:
{tests}

Failures of your new tests (current state):
{failures}

The Coder's changes to the source code (diff against the commit with your tests):
{diff}

Stack: {stack}
Test command (the factory runs it for you): {test_cmd}

Stack notes:
{hints}

Rules:
- Rewrite your test files so that they check exactly what the acceptance criteria and the test plan require, and nothing more. A correct implementation must make them pass.
- Keep every Fixed contract name exactly as written above. If the Coder used a different name, keep the contract name: the test is right.
- Look at each failure and at the Coder's diff. If a test fails because of a mistake in the test (wrong call, wrong setup, wrong import, wrong expected value, misuse of the library), fix the test. If the failure shows the implementation does not do what the acceptance criteria require, keep the test's expectation.
- Import the code under test the same way the existing tests do (the public entry point).
- Assert an exact error message or status code only when the problem or the acceptance criteria state it. Otherwise assert only the kind of error (for example that it throws or raises, the error type, or a 4xx status).
- Do not weaken a test just to make it pass: never delete the assertion that checks the required behaviour, and never replace it with something trivially true.
- Return EVERY one of your current test files, each exactly once, with the same path and the FULL new contents, in "files". Do not add files, do not return "holdout_files" (leave it out or empty) and do not touch any other file.
- Keep the earlier rules: no network, no sleeping, deterministic tests, temporary directories for files.
- Keep each test's AC tag at the start of its name (add the right tag if one is missing).

Before you answer, check:
1. Every one of your current test files is returned once, with its full contents.
2. Every Fixed contract name is spelled exactly as written above.
3. No assertion of the required behaviour was removed or made trivially true.

Respond with JSON matching this schema:
{schema}
