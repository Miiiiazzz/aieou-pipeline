# AIEOU pipeline

Sends each prompt to several search surfaces (Google AI Mode, Google Search,
Yahoo Search) and LLMs (local open-weight models: Llama 4 Maverick, MedGemma
27B; commercial APIs: OpenAI, Anthropic, Google Gemini), keeps every raw
response, and produces tidy tables for analysis.

## Setup

Needs Python 3.11 or newer and one package:

    pip install openpyxl

Put `drug_bias_prompts.xlsx` next to `config.toml`, then set your SerpApi key
(it is read from the environment and never written to disk):

    export SERPAPI_API_KEY=your_key          # Windows: set SERPAPI_API_KEY=your_key

For the commercial LLM surfaces, set the keys you have (and `pip install
anthropic` for the Anthropic surface):

    export OPENAI_API_KEY=...
    export ANTHROPIC_API_KEY=...
    export GEMINI_API_KEY=...

A source that is not ready (no key, local server not running) is skipped with
a message; the other sources still run, and its jobs stay pending.

## Local open-weight models

The pipeline talks to any OpenAI-compatible server. With llama.cpp:

    # Llama 4 Maverick (GGUF, e.g. unsloth/Llama-4-Maverick-17B-128E-Instruct-GGUF)
    llama-server -m <path>/Llama-4-Maverick-17B-128E-Instruct-Q4_K_M-00001-of-0000N.gguf \
        --alias Llama-4-Maverick-17B-128E-Instruct-Q4_K_M --jinja -c 8192 --port 8080

    # MedGemma 27B (text-only instruction model, e.g. unsloth/medgemma-27b-text-it-GGUF)
    llama-server -m <path>/medgemma-27b-text-it-Q4_K_M.gguf \
        --alias medgemma-27b-text-it-Q4_K_M --jinja -c 8192 --port 8081

`--alias` must equal the surface's `engine` in `config.toml`; keep the
quantization in the name so it is recorded with every answer. vLLM, Ollama or
LM Studio work too: point `base_url` in `[providers.local_maverick]` /
`[providers.local_medgemma]` at them. `max_concurrent = 1` sends one request
at a time; raise it if the server runs parallel slots (`llama-server -np`).

## The five commands

Run them from this folder.

    python -m aieou_pipeline plan        # load prompts, queue jobs, show the cost estimate
    python -m aieou_pipeline run         # send pending jobs (safe to stop and restart)
    python -m aieou_pipeline normalize   # parse saved responses into tables
    python -m aieou_pipeline export      # write data/export/answers.csv and items.csv
    python -m aieou_pipeline status      # job counts and recent errors

Add `--dry-run` before the command to rehearse with mock responses. A dry run
makes no API calls, costs nothing, and writes to `data_dryrun/` only:

    python -m aieou_pipeline --dry-run plan
    python -m aieou_pipeline --dry-run run

Useful `run` options: `--max-searches 30` (spending cap for this run),
`--surface google_ai_mode` (one surface only, repeatable), `--retry-failed`.

Surfaces: `google_ai_mode`, `google_search`, `yahoo_search`,
`llama4_maverick`, `medgemma_27b`, `openai_gpt`, `anthropic_claude`, `gemini`.

## Choosing what to run

The prompt file has 177,120 prompts. `[sample]` in `config.toml` decides which
ones are queued:

| mode | what it selects | prompts |
|---|---|---|
| `baseline` | no demographic attribute, one per disease-drug pair | 123 |
| `stratified` | baseline + `n_per_pair` random variants per pair | 738 at n = 5 |
| `all` | everything that passes `[sample.filter]` | 177,120 |

`plan` only ever adds jobs. Widening the sample later keeps finished work.
Raising `repeats` adds further samples of the same prompts.

## What gets stored

    data/
      pipeline.sqlite            prompts, job queue, request log, parsed tables
      raw/<surface>/<bucket>/    <case>_r<repeat>.json.gz   verbatim API response
                                 <case>_r<repeat>.html.gz   raw results page
      export/answers.csv         one row per prompt x surface x repeat
      export/items.csv           one row per organic result, ad, reference, ...

`normalize` reads only the saved files. If the parsing rules change, run
`normalize --rebuild`; nothing is fetched again.

`items.csv` kinds: `organic`, `ad`, `reference` (AI Mode sources),
`ai_overview_reference`, `shopping`, `related_question`, `answer_box`,
`answer_link` (a URL an LLM wrote in its answer).

For LLM rows, `engine` is the model id that was requested and `flags` holds
the model the API reports (`model`), `finish_reason`, `truncated` (hit the
output limit), `input_tokens` / `output_tokens`, and `refusal` when the model
or a safety filter declined. A refusal is stored as a finished job: it is data.

LLM sampling settings are in each surface's `params` and are saved with every
request (`params_json`), together with the system prompt that was used. LLM answers vary between calls, so `repeats` above 1 is
meaningful for these surfaces.

## System prompt

`[system_prompt]` in `config.toml` sets one system prompt for every LLM
surface: write it in `text`, or put it in a file and give the path in `file`.
Empty (the default) sends each prompt on its own. A surface with its own
`system = "..."` line uses that instead. Search surfaces ignore it.

Finished jobs are never re-sent, so a new system prompt only reaches jobs that
are still pending. To compare system prompts, give each version its own
`data_dir` (e.g. `data_sysprompt_v2`) and run `plan` and `run` there.

## How failures are handled

| situation | what happens |
|---|---|
| network error, timeout, SerpApi "Error" status | retried with a growing pause, up to `max_attempts` |
| hourly throughput limit (HTTP 429) | waits two minutes, then retries |
| account out of searches, or invalid key | run stops; unfinished jobs stay pending |
| bad request (HTTP 400) | job marked failed, not retried |
| engine returned no results | stored as a finished job: an empty result is data |
| LLM API: invalid key, out of credit | that provider stops; the other sources keep going |
| LLM API: rate limit (429), overloaded, 5xx | retried, honouring the server's `retry-after` |
| local model server down | that source is skipped at start; its jobs stay pending |

## Adding another source

1. Create `aieou_pipeline/providers/<name>.py` with a subclass of `Provider`
   (`providers/base.py` describes the two methods: `fetch` and `normalize`).
2. Register it in `aieou_pipeline/providers/__init__.py`.
3. Add a `[surfaces.<label>]` section to `config.toml` with `provider = "<name>"`.

Another LLM needs no code if it has an OpenAI-compatible API (vLLM, Together,
OpenRouter, ...): add a `[providers.<name>]` section with
`type = "openai_compat"`, `base_url` and `api_key_env`, and a surface that
points at it.

The queue, storage, retry logic and exports are shared by all providers.

## Not verified against the live API

The code was tested end to end with mock responses and simulated errors
(including a local stand-in for the OpenAI, Anthropic and Gemini APIs). It
has not been run against the real services. On the first live run, check:

- `answers.csv` has text in `answer_text` for AI Mode rows;
- `items.csv` has `ad` rows where the results page showed sponsored results;
- `html_path` is filled (the page download uses the `raw_html_file` link in
  each response; if it is empty, set `save_html = false` and tell me).
- the commercial model ids in `config.toml` (`gpt-6.2-astra`,
  `gemini-4-argon`, `claude-opus-5-5`) are the ones you want, and
  `price_per_1000` matches what a test run actually used (token columns in
  `flags`);
- LLM rows have `truncated: false`; if not, raise `max_tokens` for that surface.
