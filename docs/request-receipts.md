# Request receipts

For a retryable chat or image operation, reuse one `Idempotency-Key` header value across retries of the exact same HTTP request body. Gateway accepts one execution per authenticated API key for 24 hours. A concurrent or later duplicate returns HTTP 409 with the original `X-Request-Id` and a `Location` pointing to its receipt. Reusing the operation key with a different request also returns HTTP 409.

Read the receipt with the same API key. It shows in-progress, succeeded, failed or interrupted, and includes recorded tokens and charged cost in micro-so‘m on terminal requests. The gateway stores operation and payload digests and the receipt. Tool calls and model output remain out of the receipt. The receipt does not reattach a disconnected chat stream. Inspect terminal status before starting a new operation with a new key.

Apply the forward database migration before starting the new API build.

Playground image jobs use a separate account-owned queue for creation and edits. A submitted job survives browser refresh. Its upload reference is cleared on completion or failure. Result files are saved in the existing account media history. The worker uses the viewer's Playground key and the ordinary model billing and rate limits.
