#!/usr/bin/env bash
# macOS / Linux equivalent of install.bat
set -e
cd "$(dirname "$0")"
command -v uv >/dev/null || curl -LsSf https://astral.sh/uv/install.sh | sh
export PATH="$HOME/.local/bin:$PATH"
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python -r requirements.txt onnxruntime
uv pip install --python .venv/bin/python --no-deps "faster-whisper>=1.1"
.venv/bin/python -m studio.setup_models
echo "Done. Start with: .venv/bin/python -m studio"
