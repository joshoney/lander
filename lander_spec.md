# Project Lander: Local GitOps Polling Daemon
## System Specification & Implementation Guide

**Target Audience:** AI Coding Agent / Developer
**Project Name:** Lander
**Objective:** Implement a lightweight, pure-code Python daemon that enables pull-based GitOps for local Docker Compose deployments. The system will watch specified GitHub repositories, pull changes, execute Docker Compose builds, and crucially, update itself when its own repository changes.

---

## 1. Architecture & Core Principles

Lander operates as a containerized Python loop that orchestrates the host machine's Docker engine via a mounted socket.

### Design Decisions & Reasoning
1.  **Continuous Python Loop vs. Cron:** 
    *   *Reasoning:* Cron is asynchronous and time-blind to execution duration. If a build takes 5 minutes and cron fires every 2 minutes, concurrent builds will corrupt the Docker state and max out system resources. A Python `while` loop guarantees synchronous execution; the next polling cycle cannot begin until the current build (and its subprocesses) fully complete.
2.  **Host Docker Socket Mounting (`/var/run/docker.sock`):**
    *   *Reasoning:* Lander runs inside a container but needs to deploy other containers (and itself) to the host machine. By mounting the socket, Lander's internal Docker CLI commands manipulate the host's Docker daemon directly (Docker-out-of-Docker / DooD).
3.  **Strict State/Config Separation:**
    *   *Reasoning:* Lander must survive self-destruction. During a self-update, the container is killed and recreated. A persistent Docker volume (`/app/data`) holds the static `config.yaml` and the dynamic `state.json` to preserve memory across rebuilds.

---

## 2. Directory Structure

The agent should generate the following project structure:

```text
lander/
├── Dockerfile             # Alpine/Debian-based, must install Docker CLI & Git
├── docker-compose.yml     # The compose file to launch Lander itself
├── requirements.txt       # requests, pyyaml
├── main.py                # The core execution loop
└── data/                  # Ignored in git, mounted as a volume
    ├── config.yaml        # User-defined repositories
    └── state.json         # Daemon-managed SHA ledger
```

---

## 3. Configuration & State Schemas

### `config.yaml` (Static Configuration)
Define the repositories Lander will monitor. The agent must parse this file on every loop iteration to allow hot-reloading of configurations without restarting the daemon.

```yaml
polling_interval_seconds: 60
repositories:
  - name: "example-api"
    url: "https://github.com/username/example-api.git"
    branch: "main"
    workspace_dir: "/app/workspaces/example-api"
    compose_file: "docker-compose.yml"
    is_self: false

  - name: "lander"
    url: "https://github.com/username/lander.git"
    branch: "main"
    workspace_dir: "/app/workspaces/lander"
    compose_file: "docker-compose.yml"
    is_self: true
```

### `state.json` (Dynamic State)
A simple key-value store mapping the `name` of the repository to the last deployed commit `SHA`.
```json
{
  "example-api": "a1b2c3d4e5f6...",
  "lander": "f9e8d7c6b5a4..."
}
```

---

## 4. Execution Loop Requirements (`main.py`)

The agent must implement the following logic in the main Python loop:

1.  **Initialize/Load Config:** Read `/app/data/config.yaml` and `/app/data/state.json`.
2.  **Poll for Changes:** For each repository in the config:
    *   Make an HTTP GET request to the GitHub API: `https://api.github.com/repos/{owner}/{repo}/commits/{branch}`.
    *   Extract the latest `sha`. (Support for private repos via `GITHUB_TOKEN` environment variable should be included in the API headers if present).
3.  **Evaluate State:** Compare the fetched `sha` against the value in `state.json`. If they match, skip to the next repo.
4.  **Execute Deployment (If SHA differs):**
    *   Ensure the `workspace_dir` exists. If not, `git clone` the repository.
    *   If it exists, run `git -C <workspace_dir> pull`.
    *   Execute: `docker compose -f <compose_file> up -d --build` targeting the `workspace_dir`.
5.  **Commit State:** Update `state.json` with the new `sha` and flush to disk.
6.  **Sleep:** Wait for `polling_interval_seconds` before the next iteration.

---

## 5. The "Self-Update" Edge Case (CRITICAL)

When evaluating a repository where `is_self: true`, the standard execution order MUST change. The agent must implement this exact sequence to prevent container suicide before state preservation:

1.  Pull the new code via Git.
2.  **IMMEDIATELY** update `state.json` with the new SHA and save it to disk. (Do not wait for the build to finish).
3.  Execute the `docker compose up -d --build` command.
4.  Call `sys.exit(0)`. 

*Agent Note:* Because Lander commands the host's Docker socket, issuing the build command for itself tells the host to rebuild and restart Lander. Exiting the Python script cleanly ensures the current container shuts down gracefully as the host swaps it for the new image.

---

## 6. Environment Setup Notes for the Agent

*   **Dockerfile:** Use `python:3.11-slim` (or similar). You MUST install `git` and the `docker` CLI tools via `apt-get` within the image so the subprocess calls work.
*   **Docker Compose (for Lander):** The agent should draft a `docker-compose.yml` for Lander itself that includes the volume mounts:
    *   `- ./data:/app/data` (for config/state)
    *   `- ./workspaces:/app/workspaces` (to persist cloned repos)
    *   `- /var/run/docker.sock:/var/run/docker.sock` (Critical for interacting with host Docker).
