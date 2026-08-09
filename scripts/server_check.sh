#!/bin/bash
# Server check script - run on remote
echo "=== Python ==="
python3 --version

echo "=== Venv Python ==="
source /run/media/amd/2493748E7D182707/Dingyq/NH_ILT/venv/bin/activate
python --version

echo "=== PyTorch ==="
python -c "import torch; print('version:', torch.__version__); print('CUDA:', torch.cuda.is_available()); print('devices:', torch.cuda.device_count())"

echo "=== DeepSpeed ==="
pip show deepspeed 2>&1 || echo "DeepSpeed NOT installed"

echo "=== GPU free memory ==="
nvidia-smi --query-gpu=index,memory.free --format=csv,noheader
