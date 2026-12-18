#!/usr/bin/env python3
"""Claude Code Stop hook. Reads the hook JSON from stdin, extracts the
conversation text from the session transcript, and asks Astra (via
OpenRouter) to review the assistant's latest reply.

Prints a `block` decision carrying Astra's objections when Astra answers
REVISE, and prints nothing on APPROVE. Every failure prints a
`systemMessage` saying the review was skipped and exits 0, so the hook never
blocks or fails the session."""

import json
import os
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path


OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"
OPENROUTER_KEY_ENV = "OPENROUTER_API_KEY"
ASTRA_MODEL = "openai/gpt-6.3-astra"
REQUEST_TIMEOUT_SECONDS = 120
MAX_CONTEXT_CHARS = 40_000

SIDECAR_SESSION_ENV = "SIDECAR_SESSION_ID"
SIDECAR_OFF_MARKER_DIR = Path.home() / ".cache" / "sidecar"

REVIEW_PROMPT_PATH = (
    Path(__file__).resolve().parent.parent / "system-prompts" / "astra-review.md"
)


class ReviewSkipped(Exception):
    """Raised when the review cannot or should not run; the message is shown
    to the user."""


def skip(reason):
    print(json.dumps({"systemMessage": f"Astra review skipped: {reason}"}))
    sys.exit(0)


def text_blocks(content):
    if isinstance(content, str):
        return [content]
    if not isinstance(content, list):
        return []
    return [
        block.get("text", "")
        for block in content
        if isinstance(block, dict) and block.get("type") == "text"
    ]


def read_conversation(transcript_path):
    """Return (messages, last_assistant_model). Each message is a
    (role, text) pair covering user-typed text and assistant text blocks.
    Consecutive assistant entries are merged into one message."""
    messages = []
    last_assistant_model = None
    with open(transcript_path, encoding="utf-8") as transcript:
        for line in transcript:
            line = line.strip()
            if not line:
                continue
            entry = json.loads(line)
            role = entry.get("type")
            if role not in ("user", "assistant"):
                continue
            if entry.get("isSidechain") or entry.get("isMeta"):
                continue
            message = entry.get("message")
            if not isinstance(message, dict):
                continue
            texts = [
                text.strip()
                for text in text_blocks(message.get("content"))
                if text.strip()
                and not text.lstrip().startswith("<system-reminder>")
            ]
            if role == "assistant":
                model = message.get("model")
                if model and model != "<synthetic>":
                    last_assistant_model = model
            if not texts:
                continue
            text = "\n\n".join(texts)
            if role == "assistant" and messages and messages[-1][0] == "assistant":
                messages[-1] = ("assistant", messages[-1][1] + "\n\n" + text)
            else:
                messages.append((role, text))
    return messages, last_assistant_model


def split_reply_and_context(messages, hook_reply=None):
    """Return (context, reply). Without a hook-supplied reply, the reply is the
    trailing assistant message of the transcript. With one, trailing assistant
    messages (the current turn's possibly partial copy of it) are dropped from
    the transcript. Everything before the reply is context, newest kept within
    the character cap."""
    if hook_reply is not None:
        reply = hook_reply
        while messages and messages[-1][0] == "assistant":
            messages = messages[:-1]
        earlier = messages
    else:
        if not messages or messages[-1][0] != "assistant":
            raise ReviewSkipped("no assistant reply found in the transcript")
        reply = messages[-1][1]
        earlier = messages[:-1]
    kept = []
    used = 0
    for role, text in reversed(earlier):
        block = f"[{role}]\n{text}"
        if used + len(block) > MAX_CONTEXT_CHARS:
            remaining = MAX_CONTEXT_CHARS - used
            if remaining > 200:
                kept.append(f"[{role}]\n...{text[-(remaining - len(role) - 6):]}")
            break
        kept.append(block)
        used += len(block)
    kept.reverse()
    return "\n\n".join(kept), reply


def ask_astra(review_prompt, context, reply):
    api_key = os.environ.get(OPENROUTER_KEY_ENV)
    if not api_key:
        raise ReviewSkipped(f"{OPENROUTER_KEY_ENV} is not set")
    user_message = (
        "## Conversation so far (oldest first)\n\n"
        f"{context}\n\n"
        "## Reply under review (the assistant's latest answer)\n\n"
        f"{reply}"
    )
    body = json.dumps({
        "model": ASTRA_MODEL,
        "messages": [
            {"role": "system", "content": review_prompt},
            {"role": "user", "content": user_message},
        ],
    }).encode()
    request = urllib.request.Request(
        OPENROUTER_URL,
        data=body,
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT_SECONDS) as response:
            payload = json.load(response)
    except urllib.error.HTTPError as error:
        raise ReviewSkipped(f"OpenRouter returned HTTP {error.code}")
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        raise ReviewSkipped(f"OpenRouter request failed ({error})")
    try:
        answer = payload["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError):
        raise ReviewSkipped("OpenRouter response had no answer")
    if not isinstance(answer, str) or not answer.strip():
        raise ReviewSkipped("Astra's answer was empty")
    return answer.strip()


def build_revision_request(answer):
    objections = re.sub(r"^\W*\w+\W*", "", answer, count=1).strip()
    return (
        "The reviewer (Astra) asked for a revision of your reply. The "
        "feedback:\n\n"
        f"{objections}\n\n"
        "Address each point by reworking your answer, or by explaining why "
        "you disagree. Verify any claims Astra makes about the code before "
        "adopting them. In your reply, say briefly that Astra objected, what "
        "Astra said, and what you did about it."
    )


def review_switched_off():
    """True when the session's marker file says the review is turned off.
    Any error while checking counts as not switched off."""
    try:
        session_id = os.environ.get(SIDECAR_SESSION_ENV)
        if not session_id:
            return False
        return (SIDECAR_OFF_MARKER_DIR / f"off-{session_id}").exists()
    except Exception:
        return False


def review(hook_input):
    if hook_input.get("stop_hook_active"):
        return None
    if review_switched_off():
        return None
    hook_reply = hook_input.get("last_assistant_message")
    if not isinstance(hook_reply, str) or not hook_reply.strip():
        hook_reply = None
    transcript_path = hook_input.get("transcript_path")
    messages, model = [], None
    try:
        if not transcript_path:
            raise ValueError("hook input had no transcript path")
        messages, model = read_conversation(transcript_path)
    except (OSError, ValueError) as error:
        if hook_reply is None:
            raise ReviewSkipped(f"could not read the transcript ({error})")
    model = hook_input.get("model") or model
    if not isinstance(model, str) or "opus" not in model.lower():
        raise ReviewSkipped(f"this reply was not written by Opus ({model})")
    context, reply = split_reply_and_context(messages, hook_reply)
    try:
        review_prompt = REVIEW_PROMPT_PATH.read_text().strip()
    except OSError as error:
        raise ReviewSkipped(f"could not read the review prompt ({error})")
    answer = ask_astra(review_prompt, context, reply)
    verdict = re.match(r"\W*(\w+)", answer)
    word = verdict.group(1).upper() if verdict else ""
    if word == "APPROVE":
        return None
    if word == "REVISE":
        return {"decision": "block", "reason": build_revision_request(answer)}
    raise ReviewSkipped("Astra's answer began with neither APPROVE nor REVISE")


def main():
    try:
        hook_input = json.load(sys.stdin)
        if not isinstance(hook_input, dict):
            raise ValueError("not an object")
    except ValueError:
        skip("hook input was not valid JSON")
    try:
        result = review(hook_input)
    except ReviewSkipped as skipped:
        skip(str(skipped))
    except Exception as error:
        skip(f"unexpected error ({type(error).__name__}: {error})")
    if result is not None:
        print(json.dumps(result))


if __name__ == "__main__":
    main()
