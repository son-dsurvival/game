# AI client

`ai_client.py` calls a hosted or local OpenAI-compatible model using `.env` settings. It accepts an instruction prompt and a user prompt, and appends every successful or failed call to `logs/ai_calls.json`.

## Install

```bash
pip install -r requirements.txt
```

## Configure

Copy `.env.example` settings into `.env` and choose one provider. The existing project settings (`API_KEY`, `BASE_URL`, and `DEEPSEEK_MODEL`) are also supported.

Hosted DeepSeek:

```env
AI_PROVIDER=deepseek
AI_MODEL=deepseek-flash
AI_API_KEY=your-key
AI_BASE_URL=https://api.deepseek.com
```

Local Ollama:

```env
AI_PROVIDER=ollama
AI_MODEL=llama3.1
AI_BASE_URL=http://localhost:11434/v1
```

Local LM Studio:

```env
AI_PROVIDER=lmstudio
AI_MODEL=local-model
AI_BASE_URL=http://localhost:1234/v1
```

Local servers do not need an API key. The model must already be installed and the server must be running.

## Command line

```bash
python ai_client.py \
  --instruction "You are a helpful game assistant." \
  --prompt "Describe the next event."
```

## Python usage

```python
from ai_client import call_model

answer = call_model(
    instruction_prompt="You are a helpful game assistant.",
    user_prompt="Describe the next event.",
)
print(answer)
```

An optional per-call `model`, `temperature`, or `max_tokens` can be passed. The log stores the prompts, provider, base URL, model, response or error, timestamp, and duration. It never stores the API key.
