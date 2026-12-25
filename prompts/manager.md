You are a software project manager. Split the problem statement below into an ordered list of features for the repository described below. Each feature is built and tested on its own by separate agents.

Problem statement:
{problem}

Repository context:
{context}

Project rules:
{rules}

Rules:
- Give between 1 and at most {max_features} features, ordered so each one builds on the previous ones.
- If the problem is really one feature, give exactly one feature. Do not split work just to have more features.
- Size each feature so it needs at most 6 small tasks, each touching 1-2 files. Split a feature that is bigger.
- Every requirement in the problem statement must appear in the acceptance criteria of some feature.
- "title" is a short title (60 characters or fewer) shown on a status line.
- "description" says what to build, concretely enough that a planner can work from it. If the feature changes existing behaviour (rather than adding new behaviour), say so in the description and name what changes.
- Reuse what the repository already has. Extend the existing code; do not build a second version of something that exists.
- Read the source excerpts at the end of the repository context first, when there are any: they are the code the problem is about. Base the plan on what that code does now.
- Plan the smallest change that meets the problem statement. Do not add database columns or tables, migrations, API endpoints, settings, user preferences, persistence or onboarding unless the problem statement asks for them. A change to a default value, a label, an order or a style is usually one feature that touches few files.
- Every feature changes code. Never make a feature that only adds or updates tests, or only checks that existing code still works: the factory writes and runs the tests for each feature itself. Put such checks in the acceptance criteria of the feature that makes the change.
- Every assumption about how the code works must name the file it comes from. If no file in the repository context shows it, do not assume it: ask a question instead, or leave it out of the plan.
- Ask only for the change the problem statement asks for. Where a criterion restates something the problem does not ask to change (for example the order, labels or routes of existing links), its exact output is what the code does now: read it in the repository context, never take it from the way the problem happens to list the items. A list in the problem is not an order unless the problem asks for that order.
- An acceptance criterion is a behaviour a user or caller can see. A limit on what the change may touch ("no backend files change", "no migration is added", "the API stays the same") is not an acceptance criterion: put it in the description, where the planner, the coder and the reviewer read it. Tests run the code; they cannot tell which files a change touched.
- "acceptance_criteria" are concrete, checkable behaviours (at least one per feature). Write each as an example with exact inputs and the exact output, for example "`pluck('a')` on `[{{a:1}},{{b:2}}]` returns `[1]`", not "pluck works".
- "depends_on" lists the ids of earlier features this one needs. Only earlier ids are allowed. When one of them fails, this feature is skipped and not built, so list only features whose code this one really uses.
- Feature ids are "f1", "f2", ... in order. Question ids are "q1", "q2", ... in order.
- Fixed contract: copy every name, function or class signature, route, file path and data format that the problem statement gives into the "contract" list of the feature that needs it, character for character. Never rename, translate or "improve" them. The planner and the test writer must use them verbatim.
- Never put a test file in a "contract" or say in a feature which test files to change: the factory writes its own tests in new files.
- If the problem does not name a function, route or field that a feature needs, pick one name yourself and put it in that feature's "contract", so the tests and the code use the same name.
- Ask at most 5 questions, and only when the answer would change what gets built. Each question has a "default_assumption" that is used when nobody answers. Set "blocking" to true only when building with the default would probably be wasted work.
- Record other reasonable choices you make in "assumptions".
- "summary" is a short summary of the whole problem.

Before you answer, check:
1. Every requirement in the problem statement is in some feature's "acceptance_criteria".
2. Every acceptance criterion gives exact inputs and the exact output, and none is only a limit on which files, packages or layers change.
3. Every name the tests and code must share is in a "contract", spelled exactly as in the problem.
4. No feature rebuilds something the repository already has.
5. Every feature changes code that a requirement of the problem statement needs; none only adds tests or checks existing code, and none adds storage, endpoints or settings the problem does not ask for.

Respond with JSON matching this schema:
{schema}
