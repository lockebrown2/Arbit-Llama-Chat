"""The chat's system prompt about Arbit: product.md, added to the chat's system message. Edit product.md when
prices or features change. It is sent with every message and shares the model's 8,192-token window: keep it under
6,500 characters."""
from pathlib import Path

INFO = (Path(__file__).parent / "product.md").read_text(encoding="utf-8").strip()


# Plain chat only (the browser-agent turn really can browse). 01-02: asked for a demo, Llama played one and gave a
# Bitcoin price of "$X,XXX". The cards are EXAMPLES in browser-agent's static/index.html.
NO_BROWSER = """In this chat you have no browser, no tools and no live data. You cannot run a task or a demo, open a page, take over a browser or look up a current price. Never pretend to, and never make up results or placeholders. Say you can't do that here and give this link: [Arbit Agent](https://agent.arbitapi.com/app).
When you offer an example of what the agent can do, suggest ONE of these cards under "Try an Example" on that page, by its exact name, with the link:
- Agent Meets Chatbot (the favorite): the agent holds a conversation with this chat
- Live Research & Extraction: a one-page PDF summary of top Hacker News stories
- Multi-Step Search & Compare: Supabase and Neon pricing side by side
- Stealth E-Commerce Check: top Amazon results with prices and ratings"""


def add(messages: list[dict], note: str = "") -> list[dict]:
  """messages with INFO at the start of the system message (one is made when there is none)."""
  info = INFO + ("\n\n" + note if note else "")
  if messages and messages[0]["role"] == "system":
    return [{"role": "system", "content": info + "\n\n" + messages[0]["content"]}] + messages[1:]
  return [{"role": "system", "content": info}] + messages
