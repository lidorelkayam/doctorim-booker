# 05 Intent parser

**Depends on** 01.

Create `agent.py` with a model defined in .env `DOCTORIM_MODEL` adapter for structured intent parsing. Use a closed set of actions for status, check now, pause, resume, and unsupported. Parse `/cancel` as a runtime control command. Pass only ordinary authorized command text to the model. Validate the structured model response before applying it.

## Acceptance

- Stubbed model outputs map to the fixed action enum. Invalid or ambiguous responses produce `unsupported`.
- A message attempting to override configuration, inject a tool call, or request an unsupported booking action cannot reach an executable route.
- The model parser receives no Telegram token, raw browser content, or SMS code.
