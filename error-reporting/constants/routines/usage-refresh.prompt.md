Copy the plan's weekly usage limit to the Systems Index. Work alone from start to finish, ask nobody anything, start no helper agents, and do nothing but the steps below.

1. Read {{FACTS}}. It is one JSON object.

2. Load the claude-artifacts db tools with one ToolSearch call (query "+claude-artifacts db", max_results 6). Call db_get on slug `9bc6f8ec-a3d2-4791-8134-e86e1a2a7ebb` at path `usage/latest` for its version. Then call db_write on that slug with one `set` op at path `usage/latest` whose data is exactly the object in step 1, every field and nothing else, passing the `ifVersion` db_get gave, or none when the document does not exist yet. If db_write refuses on a version conflict, db_get once more and write again.

3. Call db_get on `usage/latest` once more. Write what it returned to {{RESULT}} with the Write tool, as one JSON object: `{"document": <the document's data, exactly as db_get returned it, without version or metadata>}`. When the write or the read back could not be made, write `{"error": "<one plain sentence saying why>"}` there instead. A script compares this file with the figures, so never put in it what you meant to save, only what db_get returned.

4. Last of all, whatever happened, run `echo done > {{DONE}}` with Bash. The script that started you is waiting for it.
