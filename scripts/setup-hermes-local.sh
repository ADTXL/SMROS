#!/usr/bin/env bash
# Optional x86_64 Linux CPU demo. Download verified files into this checkout.
set -euo pipefail
cd "$(dirname "$0")/.."
if [[ $(uname -sm) != 'Linux x86_64' ]]; then
    echo "Use make hermes-bridge with your own model service on this host." >&2
    exit 1
fi
mkdir -p .tools/llm
cd .tools/llm

fetch_checked() {
    local file="$1" digest="$2" url="$3"
    if [[ -f "$file" ]] && echo "$digest  $file" | sha256sum --check --status; then
        return
    fi
    curl --fail --location --retry 2 --proto '=https' --proto-redir '=https' \
        --output "$file.part" "$url"
    echo "$digest  $file.part" | sha256sum --check
    mv "$file.part" "$file"
}

fetch_checked server.tgz 6ba5cdcfdaba4168a839c376a87619314eaa0fa2722d8e2653572556d8387c1c \
    https://github.com/ggml-org/llama.cpp/releases/download/b13710/llama-b13710-bin-ubuntu-x64.tar.gz
mkdir -p bin
tar -xzf server.tgz --strip-components=1 -C bin
model=3d0b790534fe4b79525fc3692950408dca41171676ed7e21db57af5c65ef6ab6
fetch_checked qwen3-1.7b.gguf "$model" "https://registry.ollama.ai/v2/library/qwen3/blobs/sha256:$model"
echo "Local Hermes model and llama.cpp ready."
