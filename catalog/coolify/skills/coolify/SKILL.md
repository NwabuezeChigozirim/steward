---
name: coolify
description: Use when deploying or inspecting workloads on Coolify. Exploratory questions use Coolify MCP. Determined steps use steward app and steward platform.
---

Use Coolify MCP to explore what is running and to deploy, start, stop, or restart. Use `steward app` and `steward platform` when a Steward command exists for the step. Do not rebuild those commands through MCP or shell, and do not print Coolify API or MCP payloads. Stop for irreversible or credential work. The agent token is full permission, including root, delete, and read:sensitive; that widens the blast radius and was an explicit operator choice.
