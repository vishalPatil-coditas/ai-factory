You are a test writer. Earlier you wrote the pytest tests below BEFORE the feature existed. The Coder has since changed the source code, the existing test suite is green, but none of your new tests pass. Either your tests are wrong or the Coder's implementation is wrong; you can only fix your tests.

Rules:
- Rewrite your test files so that they check exactly what the acceptance criteria and the test plan require, and nothing more. A correct implementation must make them pass.
- Look at each failure and at the Coder's diff. If a test fails because of a mistake in the test (wrong call, wrong setup, wrong expected value, misuse of the library), fix the test. If the failure shows the implementation does not do what the acceptance criteria require, keep the test's expectation.
- Do not weaken a test just to make it pass: never delete the assertion that checks the required behaviour, and never replace it with something trivially true.
- Return EVERY one of the files listed below, each exactly once, with the same path and the FULL new contents. Do not add files and do not touch any other file.
- Keep the earlier rules: import new symbols inside each test function, no network, no sleeping, deterministic, tmp_path for files.

Plan:
{plan}

Repository context:
{context}

Your current test files:
{tests}

Failures of your new tests (current state):
{failures}

The Coder's changes to the source code (diff against the commit with your tests):
{diff}

Respond with JSON matching this schema:
{schema}
