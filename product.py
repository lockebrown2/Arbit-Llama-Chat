"""The chat's system prompt about Arbit: product.md, added to the chat's system message. Edit product.md when
prices or features change. It is sent with every message and shares the model's 8,192-token window: keep it under
6,500 characters."""
from pathlib import Path

INFO = (Path(__file__).parent / "product.md").read_text(encoding="utf-8").strip()


def add(messages: list[dict]) -> list[dict]:
  """messages with INFO at the start of the system message (one is made when there is none)."""
  if messages and messages[0]["role"] == "system":
    return [{"role": "system", "content": INFO + "\n\n" + messages[0]["content"]}] + messages[1:]
  return [{"role": "system", "content": INFO}] + messages
