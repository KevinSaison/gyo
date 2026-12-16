# Runs excluded from the results

These files are kept on purpose. None of them is used in the numbers of the README or the post.

| File | Why it is excluded |
| --- | --- |
| `v0-20261212-184843`, `v0-20261212-190743`, `v0-20261212-203516` | Development smoke tests of Dec 12, made while the tools were still being fixed (code read at the latest commit, request limit too low). |
| `v1-20261213-070017`, `v2-20261213-071050` | First v1 and v2 attempts of Dec 13: the GitHub token was rejected, so `search_issues` returned 401 as plain text and the agent guessed instead of searching. The benchmark now refuses to start if the token is rejected. |
| `v1-20261213-120119` | Short v1 run made to investigate the 401 problem. |

The valid runs are in the parent folder:

- `v0-20261213-212249.jsonl` (v0, gpt-oss-120b)
- `v1-20261213-205249.jsonl` (v1, gpt-oss-120b)
- `v2-20261213-210447.jsonl` (v2, gpt-oss-120b, the final agent)
- `v2-20261214-082602.jsonl` (v2, Qwen3-235B)
