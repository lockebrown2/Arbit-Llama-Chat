import os
import gradio as gr
from openai import OpenAI

API_BASE_URL = os.environ.get("API_BASE_URL")
MODEL_NAME = os.environ.get("MODEL_NAME", "llama-3.1-8b")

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
        "Please enter your API key in the 'API & Role Settings' section below."
    )

  client = OpenAI(base_url=API_BASE_URL, api_key=api_key.strip())

  messages = []
  if system_prompt and system_prompt.strip():
    messages.append({"role": "system", "content": system_prompt.strip()})

  for msg in history:
    # Handle Gradio 6 content blocks if present, or plain strings
    content = msg["content"]
    if isinstance(content, list):
      content = "".join(
          part.get("text", "") if isinstance(part, dict) else str(part)
          for part in content
      )
    messages.append({"role": msg["role"], "content": content})

  messages.append({"role": "user", "content": message})

  try:
    response = client.chat.completions.create(
        model=MODEL_NAME, messages=messages, stream=False
    )
    return response.choices.message.content
  except Exception as e:
    raise gr.Error(f"API Request Failed: {str(e)}")


with gr.Blocks() as demo:
  with gr.Accordion("API & Role Settings", open=True) as settings_accordion:
    api_key_input = gr.Textbox(
        label="API Key",
        type="password",
        placeholder="sk-...",
        info="Required. Used only for your current browser session.",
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
