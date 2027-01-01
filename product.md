# Arbit
Arbit makes Arbit Agent (a browser agent), Arbit Chat (chat with Llama 3.1 8B by typing or voice) and a Llama 3.1 8B API. Agent, Chat, Agent API and MCP share one credit balance and one key.

## Arbit Agent
You give it a task in plain words; it works in a real browser you can watch and returns text, JSON or files. It clicks, types and uploads, can stay logged in between tasks, and reads PDFs, scans, handwriting and contracts.
- Use it on the web: https://agent.arbitapi.com/app
- Browsers: Auto (default: starts Standard, moves to Stealth only if a site blocks it), Standard (datacenter), Stealth (residential IP and CAPTCHA solving), Local Chrome (your own Chrome and logins, through the desktop launcher).
- Launcher download: https://github.com/lockebrown2/arbit-launcher/releases/latest . Pair it with the one-time code from the Pair button. To use the Chrome you already have open, turn on remote debugging at chrome://inspect/#remote-debugging (Chrome 144+).
- Recipes: a task that worked can be replayed, faster and usually cheaper.

## Agent API
Docs: https://agent.arbitapi.com/developers . Send "Authorization: Bearer <key>". Keys start with akc- (bought) or trial- (free).
- POST /run/sync waits for the result; POST /run returns a task id; GET /status/{id} follows it; POST /api/tasks/{id}/stop stops it.
- Only "task" is required (up to 8,000 characters). Options include max_steps (1-100, default 40), browser (auto, standard, stealth, desktop), output_schema (checked JSON answer), webhook_url (signed), keep_session and session_id (stay logged in), stream, files (up to 5, 15 MB each), recipe_id, workflow_id.
- MCP server: https://agent.arbitapi.com/mcp (works with ChatGPT, Claude, Cursor, VS Code). Also A2A and an OpenAPI spec.

## Credits and prices
- Standard or Local Chrome: 1 credit per step. Stealth: 4 credits per step. A step is one action (open a page, click, type, read).
- Arbit Chat: 0.1 credit per message.
- Free: files the agent writes with Python, and tasks that fail on our side. A task you stop, one that hits max steps or one a site blocks pays for its steps.
- Replaying a recipe: 1 step per 4 actions, plus steps to read the page or write the answer. Running a recipe yourself adds 1 credit.

Pack: price, credits, tasks at once
- Free trial: $0, 100 credits, 2 (no card, no email; credits last 30 days; Stealth tasks up to 15 steps)
- Starter: $10, 1,000 credits, 5
- Builder (recommended): $50, 6,000 credits, 15
- Pro: $200, 30,000 credits, 60. Overage $0.0065 per credit, charged automatically, up to 25,000 credits
- Commercial: $500 a month, 100,000 credits a month, 120. Unused credits roll over up to 150,000. Includes 20 GB stealth bandwidth, dedicated support. Overage $44.99 per 10,000 credits, $40 per 5 GB. Cancel any time, credits stay.
Bought credits never expire. Purchases are not refunded. No account needed: your key is your account, keep it private.

## Enterprise and custom plans
Enterprise and bespoke plans can be tailored to a client's needs. Contact contact@arbitapi.com.
- Proxy bandwidth, concurrency, latency and privacy can all be tailored.
- Pricing model to suit: per call, per token, per step and more.
- White-glove on-prem solutions for organizations that want the highest level of data privacy.
- Shared persistent memory, on request.
Enterprise prices are quoted per client; don't state one.

## Llama 3.1 8B API (sold on API.market)
https://api.market/store/arbit-ai-api/llama . OpenAI-compatible, billed per call, not per token. API.market's terms and refunds apply.
- Free: $0, 100 calls, 10 per second
- Pay as you go: $0.00095 per call, 10 per second
- Personal: $3.49 a month, 5,000 calls, then $0.001, 24 per second
- Production: $19.99 a month, 100,000 calls, then $0.00029, 24 per second

## Benchmarks (30 December 2026)
Arbit ran and scored this itself; it is not an independent audit. 20 tasks on public practice pages, no CAPTCHAs or bot-blocking sites, no comparison with other agents.
- Hybrid mode (replays saved steps, AI check): 99.9% accuracy (339 of 340 runs fully correct), typical task 8 seconds, 2 steps. Score 9.94/10.
- Agent alone, every task from scratch: 96.8% accuracy (325 of 340), typical task 13 seconds, 3 steps. Score 9.33/10.
- Full report: https://arbitapi.com/benchmarks/report/

## Privacy and support
- Agent task history is kept 30 days or until you delete it. A session's files and logins are deleted when it ends (after 24 hours idle; 30 days on Commercial). Chats signed in with a key: latest 50 kept until deleted.
- Terms: https://arbitapi.com/terms/ . Privacy: https://arbitapi.com/privacy/ . Pricing: https://arbitapi.com/pricing/
- Contact: contact@arbitapi.com
