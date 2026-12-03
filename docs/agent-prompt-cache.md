# Prompt caching and long agent sessions

Gateway records provider-reported cached input tokens in the request details and key analytics. An upstream can use its own automatic cache with no gateway configuration. A browser answer-cache hit is reported separately. Agent requests skip browser answer replay when their client identifies itself or the request contains tools or tool history.

## Enable cache hints for a tested route

Each setting takes a comma-separated list of exact `provider:upstream_name` selectors. Keep an upstream in only one list. The selectors apply to the actual route, including retries and stand-ins.

- `SF_PROMPT_CACHE_OPENAI_ROUTES` enables OpenAI-style `prompt_cache_key` and explicit retention hints. The gateway scopes a supplied routing key to the gateway key, concrete model, and client. Provider cache behavior still depends on the upstream.
- `SF_PROMPT_CACHE_ANTHROPIC_ROUTES` enables Anthropic-style `cache_control` on Chat Completions-compatible routes that support it. Check system, message, and tool breakpoints on your specific upstream before enabling it.
- An empty list keeps the corresponding hints off. Test a cold request and a repeat on the same route and key. Cache counters are measured separately from the charge calculated at the current catalog tariff.

## Compact at the client

Set the context window to the actual limit of the selected model. Enable automatic compaction in OpenCode. For a custom Codex provider, set `model_providers.<id>.capabilities.remote_compaction = "unsupported"` to use local compaction. Claude Code can use the token-count endpoint and the Anthropic context-limit error to compact and resend.

The gateway accepts the client's text summaries and recent turns. Keep the current instructions, recent errors, and unfinished tool call/result pairs when compacting. Native opaque compaction items require their original provider and receive a clear error on the translated endpoints.

## Verify before rollout

Repeat the same task with a short and long history. Compare the first visible/interpretable output for streaming, total time, provider cache reads and writes, billed cost, and task completion. Record each attempt against the actual upstream route and check for repeated tool executions. Test cold and warm runs at the same effort and concurrency.

For a repeatable 16-turn transport test, run `python bench/agent-cache/run.py --model MODEL --route cache-off=BASE --route cache-on=BASE` with `SF_BENCH_API_KEY` set in the environment. Each BASE ends at the gateway's v1 base. Configure the two lanes before measuring and use the same concrete model and concurrency. The runner uses the three clients' wire protocols, a synthetic code-review history and a mocked tool result. Use the terminal benchmark runner separately for full CLI execution quality.

Send the same `X-SF-Session` for all turns of an agent conversation. When absent, a supplied `prompt_cache_key` can identify that session. Gateway scopes both to the authenticated key and requested model, and uses them for the existing weighted primary/alternate splits. Existing capability checks, quota limits and busy-browser spill still apply. A selected alternate that fails or is busy is skipped during its short cooldown.

On a gateway with request receipts, add `--receipts` to record the charged cost in micro-so‘m. The receipt lookup runs after the latency measurement.
