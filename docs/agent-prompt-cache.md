# Prompt caching and long agent sessions

Gateway records provider-reported cached input tokens in the request details and key analytics. An upstream can use its own automatic cache with no gateway configuration. A browser answer-cache hit is reported separately. Agent requests skip browser answer replay when their client identifies itself or the request contains tools or tool history.

## Enable cache hints for a tested route

Each setting takes a comma-separated list of exact `provider:upstream_name` selectors. Keep an upstream in only one list. The selectors apply to the actual route, including retries and stand-ins.

- `SF_PROMPT_CACHE_OPENAI_ROUTES` enables OpenAI-style `prompt_cache_key` and explicit retention hints. For long agent turns the gateway can derive a key from the session. Cache keys are scoped to the gateway key, concrete model, and client.
- `SF_PROMPT_CACHE_ANTHROPIC_ROUTES` enables Anthropic-style `cache_control` on Chat Completions-compatible routes that support it. With a sufficiently long agent prefix and no client breakpoints, the gateway marks the initial system or tool prefix for ephemeral caching.
- An empty list keeps the corresponding hints off. Test a cold request and a repeat on the same route and key. Cache counters are measured separately from the charge calculated at the current catalog tariff.

## Agent reasoning and output limits

Agent requests that choose `high` keep it on Claude routes. Supported Claude agent routes have a 64,000-token output ceiling. GPT 5/6 and Kimi Code agent routes have a 32,768-token ceiling. An omitted Responses output limit can use the regular ceiling if the higher hold exceeds the wallet, key limit, or daily quota.

## Compact at the client

Set the context window to the actual limit of the selected model. Enable automatic compaction in OpenCode. For a custom Codex provider, set `model_providers.<id>.capabilities.remote_compaction = "unsupported"` to use local compaction. Claude Code can use the token-count endpoint and the Anthropic context-limit error to compact and resend.

The gateway accepts the client's text summaries and recent turns. Keep the current instructions, recent errors, and unfinished tool call/result pairs when compacting. Native opaque compaction items require their original provider and receive a clear error on the translated endpoints.

## Verify before rollout

Repeat the same task with a short and long history. Compare the first visible/interpretable output for streaming, total time, provider cache reads and writes, billed cost, and task completion. Record each attempt against the actual upstream route and check for repeated tool executions. Test cold and warm runs at the same effort and concurrency.

For a repeatable 16-turn transport test, run `python bench/agent-cache/run.py --model MODEL --route cache-off=BASE --route cache-on=BASE` with `SF_BENCH_API_KEY` set in the environment. Each BASE ends at the gateway's v1 base. Configure the two lanes before measuring and use the same concrete model and concurrency. The runner uses the three clients' wire protocols, a synthetic code-review history and a mocked tool result. Use the terminal benchmark runner separately for full CLI execution quality.

Send the same `X-SF-Session` for all turns of an agent conversation. The gateway can also use a supplied `prompt_cache_key`, a known CLI session header, or a fingerprint of the leading instructions and first turn. The authenticated key and requested model scope the existing weighted route choice. A selected alternate that fails or is busy is skipped during its cooldown.

On a gateway with request receipts, add `--receipts` to record the charged cost in micro-so‘m. The receipt lookup runs after the latency measurement.
