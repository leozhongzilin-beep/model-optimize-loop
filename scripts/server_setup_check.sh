#!/bin/bash
set -e
VENV=/run/media/amd/2493748E7D182707/Dingyq/NH_ILT/venv
source $VENV/bin/activate

echo "=== Python ==="
which python
python --version

echo "=== pip ==="
which pip
pip --version

echo "=== Installed packages ==="
pip list 2>&1 | head -30

echo "=== PyTorch check ==="
python -c "import torch; print('torch:', torch.__version__); print('CUDA:', torch.cuda.is_available()); print('devices:', torch.cuda.device_count())" 2>&1 || echo "TORCH NOT INSTALLED"

echo "=== DeepSpeed check ==="
python -c "import deepspeed; print('deepspeed:', deepspeed.__version__)" 2>&1 || echo "DEEPSPEED NOT INSTALLED"

echo "=== CUDA ==="
nvcc --version 2>&1 || echo "nvcc not found"
nvidia-smi --query-gpu=index,name,memory.free --format=csv,noheader
