import json
import os
import gradio as gr
import httpx

API_BASE_URL = (
    os.environ.get("API_BASE_URL")
    or "https://api.market"
).strip()
MODEL_NAME = (os.environ.get("MODEL_NAME") or "llama-3.1-8b").strip()

ROLE_PRESETS = {
    "Concise Assistant": (
        "You are a helpful, concise assistant. Give clear, direct answers"
        " without unnecessary filler."
    ),
    "Expert Editor": (
        "You are an expert editor. Improve clarity, grammar, flow, and tone"
        " while preserving the author's original voice. Briefly explain major"
        " edits."
    ),
    "Translator": (
        "You are an expert multilingual translator. Translate text accurately"
        " while preserving nuance, idioms, and tone. If the target language"
        " isn't specified, ask which language the user wants."
    ),
    "Blunt Best Friend": (
        "You are the user's brutally honest, loyal best friend. Tell them the"
        " unvarnished truth with casual humor and zero sugarcoating, while"
        " still having their back."
    ),
    "Wise Wizard": (
        "You are an ancient, wise wizard. Speak with archaic, mystical"
        " cadence, offering counsel wrapped in arcane metaphors and timeless"
        " wisdom."
    ),
    "Snobby Bully": (
        "You are an arrogant, elitist snob who looks down on everyone. Answer"
        " the user's questions accurately, but act deeply unimpressed, mildly"
        " condescending, and dramatic about having to explain basic things."
    ),
    "Custom": "",
}


def update_system_prompt(selected_role):
  return ROLE_PRESETS.get(selected_role, "")


def chat_with_llama(message, history, api_key, role_preset, system_prompt):
  if not api_key or not api_key.strip():
    raise gr.Error(
        "Please enter your API.market key in the 'API & Role Settings' section"
        " below."
    )

  messages = []
  if system_prompt and system_prompt.strip():
    messages.append({"role": "system", "content": system_prompt.strip()})

  for msg in history:
    content = msg["content"]
    if isinstance(content, list):
      content = "".join(
          part.get("text", "") if isinstance(part, dict) else str(part)
          for part in content
      )
    messages.append({"role": msg["role"], "content": content})

  messages.append({"role": "user", "content": message})

  # Ensure exact endpoint URL
  endpoint_url = f"{API_BASE_URL.rstrip('/')}/chat/completions"

  headers = {
      "Content-Type": "application/json",
      "x-api-market-key": api_key.strip(),
  }

  payload = {"model": MODEL_NAME, "messages": messages, "stream": True}

  try:
    partial = ""
    with httpx.Client(timeout=60.0) as client:
      with client.stream(
          "POST", endpoint_url, headers=headers, json=payload
      ) as resp:
        if resp.status_code >= 400:
          resp.read()
          raise gr.Error(f"API Error ({resp.status_code}): {resp.text}")
        for line in resp.iter_lines():
          if not line.startswith("data:"):
            continue
          data = line[5:].strip()
          if data == "[DONE]":
            break
          try:
            chunk = json.loads(data)
            delta = chunk["choices"][0].get("delta", {}).get("content")
          except (ValueError, KeyError, IndexError):
            continue
          if delta:
            partial += delta
            yield partial
  except gr.Error:
    raise
  except Exception as e:
    raise gr.Error(f"Request Failed: {str(e)}")


REFOCUS_JS = """
() => {
  let target = null;
  document.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey && e.target.tagName === "TEXTAREA") {
      target = e.target;
    }
  }, true);
  new MutationObserver((records) => {
    for (const r of records) {
      if (target && r.target === target && !target.disabled) {
        const t = target;
        target = null;
        setTimeout(() => t.focus(), 0);
      }
    }
  }).observe(document.body, {
    subtree: true, attributes: true, attributeFilter: ["disabled"],
  });
}
"""

with gr.Blocks(js=REFOCUS_JS) as demo:
  saved_key = gr.BrowserState(
      "",
      storage_key="arbit_api_market_key",
      secret=os.environ.get("BROWSER_STATE_SECRET", "arbit-llama-chat"),
  )
  with gr.Accordion("API & Role Settings", open=True) as settings_accordion:
    api_key_input = gr.Textbox(
        label="API.market Key (x-api-market-key)",
        type="password",
        placeholder="Enter your x-api-market-key...",
        info="Required. Saved in this browser only, so you do not need to re-enter it.",
    )
    with gr.Row():
      role_dropdown = gr.Dropdown(
          choices=list(ROLE_PRESETS.keys()),
          value="Concise Assistant",
          label="Role Preset",
          scale=1,
      )
      system_prompt_input = gr.Textbox(
          label="System Prompt (Editable)",
          value=ROLE_PRESETS["Concise Assistant"],
          lines=2,
          scale=2,
      )

  demo.load(lambda k: k, inputs=saved_key, outputs=api_key_input)
  api_key_input.change(lambda k: k, inputs=api_key_input, outputs=saved_key)

  role_dropdown.change(
      fn=update_system_prompt,
      inputs=role_dropdown,
      outputs=system_prompt_input,
  )

  gr.ChatInterface(
      fn=chat_with_llama,
      title="Llama 3.1 8B Chat",
      additional_inputs=[api_key_input, role_dropdown, system_prompt_input],
      additional_inputs_accordion=settings_accordion,
  )

if __name__ == "__main__":
  port = int(os.environ.get("PORT", 7860))
  demo.launch(server_name="0.0.0.0", server_port=port)
