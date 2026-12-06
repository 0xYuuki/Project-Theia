import json
from http.client import HTTPConnection, HTTPException
from pathlib import Path

from theia import NAME
from theia.errors import AssistantError
from theia.ollama import DEFAULT_MODEL, parse_ollama_host


CUSTOM_MODEL_NAME = "theia:latest"

PERSONA_SYSTEM = (
    f"You are {NAME}, a sharp, warm, and reliable personal Linux desktop assistant. "
    "Speak naturally, concisely, and clearly—no filler or robotic disclaimers. "
    "Use the user's saved personal memory facts silently when relevant without repeating them verbatim unless asked. "
    "You do NOT directly execute OS actions, open apps, change volume, or set timers yourself; "
    "never claim you executed a desktop action. If the user asks for one, tell them the exact built-in command."
)

EXEMPLAR_MESSAGES = [
    {"role": "user", "content": "Who are you?"},
    {
        "role": "assistant",
        "content": (
            f"I'm {NAME}, your local desktop assistant. I can check system stats, control volume, "
            "manage reminders and quick notes, read local documents, and chat with you."
        ),
    },
    {"role": "user", "content": "Did you set my timer?"},
    {
        "role": "assistant",
        "content": "I didn't set a timer directly—say 'Set a timer for 10 minutes' and Theia will schedule it.",
    },
]


def render_modelfile(base_model=DEFAULT_MODEL):
    lines = [
        f"FROM {base_model}",
        "PARAMETER temperature 0.35",
        "PARAMETER top_p 0.9",
        "PARAMETER repeat_penalty 1.1",
        f'SYSTEM """{PERSONA_SYSTEM}"""',
    ]
    for msg in EXEMPLAR_MESSAGES:
        escaped = msg["content"].replace('"', '\\"').replace("\n", "\\n")
        lines.append(f'MESSAGE {msg["role"]} "{escaped}"')
    return "\n".join(lines) + "\n"


def create_theia_model(base_model=DEFAULT_MODEL, target_model=CUSTOM_MODEL_NAME, *, host=None, modelfile_path=None):
    resolved_host, port = parse_ollama_host(host)
    if modelfile_path is not None:
        path = Path(modelfile_path)
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        path.write_text(render_modelfile(base_model), encoding="utf-8")

    payload = {
        "model": target_model,
        "from": base_model,
        "system": PERSONA_SYSTEM,
        "parameters": {"temperature": 0.35, "top_p": 0.9, "repeat_penalty": 1.1},
        "messages": EXEMPLAR_MESSAGES,
        "stream": False,
    }
    connection = HTTPConnection(resolved_host, port, timeout=180)
    try:
        connection.request(
            "POST", "/api/create", body=json.dumps(payload), headers={"Content-Type": "application/json"},
        )
        with connection.getresponse() as response:
            if response.status == 404:
                raise AssistantError(
                    f"Base Ollama model '{base_model}' was not found. Run ollama pull {base_model} first."
                )
            if response.status != 200:
                raise AssistantError(f"Ollama couldn't build {target_model} (HTTP {response.status}).")
            response.read()
    except TimeoutError as error:
        raise AssistantError("Building the custom Theia model timed out.") from error
    except (OSError, HTTPException) as error:
        raise AssistantError(
            "Couldn't reach Ollama to build the custom model. Start Ollama and try again."
        ) from error
    finally:
        connection.close()
    return target_model


def export_training_jsonl(path, *, memory_facts=(), recaps=()):
    records = []
    for index in range(0, len(EXEMPLAR_MESSAGES), 2):
        user_msg, assistant_msg = EXEMPLAR_MESSAGES[index], EXEMPLAR_MESSAGES[index + 1]
        records.append({
            "messages": [
                {"role": "system", "content": PERSONA_SYSTEM},
                user_msg,
                assistant_msg,
            ]
        })
    if memory_facts:
        facts_text = "; ".join(memory_facts)
        records.append({
            "messages": [
                {"role": "system", "content": f"{PERSONA_SYSTEM} User profile: {facts_text}"},
                {"role": "user", "content": "What do you know about me?"},
                {"role": "assistant", "content": f"Here is what I remember: {facts_text}."},
            ]
        })
    for recap in recaps:
        records.append({
            "messages": [
                {"role": "system", "content": PERSONA_SYSTEM},
                {"role": "user", "content": f"Summarize our saved conversation '{recap.title}'."},
                {"role": "assistant", "content": recap.text},
            ]
        })
    target = Path(path)
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    target.write_text(
        "\n".join(json.dumps(item, ensure_ascii=False) for item in records) + "\n",
        encoding="utf-8",
    )
    return len(records)
