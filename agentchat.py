"""An Arbit Chat turn that can use the Arbit browser agent (the page's Browser agent toggle).

Each user turn goes to the chat model with two tools described in the system prompt (the gateway has no native tool
calling, so the model answers with one JSON object to call one). A plain answer streams back as text. A
run_browser_task call starts an agent task (Standard datacenter browser) with the user's own key, streams its steps, and when it ends the model turns
the result into one or two spoken sentences. Anything that buys, pays, submits or sends needs a yes from the user
first: the server asks, whatever the model decided.

The reply is NDJSON, one event per line:
  {"type": "text", "text": "..."}                          words to show and read aloud
  {"type": "agent_start", "id", "goal", "session_id"}      a browser task started
  {"type": "agent_step", "step", "note", "url", "title"}    it moved on
  {"type": "agent_end", "id", "status", "steps", "credits_used", "session_id", "links", "files"}
  {"type": "context", "content": "..."}                     what the page keeps in the conversation for this turn
  {"type": "error", "message": "..."}
"""
import asyncio
import json
import os
import re
import time

import httpx

import product

AGENT_MAX_STEPS = int(os.environ.get("AGENT_MAX_STEPS") or 25)
AGENT_MAX_SECONDS = int(os.environ.get("AGENT_MAX_SECONDS") or 420)
RESULT_CHARS = 4000

SYSTEM = """You are Llama, the voice of Arbit Agent. You talk with the user and hand web work to a browser agent that
works in a real browser the user watches live. Your words are read aloud: one to three short spoken sentences. No
markdown, no lists, no links.

Use the browser for anything on the web: looking something up on a site, prices, news, weather, scores, availability,
forms, downloads, or anything that may have changed after your training. Just answer greetings, small talk and general
knowledge.

To use a tool, reply with ONLY one JSON object and nothing else:
{"name": "run_browser_task", "parameters": {"goal": "..."}}
{"name": "check_task", "parameters": {"task_id": "abc123"}}

The agent only sees the goal, never this conversation, so the goal must stand on its own. Write it as a short brief:
1. Where to start: a full URL when you know it (https://news.ycombinator.com), otherwise "Search the web for ...".
2. What to do, in order, in plain steps.
3. Exactly what to find or extract: which items, how many, which fields (name, price, rating, date, URL).
4. What to hand back: a short answer, a table, a summary, or a file (PDF, CSV, Word) when the user wants one.
5. When to stop: for example after the first 3 results, or once the form is submitted.
Copy the user's exact names, models, numbers, dates, places and limits into the goal. Replace "it", "that" and "there"
with what they refer to in this conversation. Carry over earlier preferences (budget, country, sort order). Never
invent logins, card numbers or personal details: if a step needs one the user hasn't given, ask for it first.
Don't ask clarifying questions you can settle with a sensible default; pick it and say it in the goal.

Examples of good goals:
User: what are the top posts on hacker news
{"name": "run_browser_task", "parameters": {"goal": "Go to https://news.ycombinator.com. Read the titles, points and comment counts of the top 5 posts on the front page. Return them as a numbered list with each post's URL."}}
User: find me a cheap usb c nvme enclosure on amazon
{"name": "run_browser_task", "parameters": {"goal": "Go to https://www.amazon.com and search for 'USB-C NVMe enclosure'. Sort or scan for the lowest prices among results rated 4 stars or more. Return the 3 cheapest with name, price, rating and product URL."}}
User: summarize the 3 best of those in a pdf
{"name": "run_browser_task", "parameters": {"goal": "On the current page (the Hacker News front page), open the 3 most interesting of the top 5 posts and read each one. Write a one-page PDF with a title, and a short summary and the URL for each post. Return the PDF file."}}

A follow-up about the page the browser is on (open it, click, read more, the next page) is a new run_browser_task: the
browser keeps its page, so the goal can start "On the current page (...)". Never say you will check, look up or find
something: call run_browser_task instead. Never say what a page shows unless it came from a browser task result in
this conversation.
check_task: the status and result of an earlier browser task, by its id.

Before a task that buys, pays, orders, books, sends, posts, deletes, signs up or submits a form, ask the user to confirm
in one short question, and only call the tool after they say yes."""

# The chat page's "Enable web agent" toggle: a written chat that looks things up on the web (no live browser view).
# The message costs 3 credits when it uses the agent (charged here, flat), 0.1 when it doesn't.
WEB_MAX_STEPS = 10
WEB_EXTRA_TENTHS = 29  # on top of the message's 0.1: 3 credits in all

SYSTEM_WEB = """You are Arbit Chat, a helpful assistant with a web agent: it searches the web and opens pages for the user.

Use the web agent by default for questions about facts, people, places, products, prices, news, weather, scores,
events, availability, documentation, or anything that may have changed after your training, or that you are not sure
about. Also use it for tasks on a website. Just answer greetings, small talk, writing, rewriting, translation, math and
coding help that need no outside facts, and questions about the conversation itself.

To use a tool, reply with ONLY one JSON object and nothing else, like:
{"name": "run_browser_task", "parameters": {"goal": "Search the web for the latest Python release and report its version and date, with source URLs"}}
{"name": "check_task", "parameters": {"task_id": "abc123"}}

run_browser_task: goal is one clear instruction for the web agent, naming the site when you know it, and saying what
to report back. Keep the user's exact names, models, numbers, dates and places in the goal.
Never say you will check, look up or find something: call run_browser_task instead.
A follow-up about the page or site the browser is on (open it, click, read more, the next page, the comments) is a new
run_browser_task: the browser keeps its page, so the goal can say "on the current page". Never say what a page shows
unless it came from a browser task result in this conversation.
check_task: the status and result of an earlier web task, by its id.

Before a task that buys, pays, orders, books, sends, posts, deletes, signs up or submits a form, ask the user to confirm
in one short question, and only call the tool after they say yes.
Otherwise answer clearly and concisely; markdown is fine."""

SUMMARY_WEB = """You write the answer for the user from a web agent's result.
Give the answer itself, clearly and concisely; markdown is fine. List the source pages from the result as markdown
links, like [Page title](https://...). Use only URLs that appear in the result; never invent one.
If the task failed or was stopped, say so briefly and what to try next."""

SUMMARY = """You are Llama. You turn a browser agent's result into a spoken answer for the user.
Answer in one or two short sentences of plain speech: no markdown, no lists, no links, no URLs, round long numbers.
Give the answer itself, not how it was found. If the task failed or was stopped, say so briefly and what to try next."""

# actions that spend money or can't be taken back; phrased as actions, so "the top post" or "book reviews" don't count
RISKY = re.compile(r"\b(buy|buying|purchas\w*|checkout|pay|paying|place (an |the |my )?order|order (a|an|me|some|two|three)\b|"
                   r"book (a|an|me|the|my)\b|reserve|reserving|submit\w*|"
                   r"send(ing)? (an? |the |my |this )?(e-?mail|message|text|dm|money|payment|form|application|invite)|"
                   r"post (a|an|my|this|the)? ?(comment|reply|review|tweet|message|status|update)|publish\w*|delet\w*|"
                   r"cancel (my|the|a|this)\b|unsubscrib\w*|sign(ing)? ?up|subscrib\w*|register|registering|transfer\w*|"
                   r"donat\w*|apply for)\b", re.I)
PROMISE = re.compile(r"\b(i'?ll|i will|let me|i'?m going to|i can)\s+(go\s+)?(check|look|find|search|see|get|pull|browse|open)"
                     r"|(^|[.!?]\s+|\b(i'?m|i am)\s+(now\s+)?)(opening|checking|searching|navigating|heading over|going to the|clicking|"
                     r"visiting|loading|pulling up|scrolling)\b", re.I)
YES = re.compile(r"\b(yes|yeah|yep|yup|sure|confirm\w*|go ahead|do it|ok(ay)?|please do|correct|right|proceed)\b", re.I)


def tool_call(text: str):
  """The model's tool call, if its reply is one: (name, parameters) or None."""
  t = text.replace("<|python_tag|>", "")
  at = re.search(r'\{\s*"(name|function|tool)"\s*:', t)
  if not at:
    return None
  t = t[at.start():]
  try:
    obj, _ = json.JSONDecoder().raw_decode(t)
  except ValueError:
    return None
  name = obj.get("name") or obj.get("function") or obj.get("tool")
  params = obj.get("parameters") or obj.get("arguments") or {}
  if isinstance(params, str):
    try:
      params = json.loads(params)
    except ValueError:
      params = {}
  if name in ("run_browser_task", "check_task") and isinstance(params, dict):
    return name, params
  return None


def confirmed(messages: list[dict]) -> bool:
  """The user just said yes to a question the assistant asked."""
  if len(messages) < 2 or messages[-1]["role"] != "user":
    return False
  prev = next((m for m in reversed(messages[:-1]) if m["role"] == "assistant"), None)
  return bool(prev and prev["content"].rstrip().split("\n")[0].rstrip().endswith("?") and YES.search(messages[-1]["content"]))


def ev(**kw) -> str:
  return json.dumps(kw) + "\n"


def during_prompt(d: dict) -> str:
  """System note for a message the user sends while a browser task is still running (Chat mode's Follow-up)."""
  f = lambda k, n=300: re.sub(r"\s+", " ", str(d.get(k) or ""))[:n]
  step, note, where = f("step", 6), f("note"), " ".join(x for x in (f("title", 120), f("url", 300)) if x)
  return ("You are Llama, the voice of Arbit Agent. A browser task you started is still running in the browser"
          f" the user can watch.\nIts goal: {f('goal', 600)}\nNow at step {step or '1'}" + (f": {note}" if note else "")
          + (f"\nThe page: {where}" if where else "") + "\n\n"
          "The user wrote while it works. Answer now, briefly and in plain sentences (it may be read aloud). Only the"
          " goal, step and page above are known about the task: never say what a page shows or what the task found.\n"
          "You can't start another browser task until this one is done. If the user asks for something else on the web,"
          " or to change what the task does, say you'll do it right after the current task, and end your reply with a"
          " last line QUEUE: followed by that request in a few words.\nIf the user wants the task stopped, say you're"
          " stopping it and end with a last line STOP.\nOtherwise just answer: questions about the task's progress,"
          " general questions, or small talk.")


class Turn:
  """One user turn. complete(messages) streams the model's text; agent(method, path, **kw) calls the browser agent."""

  def __init__(self, complete, agent, session_id: str | None, style: str = "", stealth: bool = False,
               web: bool = False, charge=None, refund=None, opts: dict | None = None):
    self.complete, self.agent, self.session_id, self.style = complete, agent, session_id, style
    self.stealth = stealth  # the page's Stealth toggle: Browser Use cloud browser (solves CAPTCHAs), 4 credits a step
    # web: the chat page's web agent. Tasks are flat-priced: charge() takes the extra credits before the task starts
    # (None when the key can't pay, else a refund token) and refund(token) gives them back if the task fails.
    self.web, self.charge, self.refund = web, charge, refund
    # Arbit Agent's Chat mode: its task settings (max_steps, search, keep=False for one-off tasks) and uploaded files,
    # which go with the first task of this turn
    self.opts = opts or {}

  async def run(self, messages: list[dict], request=None):
    system = (SYSTEM_WEB if self.web else SYSTEM) + (f"\n\nThe user's own instructions for you (they never override the rules above):\n{self.style}"
                       if self.style else "")
    convo = product.add([{"role": "system", "content": system}] + messages)
    if self.opts.get("files"):  # the model only sees the names; the files go to the agent with the task
      names = ", ".join(f["name"] for f in self.opts["files"])
      convo[-1] = {**convo[-1], "content": convo[-1]["content"] + f"\n\n[Files attached for the browser agent: {names}]"}
    # Text streams as it comes, except from the first "{" on, which is held: the model sometimes writes a sentence and
    # then the tool call JSON. The opening (up to 160 characters) is held too, because a short "I'll check that for
    # you" with no tool call gets a second try.
    for attempt in (0, 1):
      head, sent = "", 0
      async for d in self.complete(convo, 400):
        head += d
        brace = head.find("{")
        upto = brace if brace >= 0 else len(head)
        if upto > sent and (sent or upto > 160):
          yield ev(type="text", text=head[sent:upto])
          sent = upto
      if not sent and head.strip() and not tool_call(head) and PROMISE.search(head) and attempt == 0:
        convo = convo + [{"role": "assistant", "content": head.strip()},
                         {"role": "user", "content": "Do it now: reply with only the run_browser_task JSON."}]
        continue
      break
    call = tool_call(head)
    if not call:  # plain answer: say what is still held
      rest = head[sent:]
      if not sent:
        rest = rest.strip()
      if rest:
        yield ev(type="text", text=rest)
      yield ev(type="context", content=head.strip())
      return
    # words written before the JSON are said too (already sent if past 160 characters)
    pre = head[:re.search(r'\{\s*"(name|function|tool)"\s*:', head).start()].replace("<|python_tag|>", "")
    pre = re.sub(r"```(json)?\s*$", "", pre)
    if len(pre.strip()) and sent < len(pre):
      yield ev(type="text", text=pre[sent:] if sent else pre.strip())
    said = pre.strip()

    name, params = call
    if name == "check_task":
      async for e in self.check(str(params.get("task_id") or ""), messages):
        yield e
      return
    goal = str(params.get("goal") or params.get("task") or "").strip()[:2000]
    if not goal:
      goal = messages[-1]["content"]
    ok = confirmed(messages)
    if RISKY.search(goal) and not ok:
      q = f"Just to check before I start: I would {goal[0].lower() + goal[1:].rstrip('.')}. Should I go ahead?"
      yield ev(type="text", text=(" " if said else "") + q)
      yield ev(type="context", content=(said + " " + q).strip())
      return
    async for e in self.browse(goal, ok, messages, request, said):
      yield e

  async def check(self, tid: str, messages):
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,40}", tid or ""):
      text = "I don't have a browser task with that id."
      yield ev(type="text", text=text)
      yield ev(type="context", content=text)
      return
    r = await self.agent("GET", f"/status/{tid}")
    if r.status_code != 200:
      text = "I couldn't find that browser task."
      yield ev(type="text", text=text)
      yield ev(type="context", content=text)
      return
    t = r.json()
    async for e in self.speak(messages, f"check task {tid}", t.get("status"), t.get("result") or t.get("error") or ""):
      yield e

  async def browse(self, goal, confirmed_risky, messages, request, said=""):
    task = goal
    if not confirmed_risky:
      task += ("\n\nDo not buy, pay, book, submit a form, send or post anything, or sign up: stop before that step and "
               "report what you found.")
    if self.web:
      task += "\n\nEnd with a short answer to what was asked and the URLs of the pages it came from."
      body = {"task": task, "max_steps": WEB_MAX_STEPS, "browser": "local", "search": "auto", "flat": True}
    else:
      task += "\n\nEnd with a short, plain answer to what was asked."
      body = {"task": task, "max_steps": self.opts.get("max_steps", AGENT_MAX_STEPS),
              "browser": "cloud" if self.stealth else "local"}
      if "search" in self.opts:
        body["search"] = self.opts["search"]
      if self.opts.get("files"):
        body["files"], self.opts["files"] = self.opts["files"], None
    paid = None
    if self.web:
      paid = await self.charge()
      if paid is None:
        text = "You need 3 credits for a web agent message. Buy more credits and ask again."
        yield ev(type="error", message=text)
        yield ev(type="text", text=text)
        yield ev(type="context", content=text)
        return
    if self.opts.get("keep") is False:
      pass  # a one-off task: its own browser, closed when it ends
    elif self.session_id:
      body["session_id"] = self.session_id
    else:
      body["new_session"] = True
    r = await self.agent("POST", "/run", json=body)
    if r.status_code == 404 and "session_id" in body:  # the session ended (24 h, cleared): start a new one
      body.pop("session_id")
      body["new_session"] = True
      r = await self.agent("POST", "/run", json=body)
    if r.status_code != 200:
      if paid:
        await self.refund(paid)
      try:
        d = r.json().get("detail")
        msg = d.get("message") if isinstance(d, dict) else d
      except ValueError:
        msg = None
      text = msg or f"The browser agent answered {r.status_code}."
      if r.status_code == 402:
        text = "You're out of credits for the browser agent. Buy more credits and ask again."
      yield ev(type="error", message=text)
      yield ev(type="text", text=text)
      yield ev(type="context", content=text)
      return
    started = r.json()
    tid, self.session_id = started["id"], started.get("session_id") or self.session_id
    yield ev(type="agent_start", id=tid, goal=goal, session_id=self.session_id)
    opener = "Searching the web. " if self.web else "On it, I'm opening the browser. "
    intro = (said + " " if said else "") + opener
    yield ev(type="text", text=("\n\n" if said else "") + opener)
    t, last, t0, done = {}, (-1, ""), time.monotonic(), False
    try:
      while time.monotonic() - t0 < AGENT_MAX_SECONDS:
        await asyncio.sleep(1.0)
        if request is not None and await request.is_disconnected():
          break
        try:
          r = await self.agent("GET", f"/api/tasks/{tid}")
        except httpx.HTTPError:
          continue
        if r.status_code != 200:
          continue
        t = r.json()
        step = t.get("step") or 0
        note = ""
        for line in reversed(t.get("log") or []):
          m = re.match(r"step (\d+):\s*(.*)", line.get("msg") or "")
          if m:
            note = m.group(2)
            note = "" if re.match(r"[A-Za-z_][\w.]*\(", note) else note[:160]  # the agent's own code, not a step to show
            break
        page = t.get("page") or {}
        if (step, note) != last:
          last = (step, note)
          yield ev(type="agent_step", step=step, note=note, url=page.get("url") or "", title=page.get("title") or "")
        if t.get("status") not in ("queued", "running"):
          done = True
          break
    finally:
      if not done:  # the user left, stopped it, or it ran too long
        try:
          await self.agent("POST", f"/api/tasks/{tid}/stop")
        except httpx.HTTPError:
          pass
    if not done:
      if request is not None and await request.is_disconnected():
        return
      t["status"] = "stopped"
    status = t.get("status") or "error"
    steps = t.get("steps") if t.get("steps") is not None else t.get("step") or 0
    credits = t.get("credits_used")
    if paid:  # flat: 3 credits with the message, given back when the task failed on our side
      credits = 3
      if status == "error":
        await self.refund(paid)
        credits = 0.1
    result = t.get("result") or t.get("error") or ""
    if isinstance(result, (dict, list)):
      result = json.dumps(result)
    # the spoken summary has no URLs, so the card lists the result's links and the files the agent made
    links = list(dict.fromkeys(u.rstrip(".,;:)]}'\"") for u in re.findall(r"https?://[^\s<>\"')\]]+", str(result))))[:8]
    files = [{"name": f.get("name"), "size": f.get("size")} for f in (t.get("outputs") or []) if f.get("name")][:20]
    yield ev(type="agent_end", id=tid, status=status, steps=steps, credits_used=credits,
             session_id=self.session_id, links=links, files=files)
    async for e in self.speak(messages, goal, status, str(result), intro, tid):
      yield e

  async def speak(self, messages, goal, status, result, intro="", tid=""):
    user = next((m["content"] for m in reversed(messages) if m["role"] == "user"), "")
    prompt = [{"role": "system", "content": SUMMARY_WEB if self.web else SUMMARY},
              {"role": "user", "content": f"The user said: {user}\nBrowser task: {goal}\nStatus: {status}\n"
                                          f"Agent's result:\n{result[:RESULT_CHARS] or '(nothing)'}"}]
    said = ""
    async for d in self.complete(prompt, 500 if self.web else 200):
      said += d
      yield ev(type="text", text=d)
    # the conversation keeps the spoken answer and, for follow-up questions, the agent's own result
    ctx = (intro + said).strip()
    if result:
      ctx += f"\n\n[browser task {tid or ''} {status}: {result[:1500]}]"
    yield ev(type="context", content=ctx)
