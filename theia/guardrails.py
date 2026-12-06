import re
import time
from dataclasses import dataclass


JSON_FENCE = re.compile(r"^\s*```(?:json)?\s*([\s\S]*?)\s*```\s*$", re.IGNORECASE)

ACTION_CLAIM = re.compile(
    r"\b(?:i(?:'ve|’ve| have)|i just)\s+"
    r"(?:set|scheduled|created|opened|launched|muted|unmuted|adjusted|changed|deleted|cancelled|canceled|cleared|saved)\s+"
    r"(?:a |the |your )?(?:timer|reminder|volume|audio|note|notes|firefox|terminal|calculator|files|editor|settings)\b",
    re.IGNORECASE,
)

HALLUCINATION_CORRECTION = (
    "I didn't execute a desktop action for that. "
    "Try a direct command like 'set a timer for 10 minutes', 'remind me in 10 minutes to ...', "
    "'set volume to 50%', or 'open firefox'."
)


def strip_json_fences(content):
    if not isinstance(content, str):
        return content
    if match := JSON_FENCE.fullmatch(content):
        return match[1].strip()
    return content


def guard_action_hallucination(reply_text):
    if isinstance(reply_text, str) and ACTION_CLAIM.search(reply_text):
        return HALLUCINATION_CORRECTION
    return reply_text


@dataclass
class PendingConfirmation:
    action: str = ""
    expires: float = 0.0

    def request(self, action, prompt, *, now=None):
        now = time.time() if now is None else now
        self.action = action
        self.expires = now + 60
        return prompt

    def consume(self, command, *, now=None):
        now = time.time() if now is None else now
        if not self.action or self.expires <= now:
            self.action = ""
            return None
        lower = command.casefold().rstrip(".!? ")
        if lower in {"confirm", "yes", "yes please", "do it", "go ahead", "proceed"}:
            action = self.action
            self.action = ""
            return ("confirmed", action)
        if lower in {"cancel", "cancel that", "no", "never mind", "nevermind", "stop"}:
            action = self.action
            self.action = ""
            return ("cancelled", action)
        return None

    def clear(self):
        self.action = ""
        self.expires = 0.0
