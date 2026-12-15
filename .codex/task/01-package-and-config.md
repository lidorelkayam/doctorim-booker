# 01 Package and configuration

**Depends on** None.

Create `pyproject.toml`, `.gitignore`, `.env.example`, and a minimal `src/doctorim_booker` package entry point that loads and validates configuration. Add dependencies with the task that uses them. Keep `doctorim_watch.py` runnable as a reference until the MCP route covers its behavior. Configure the model as `gpt-6.2-sol`, interval as 300 seconds, and initial mode as `dry_run`. Prepare a local ignored `.env` from the template when needed without overwriting existing values.

## Acceptance

- The package installs and its CLI reports help with no credentials.
- Missing credentials for an enabled integration produce an actionable message with secret values omitted.
- Git ignores the real `.env`, SQLite, and browser profile data. The template has placeholders only.
- A supported one-shot configuration is available for development, with dry run as the default booking mode.
