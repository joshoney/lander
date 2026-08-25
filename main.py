import os
import sys
import time
import json
import yaml
import subprocess
import logging

logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')

CONFIG_PATH = "/app/data/config.yaml"
STATE_PATH = "/app/data/state.json"
# Fallback to /app/workspaces if not set, but the compose file should set this.
HOST_WORKSPACE_DIR = os.environ.get("HOST_WORKSPACE_DIR", "/app/workspaces")

def load_config():
    if not os.path.exists(CONFIG_PATH):
        logging.warning(f"Config file not found at {CONFIG_PATH}")
        return None
    with open(CONFIG_PATH, "r") as f:
        return yaml.safe_load(f)

def load_state():
    if not os.path.exists(STATE_PATH):
        return {}
    with open(STATE_PATH, "r") as f:
        try:
            return json.load(f)
        except json.JSONDecodeError:
            return {}

def save_state(state):
    os.makedirs(os.path.dirname(STATE_PATH), exist_ok=True)
    with open(STATE_PATH, "w") as f:
        json.dump(state, f, indent=2)

def get_latest_sha(url, branch):
    try:
        # git ls-remote directly asks the git server for the latest SHA
        # This completely bypasses the GitHub API and its rate limits!
        cmd = ["git", "ls-remote", url, f"refs/heads/{branch}"]
        result = subprocess.run(cmd, capture_output=True, text=True, check=True)
        output = result.stdout.strip()
        if output:
            return output.split()[0]
        return None
    except subprocess.CalledProcessError as e:
        logging.error(f"Failed to fetch SHA for {url}: {e.stderr}")
        return None

def update_repository(repo):
    name = repo["name"]
    url = repo["url"]
    branch = repo["branch"]
    workspace_dir = os.path.join(HOST_WORKSPACE_DIR, name)
    
    if not os.path.exists(workspace_dir):
        logging.info(f"[{name}] Workspace not found. Cloning repository...")
        try:
            subprocess.run(["git", "clone", "-b", branch, url, workspace_dir], check=True)
        except subprocess.CalledProcessError as e:
            logging.error(f"[{name}] Failed to clone: {e}")
            return False
    else:
        logging.info(f"[{name}] Workspace exists. Pulling latest changes...")
        try:
            # We fetch and hard reset to ensure a perfectly clean state, 
            # avoiding any tricky merge conflict scenarios if something was manually tweaked.
            subprocess.run(["git", "-C", workspace_dir, "fetch", "origin", branch], check=True)
            subprocess.run(["git", "-C", workspace_dir, "reset", "--hard", f"origin/{branch}"], check=True)
        except subprocess.CalledProcessError as e:
            logging.error(f"[{name}] Failed to pull: {e}")
            return False
    return True

def deploy_repository(repo):
    name = repo["name"]
    compose_file = repo.get("compose_file", "docker-compose.yml")
    workspace_dir = os.path.join(HOST_WORKSPACE_DIR, name)
    
    logging.info(f"[{name}] Deploying...")
    try:
        subprocess.run(["docker", "compose", "-f", compose_file, "up", "-d", "--build"], cwd=workspace_dir, check=True)
        logging.info(f"[{name}] Deployment successful.")
        return True
    except subprocess.CalledProcessError as e:
        logging.error(f"[{name}] Deployment failed: {e}")
        return False

def self_update(repo, new_sha, state):
    name = repo["name"]
    compose_file = repo.get("compose_file", "docker-compose.yml")
    workspace_dir = os.path.join(HOST_WORKSPACE_DIR, name)
    
    logging.info(f"[{name}] SELF-UPDATE TRIGGERED.")
    
    # 1. Update the code locally
    if not update_repository(repo):
        return
    
    # 2. Immediately update state and save to disk before we self-destruct
    state[name] = new_sha
    save_state(state)
    logging.info(f"[{name}] State updated to {new_sha} before self-destruct.")
    
    # 3. Launch an ephemeral, detached container to orchestrate our own redeployment.
    # This completely separates the deploy process from our container lifecycle, avoiding the suicide race-condition.
    logging.info(f"[{name}] Launching ephemeral container for deployment...")
    
    cmd = [
        "docker", "run", "--rm", "-d",
        "-v", "/var/run/docker.sock:/var/run/docker.sock",
        "-v", f"{HOST_WORKSPACE_DIR}:{HOST_WORKSPACE_DIR}",
        "-w", workspace_dir,
        "docker", "compose", "-f", compose_file, "up", "-d", "--build"
    ]
    
    try:
        subprocess.run(cmd, check=True)
    except subprocess.CalledProcessError as e:
        logging.error(f"[{name}] Failed to launch ephemeral container: {e}")
        return
        
    logging.info(f"[{name}] Ephemeral deployment container launched. Shutting down gracefully...")
    sys.exit(0)

def main():
    logging.info("Lander daemon started.")
    
    while True:
        config = load_config()
        if not config:
            logging.info("Waiting for config.yaml...")
            time.sleep(10)
            continue
            
        polling_interval = config.get("polling_interval_seconds", 60)
        repositories = config.get("repositories", [])
        
        state = load_state()
        
        for repo in repositories:
            name = repo["name"]
            is_self = repo.get("is_self", False)
            
            latest_sha = get_latest_sha(repo["url"], repo["branch"])
            if not latest_sha:
                continue
                
            current_sha = state.get(name)
            
            if latest_sha != current_sha:
                logging.info(f"[{name}] New commit detected: {current_sha} -> {latest_sha}")
                
                if is_self:
                    self_update(repo, latest_sha, state)
                    # sys.exit(0) is called, so we'll never reach here.
                else:
                    if update_repository(repo):
                        if deploy_repository(repo):
                            state[name] = latest_sha
                            save_state(state)
            else:
                # Optionally log nothing or debug to avoid spamming the logs
                pass
                
        time.sleep(polling_interval)

if __name__ == "__main__":
    main()
