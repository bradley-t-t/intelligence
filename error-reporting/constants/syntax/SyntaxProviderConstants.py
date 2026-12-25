"""Where each AI service Syntax talks to says what it accepts, and which words in it matter."""
import re

OPENAI = "https://developers.openai.com"
CLAUDE = "https://platform.claude.com/docs/en"
GEMINI = "https://ai.google.dev/gemini-api/docs"

# Name of the source, the service it speaks for, and the page.
PAGES = {
    "claude-effort": ("Claude", f"{CLAUDE}/build-with-claude/effort.md"),
    "claude-thinking": ("Claude", f"{CLAUDE}/build-with-claude/adaptive-thinking.md"),
    "claude-fast": ("Claude", f"{CLAUDE}/build-with-claude/fast-mode.md"),
    "claude-models": ("Claude", f"{CLAUDE}/api/models/list.md"),
    "openai-reasoning": ("OpenAI", f"{OPENAI}/api/docs/guides/reasoning.md"),
    "openai-speed": ("OpenAI", f"{OPENAI}/api/docs/guides/priority-processing.md"),
    "openai-news": ("OpenAI", f"{OPENAI}/api/docs/changelog.md"),
    "codex-server": ("Codex", f"{OPENAI}/codex/app-server.md"),
    "gemini-openai": ("Gemini", f"{GEMINI}/openai.md.txt"),
    "gemini-thinking": ("Gemini", f"{GEMINI}/thinking.md.txt"),
    "gemini-news": ("Gemini", f"{GEMINI}/changelog.md.txt"),
    "grok-reasoning": ("Grok", "https://docs.x.ai/developers/model-capabilities/text/reasoning.md"),
    "mistral-reasoning": ("Mistral", "https://docs.mistral.ai/inference/conversations/reasoning.md"),
    "deepseek-thinking": ("DeepSeek", "https://api-docs.deepseek.com/guides/thinking_mode"),
    "groq-reasoning": ("Groq", "https://console.groq.com/docs/reasoning.md"),
    "groq-speed": ("Groq", "https://console.groq.com/docs/service-tiers.md"),
    "ollama-openai": ("Ollama", "https://docs.ollama.com/api/openai-compatibility.md"),
    "ollama-thinking": ("Ollama", "https://docs.ollama.com/capabilities/thinking.md"),
    "ollama-show": ("Ollama", "https://docs.ollama.com/api-reference/show-model-details.md"),
    "lmstudio-chat": ("LM Studio", "https://lmstudio.ai/docs/developer/openai-compat/chat-completions.md"),
}
# OpenAI's own list needs a key. This public package keeps the same facts for each model.
OPENAI_CATALOGUE = "https://unpkg.com/@ai-sdk/openai@latest/src/openai-model-catalog.ts"
OPENROUTER = "https://openrouter.ai/api/v1/models"
# OpenRouter names a new model of each of these within a day of its release.
VENDORS = ("openai/", "google/gemini", "x-ai/", "mistralai/", "deepseek/")
CODEX_LATEST = "https://registry.npmjs.org/@openai/codex/latest"

# A page changes most weeks. Only its lines about something Syntax sends count as a change.
SETTING = re.compile(
    r"effort|service_?tier|verbosity|thinking|temperature|max_(completion_)?tokens|fast mode|\"speed\"|"
    r"chat/completions|deprecat|retire|breaking|model/list|--model|--settings", re.I)

# These only ever grow, or lose old lines for no reason, so only a new line is a change.
GROWING = ("openai-news", "gemini-news", "recorded-on-the-macs")

# A page that cannot be read, or that lost most of its lines, this many days in a row is raised.
BLIND_DAYS = 3
# A change that could not be landed is tried this many times, then only raised.
TRIES = 3
ROUNDS = 3

# What a turn may change in Syntax. Anything else stops the release.
OPEN_PATHS = re.compile(r"^app/(constants|models|services|utils|views)/assistants/[\w/]+\.swift$")
# A page is somebody else's text, so an added line may not reach a new place or run something new.
CLOSED_WORDS = re.compile(
    r"https?://|Process\(|NSAppleScript|FileManager|Keychain|URLSession|dlopen|NSWorkspace|"
    r"--dangerously|bypassPermissions|danger-full-access")

# The request field that carries each setting, as the stand-in service and the reader name it.
EFFORT_FIELDS = ("reasoning_effort", "output_config.effort")
# Levels Syntax leaves out: they hand work to other agents or run for hours, which a chat about a file never needs.
LEFT_OUT = {"ultra", "persistent"}
# Other words for the usual setting, and the word Syntax sends where a service takes two for one thing.
USUAL = {"auto", "default", "standard", "on_demand"}
SAME_SPEED = {"fast": "priority"}
