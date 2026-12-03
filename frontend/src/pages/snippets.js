// Code samples for the docs and landing page. `base` is the API origin (without /v1), `key` is the API key,
// `model` is the model name, `t` translates the prompt and the comment (identity when the caller has no i18n).
// The prompt goes inside single quotes in the curl sample: its translations must not contain an apostrophe.
export function snippets(base, key, model, t = (s) => s) {
  const prompt = t('Salom! Bir jumlada tanishtir.')
  return [
    {
      name: 'curl',
      code: `curl ${base}/v1/chat/completions \\
  -H "Authorization: Bearer ${key}" \\
  -H "Content-Type: application/json" \\
  -d '{
    "model": "${model}",
    "messages": [{"role": "user", "content": "${prompt}"}]
  }'`,
    },
    {
      name: 'Python',
      code: `from openai import OpenAI

client = OpenAI(base_url="${base}/v1", api_key="${key}")

resp = client.chat.completions.create(
    model="${model}",
    messages=[{"role": "user", "content": "${prompt}"}],
)
print(resp.choices[0].message.content)
print(resp.usage)  # ${t('kirish va chiqish tokenlari')}`,
    },
    {
      name: 'JavaScript',
      code: `import OpenAI from "openai";

const client = new OpenAI({ baseURL: "${base}/v1", apiKey: "${key}" });

const resp = await client.chat.completions.create({
  model: "${model}",
  messages: [{ role: "user", content: "${prompt}" }],
});
console.log(resp.choices[0].message.content);`,
    },
  ]
}
