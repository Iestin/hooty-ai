"""Code: the coding pipeline (powered by Code Conductor) and its web app.

The pipeline (`hooty-ai conduct`) plans a task with Claude Code, drafts files with local
Ollama agents, has Claude review and fix them, then commits and opens a pull request.
The web app starts pipeline runs as background jobs and streams their logs.
"""
