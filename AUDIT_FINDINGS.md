# AI Collections security and cost audit

Baseline revision was ef2b104 on origin/main. Audit and fixes ran locally on the audit/security-cost branch with isolated PostgreSQL and fake upstream transports.

| Severity | Total | Fixed | Open |
| --- | ---: | ---: | ---: |
| Critical | 0 | 0 | 0 |
| High | 8 | 8 | 0 |
| Medium | 13 | 9 | 4 |
| Low | 3 | 1 | 2 |

## Largest money risks

1. **Settlement could exceed admission.** A 1 UZS hold on a 2 UZS wallet could debit 5 UZS and leave −3 UZS. Settlement now preserves the hold ceiling and competing holds, records measured tokens and marks capped charges. An empty completion releases its hold with zero charge.
2. **Healthy traffic could spend the last-resort balance.** A caller could request a hidden row directly or trigger verification through the same prepaid source. The direct route is blocked, the gate counts distinct failures, and verification skips the prepaid source while its reserve is active.
3. **FX refresh could erase one side of a tariff.** In the regression, refreshing a model with a USD input reference zeroed its 50,000 UZS manual output tariff per million tokens. Repricing now preserves the manual side.

## Operator follow-through

- Apply the schema migration before starting this release. Update the console and API together because the Telegram widget now sends its assertion through a POST to the same callback path.
- Run **python -m app.cli provision-fable --reprice** to install the approved tariffs for the two configured aliases. New entries start disabled. The command preserves existing routing and activation and updates prices only for the expected aliases.
- Keep the last-resort credential dedicated. Continuing verification alongside it requires a distinct credential and separate verification routing.
- Review open findings against production settings and traffic before changing limits or retention. This audit used repository defaults.

## High findings

| ID | Area | Scenario and impact | Resolution |
| --- | --- | --- | --- |
| H01 | Cost | Callers could request a hidden backup or last-resort ID directly. A fallback hop could substitute the reserve's tariff for the selected model's tariff. | **Fixed.** Block direct reserve access, preserve the requested ID and tariff across both fallback hops and count distinct failed requests in the gate. See [gateway](backend/app/gateway.py#L591), [gate](backend/app/capacity.py#L221), [regressions](backend/tests/test_last_resort.py). |
| H02 | Cost | Usage above the hold could overdraw a wallet. Multiple candidates and tool schemas could exceed the budget. An empty successful response or usage-only failed SSE could still charge. | **Fixed.** Include tool schemas in the hold, reject multiple text candidates, reserve image output, validate responses and cap charges. See [settlement](backend/app/billing.py#L271), [completion validation](backend/app/gateway.py#L1326), [regressions](backend/tests/test_gateway_billing.py). |
| H03 | Security | An unverified signup could create a key before the email owner linked Google. Existing password and sessions were revoked, while that key could still debit the recovered account. | **Fixed.** Revoke keys in the linking transaction. Recheck password and session state while issuing a session or creating a key. See [linking](backend/app/oauth.py#L246), [regression](backend/tests/test_oauth_login.py). |
| H04 | Security | Native media could point to an HTTPS address on a private network. The gateway fetched the address and returned its bytes. An invalid video task ID could alter the polling path. | **Fixed.** Validate URLs and task IDs. Pin a checked public address, verify TLS, reject redirects and cap downloads. See [media downloads](backend/app/ext_media.py#L105), [regressions](backend/tests/test_ext_media.py). |
| H05 | Cost | A healthy verified request could start up to three verifier calls using the endpoint and credential of the prepaid reserve. | **Fixed.** Suppress verification on this source while a prepaid chat reserve is configured. Return the draft under the existing unverified pricing policy and record the reason. See [verification](backend/app/gateway.py#L1186), [regression](backend/tests/test_models_refine.py). |
| H06 | Security | A signed Telegram callback URL could log in the wrong browser on navigation and could be replayed within the freshness window. It also carried the assertion in the query string. | **Fixed.** Keep the assertion in a CSRF-protected POST body and consume it once in the login transaction. See [callback](backend/app/routes_auth.py#L373), [regressions](backend/tests/test_oauth_login.py). |
| H07 | Cost | FX refresh could zero a manual tariff if the other side used a USD reference price. Very small positive reference tariffs could round down to zero. | **Fixed.** Preserve manual pricing separately on each side and retain small positive prices without changing the configured percentage. See [FX](backend/app/fx.py#L81), [regressions](backend/tests/test_fx.py). |
| H08 | Cost | Concurrent password or social signups could read the same pre-registration account count and each qualify for the same IP bonus. Two simultaneous signups with a 10,000 UZS bonus could issue 20,000 UZS. | **Fixed.** Check limits and post the credit in the account creation transaction. Password hashing runs before the write lock. The regression asserts exactly one bonus. See [registration](backend/app/routes_auth.py#L168), [credit](backend/app/common.py#L131), [regression](backend/tests/test_referral.py). |

## Medium findings

| ID | Area | Scenario and impact | Resolution |
| --- | --- | --- | --- |
| M01 | Security | Upstream HTTP and SSE error bodies could carry arbitrary diagnostics or codes, and response extensions could expose internal metadata. | **Fixed.** Map safe messages and protocol codes, validate interpolation and keep supported response metadata. See [errors](backend/app/gateway.py#L341), [responses](backend/app/gateway.py#L1022). |
| M02 | Cost | A response could settle after the hold swept and another request used the monthly allowance. A 5 UZS key limit could have 4 UZS late spend and another 4 UZS pending. | **Fixed.** Recheck key headroom after expiry. The regression holds 4 UZS and caps late settlement at 1 UZS. See [settlement](backend/app/billing.py#L308), [regression](backend/tests/test_reservations.py). |
| M03 | Security | Setting a reserve ID as listed could expose it via public status and benchmark pages or trigger hourly paid probes. | **Fixed.** Exclude reserve IDs independently of the listing flag and verify the configured standby's route. See [status](backend/app/cluster_watch.py#L284), [probes](backend/app/model_probe.py#L37). |
| M04 | Security | A stand-in could use its own identity prompt while the response envelope named the requested model. | **Fixed.** Carry the requested identity through standby routes. Subsequent requests try the original route again. Fakes verify routing and prompt composition. Free-form model text can still vary. See [routing](backend/app/gateway.py#L744), [composition](backend/cluster/compose.py#L205), [regression](backend/tests/test_last_resort.py). |
| M05 | Cost | Rate limits are process-local. Two equally loaded workers can turn the 30 RPM key default into 60 RPM and the eight-login-failures-per-email window into 16 failures. Database admission remains shared. | **Open.** Use a shared limiter before replica rollout. Checked Compose defaults to one API worker. See [limiter](backend/app/ratelimit.py#L8), [configuration](backend/app/config.py#L63), [login](backend/app/routes_auth.py#L93). |
| M06 | Cost | During genuine failures one customer can reach the default three-failure gate and keep using the reserve. There is no independent spend budget for this source. | **Open.** A pool budget and per-account limit need a reset policy and approved amounts. See [gate](backend/app/capacity.py#L221). |
| M07 | Security | When configured external coverage serves a failed private model, disclosure in the response arrives after the prompt has been sent. | **Fixed.** Both model catalogs disclose possible third-party processing before an outage. The model detail and Playground show the disclosure in Uzbek, English and Russian. See [local coverage](backend/app/capacity.py#L201). |
| M08 | Cost | Each monitored worker probes every enabled, listed paid target hourly. Two workers with 10 targets can send 480 requests per day before user traffic. | **Fixed.** Workers claim an hourly round through a shared database timestamp. A restart or another worker cannot run the same round within the window. See [probes](backend/app/model_probe.py#L50). |
| M09 | Security | Remote image URLs can expose the source's address and make clients contact a third-party host. Native media already returns bytes from the gateway. | **Open.** Determine the required URL modes before moving remote outputs behind a bounded gateway proxy. See [image settlement](backend/app/gateway.py#L1361), [Markdown](frontend/src/components/Markdown.jsx#L48). |
| M10 | Cost | Usage and ledger history accumulate. Indexes aid reports, while storage grows and each API process has its own connection pool. | **Open.** Define retention and aggregation before archiving financial records. See [indexes](backend/app/schema.sql#L145), [pool](backend/app/db.py#L403). |
| M11 | Security | Password-reset validation takes a one-use token in the URL query. Default access log formats may retain the query while the token is still valid. | **Fixed.** New links carry the token in the fragment, and validity checks use a CSRF-protected POST body. The reset transaction rechecks account state and token expiry. Google linking revokes outstanding reset tokens. See [reset check](backend/app/routes_auth.py#L284). |
| M12 | Cost | Native image generation allows up to four output images at up to 64 MiB each. Four maximum-sized results can require more than 341 MiB for base64 alone. | **Fixed.** The 64 MiB budget applies to the entire native image batch. The next download receives only the remaining budget. The regression confirms that a rejected batch releases its hold. See [media limits](backend/app/ext_media.py#L35). |
| M13 | Security | A concurrent reader could cache old settings after an operator changed them, briefly restoring outdated routing or access decisions. | **Fixed.** Tag snapshots with a generation and invalidate it after setting writes. The regression pauses a read across a concurrent write. See [settings cache](backend/app/db.py#L497), [regression](backend/tests/test_audit_regressions.py). |

## Low findings

| ID | Area | Scenario and impact | Resolution |
| --- | --- | --- | --- |
| L01 | Security | Authenticated key reveal is owner-scoped and no-store. A revoked key can still be decrypted if an encrypted copy exists, with no dedicated limit or reveal event. | **Fixed.** Revoked keys return 404. Reveal attempts are rate-limited and successful lookups log only user ID, key ID and whether key material was returned. See [key reveal](backend/app/routes_account.py#L367). |
| L02 | Security | Avatar headers and sizes are checked, while the pixel count of a valid image is unconstrained before client decoding. | **Open.** Validate avatar dimensions and pixel count. See [avatar](backend/app/avatar.py#L41). |
| L03 | Security | Passwordless accounts can fail faster than an unknown email's dummy scrypt check, and signup returns an explicit duplicate-email error. | **Open.** Passwordless and unknown-email attempts now both run scrypt. Signup still distinguishes an already registered address. See [password checks](backend/app/routes_auth.py#L94). |

## Verification and remaining scope

Local PostgreSQL baseline was 1,071 passed and 2 skipped. The final backend suite returned **1,088 passed and 2 skipped**. The follow-up suite returned **1,100 passed and 2 skipped**. The frontend production build passed for both revisions. The branch diff had no credential-shaped literals or additions of the prohibited UI terms. Network identifier matches were reserved example domains in test fakes.

- **API and billing.** Exercised chat and SSE, model discovery, Anthropic Messages, OpenAI Responses, tools, reasoning, search routing, attachments, image generation and editing, video jobs and error paths. Tests cover concurrent holds, settlement, disconnects, top-up and referral idempotence, and two-hop fallback. The gateway has at most three primary hops, with at most one extra non-streaming call on each applicable local hop. Verification can add three calls for an eligible draft. Internal routes can try multiple workers and repair tool or format output within time budgets, so their actual request count depends on worker configuration. Prompt enhancement can add two paid pool calls and one local call. Benchmarks cap each task at five gateway attempts. See [fallback](backend/app/gateway.py#L404), [balancer](backend/cluster/balancer.py#L340), [verification](backend/app/refine.py#L275), [enhancement](backend/app/prompt_boost.py#L75), [benchmarks](backend/app/benchmark_run.py#L25).
- **Account and admin.** Reviewed scrypt, 256-bit random sessions and keys, hashed key lookup, encrypted owner reveal, session revocation and cookies, Google state/PKCE/nonce, Telegram signatures and webhook authentication, password reset, captcha and role checks. Reviewed ownership across retry receipts, avatars, payments and referrals. The administrative screen bridge checks origin, admin session and a user-bound single-use ticket before connecting to a configured destination. See [security](backend/app/security.py#L16), [receipts](backend/app/routes_playground.py#L92), [payments](backend/app/topups.py#L14), [instances](backend/app/routes_instances.py#L190).
- **Infrastructure.** Reviewed parameterized queries, static path containment, escaped Markdown and bundled SVG, no-store portal responses, CORS without credentialed access, append-only financial records, CLI import/export and integrity checks, and the read-only non-root API container. The npm audit and Python audits of resolved production and development requirements found zero known vulnerabilities. Container base-image packages were reviewed by configuration only. See [grants](backend/app/db.py#L374), [static serving](backend/app/main.py#L226), [API image](docker/api/Dockerfile).
- **Fable.** Both entries are platform aliases. Fakes tested the selected route, public ID, prompt identity, provisioning and fixed pricing. Per million tokens, 5.1 costs 80,118 UZS input and 400,590 UZS output. 5.2 costs 64,094 UZS input and 320,472 UZS output. These fixed UZS prices use the standard reference rates divided by 1.5 at the 28 November 2026 CBU rate of 12,017.70 UZS/USD, rounded down to whole so‘m. See [standard reference pricing](https://platform.claude.com/docs/en/about-claude/pricing) and [CBU exchange rates](https://cbu.uz/en/arkhiv-kursov-valyut/).

## Vision verification

The catalog previously reported vision as unavailable on the configured direct text-model routes. The signed-in Playground also accepted only string message bodies. The API and portal catalog now expose image input for the Claude, GPT, Grok and Gemini routes. The Playground sends a bounded inline image and retains it only in browser memory. Image requests skip text-only fallbacks.

A small synthetic image was correctly classified by a representative live model in each of the four families. Local tests exercised formatting, forwarding, billing and fallback. A Playwright test checked file selection, the outgoing payload, the streamed answer and local-storage exclusion.

## Production release

The API and cluster are running revision **c0c160e**. The release applied schema version 16, preserved the existing Compose configuration, and retained a database dump, the previous application images and the affected source files for rollback. Public health, catalog and Playground returned HTTP 200. Anonymous model API access returned the expected HTTP 401. The production ledger check found zero invariant violations.

The live catalog reports image input for 12 Claude models, 13 GPT models, 1 Grok model and 5 Gemini models. Both Fable tariffs were verified in the database. The 5.1 route returned HTTP 402 in the live smoke check, and the 5.2 route was absent from the configured catalog. The two aliases are disabled pending working upstreams.
