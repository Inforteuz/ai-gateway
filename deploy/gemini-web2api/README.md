# Gemini web accounts behind the key pool

[gemini-web2api](https://github.com/ikhsan3adi/gemini-web2api) (MIT, Go) turns one signed-in Gemini web
account into an OpenAI-compatible endpoint. We run one container per account. The key pool
(`gemini-pool`) tries these accounts when every API key fails. It tries them first for models the keys
cannot serve (3.7/3.8-flash), and for any model name that starts with `web/`.

`rotate-cookies.patch` is our change on top of upstream commit 928bd42:

- `internal/gemini/rotate.go` calls `accounts.google.com/RotateCookies` every `cookie_rotate_min`
  minutes (default 10), the same call a signed-in browser makes. It writes the new
  `__Secure-1PSIDTS` / `SIDCC` values back to the cookie file atomically. A newer file dropped in
  meanwhile wins over the rotation.
- `GET /v1/account` needs the key. It reports whether the session still works and never returns
  cookie values.

## Build (on a Mac; the server's downloads are slow)

```sh
git clone https://github.com/ikhsan3adi/gemini-web2api && cd gemini-web2api
git checkout 928bd42 && git apply ../rotate-cookies.patch
CGO_ENABLED=0 GOOS=linux GOARCH=amd64 go build -ldflags="-s -w" -o gemini-web2api .
```

On the server, a `FROM scratch` image holds the binary and the host's `ca-certificates.crt`. Its
entrypoint is `/app/gemini-web2api --config /data/config.json`.

## One account

```text
~/gemini-web/accN/         chmod 700
  config.json              {"port": 8081, "cookie_file": "/data/cookie.json", "api_keys": ["<random>"],
                            "log_requests": false, "temporary_chats": true, "cookie_rotate_min": 10}
  cookie.json              Cookie-Editor JSON export, made by the owner in an Incognito window
```

```sh
docker run -d --name gemini-web-N --network ai-gateway_default --restart unless-stopped \
  --user 1000:1000 --memory 256m --cpus 0.5 -v ~/gemini-web/accN:/data gemini-web2api:<tag>
```

Then add `{"url": "http://gemini-web-N:8081/v1", "key": "<same random key>"}` to the pool's accounts
file (`/run/secrets/gemini_web`) and restart the pool.

## Alerts

The pool checks every account's `/v1/account` and shows the result on its `/health` page. The gateway
(`app/gemini_web_watch.py`) reads that page every 5 minutes. After two failed checks in a row it sends
the owner a Telegram message asking for a new cookie export. It sends another message when the account
works again.

## Rules

- Never read, print or commit `cookie.json` or `config.json`.
- Use accounts that hold nothing important. Automated use of Gemini web is against Google's terms, and
  Google may restrict or close an account.
