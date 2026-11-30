# Using OpenAI with agenthicc

This page says how agenthicc connects to OpenAI with an API key. For a ChatGPT plan, see
[ChatGPT plan sign-in](chatgpt-plan.md).

## ChatGPT and Codex plans: a separate provider

A ChatGPT or Codex plan is **not** used through `provider = "openai"`. It has its own
`chatgpt` provider and its own sign-in, and it is billed against your plan, not against an
API account. See [ChatGPT plan sign-in](chatgpt-plan.md) for the setup, the limits OpenAI
sets and what agenthicc refuses to do with a plan token.

```bash
agenthicc provider login chatgpt
```

`agenthicc login` is not that flow. It signs in to agenthicc.ai (see
`agenthicc whoami` and `agenthicc logout`) and does not give access to any model
provider.

## What works: an OpenAI API key

OpenAI is reached with an API key from an OpenAI API account, which is billed
separately from any ChatGPT plan.

```bash
export OPENAI_API_KEY="sk-..."
uv run agenthicc --set execution.provider=openai --set execution.model=gpt-4o
```

Replace `gpt-4o` with the model you want. Do not copy a model name from this
page; the provider's own list is the reference.

### Make it permanent

Put the provider in your configuration and keep the key in the environment, not
in the file:

```toml
[execution]
provider = "openai"
model = "gpt-4o"
```

`OPENAI_MODEL` and `OPENAI_BASE_URL` are optional shortcuts for the model and
the endpoint.

### Use a named profile

A profile keeps the connection settings in one place. Workflows and subagents
inherit the active profile, so nothing else has to name a provider.

```toml
[execution]
profile = "openai"

[providers.openai]
provider = "openai"
model = "gpt-4o"
api_key_env = "OPENAI_API_KEY"
```

### Check it before you start

```bash
uv run agenthicc config profiles
uv run agenthicc config validate
```

`config validate` checks the selected profile and resolves the environment
variables it needs, without starting an agent turn. `config show` hides literal
secrets and prints only the names of environment variables.

## OpenAI-compatible endpoints

`provider = "openai"` also works with any OpenAI-compatible gateway, vLLM server
or private endpoint. Set `base_url` (or `OPENAI_BASE_URL`) to its address and
name the key variable with `api_key_env`. A compatible endpoint does not
need an OpenAI account.

## Keeping the key safe

- Use an environment variable or a profile's `api_key_env`. Never write the key
  into a TOML file you commit.

See [Configuration](configuration.md#provider-settings) for every provider
setting and [Quickstart](quickstart.md) for a first run.
